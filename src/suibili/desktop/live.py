"""Local, read-only favorites viewer. No database, proposed actions or approval bridge."""

import asyncio
import base64
from dataclasses import dataclass
from threading import Event, Lock, Thread

from PIL import Image

from suibili import app, diagnostics
from suibili.contracts import SuiError
from suibili.covers import fetch_image
from suibili.explore.session import SearchSession
from suibili.favorite_access import generation
from suibili.favorite_hints import RecentFavorites
from suibili.network import Api, Network


def duration(seconds):
    if type(seconds) is not int or seconds <= 0:
        return ""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


async def thumbnail(network, key):
    fetched = await fetch_image(Api(network), key)
    if fetched is None:
        return None
    pic, body = fetched
    with pic:
        return (
            "data:" + Image.MIME[pic.format] + ";base64," + base64.b64encode(body).decode("ascii")
        )


async def _page(call, args):
    try:
        reply = await call("bili_list", args)
    except SuiError:
        raise
    except Exception:
        # Transport failures can include private request text. Keep the cursor for a retry.
        raise SuiError("NETWORK_ERROR") from None
    # The local reader returns a dictionary. The offline preview fixture also
    # supports replaying previously captured structured pages.
    data = reply if isinstance(reply, dict) else reply.structuredContent
    if getattr(reply, "isError", False) or not data or data.get("error"):
        raise SuiError((data or {}).get("error", "BAD_RESPONSE"))
    if data.get("next_cursor") and data["next_cursor"] == args.get("cursor"):
        raise SuiError("BAD_RESPONSE")
    return data


@dataclass
class _Folder:
    media_id: int
    title: str
    count: int | None
    visibility: str | None
    cursor: str | None = None
    state: str = "unread"
    error: str = ""

    def view(self):
        # Neither media IDs nor continuation tokens belong in the browser.
        return dict(
            title=self.title,
            count=self.count,
            visibility=self.visibility,
            state=self.state,
            error=self.error,
        )


class Feed:
    def __init__(self):
        self.plan_id = None
        self.folders = []
        self.rows = []
        self.keys = {}
        self.cache = {}
        self.finished = False
        self.error = ""
        self.stopped = Event()
        self.rate_limited = False
        self.lock = Lock()
        self._guard = Lock()
        self._loop = None
        self._wake = asyncio.Event()
        self._serial = 0
        self._active = None
        self.dismiss = None

    async def collect(self, call, pause=0.55):
        """Read the folder directory only. A directory entry is not consent to open it."""
        args = {"source": "favorites", "limit": 30}
        pending = []
        while not self.stopped.is_set():
            data = await _page(call, args)
            pending.extend(data["items"])
            if data.get("partial_error"):
                self.error = SuiError(data["partial_error"]).code
                self.rate_limited = self.error == "RATE_LIMITED"
                break
            if not data["next_cursor"]:
                break
            args = {**args, "cursor": data["next_cursor"]}
            await asyncio.sleep(pause)
        with self._guard:
            self.folders = [
                _Folder(f["media_id"], f["title"], f["media_count"], f.get("visibility"))
                for f in pending
            ]
            self.finished = True

    def _append(self, slot, data):
        folder = self.folders[slot]
        for video in data["items"]:
            rid = str(len(self.rows))
            self.keys[rid] = video.get("cover_key")
            self.rows.append(
                dict(
                    id=rid,
                    folder=slot,
                    title=video["title"] or "未命名视频",
                    uploader=video["uploader"],
                    time=duration(video["duration_sec"]),
                    available=bool(video["bvid"]),
                    invalid=video.get("invalid_candidate") is True,
                    bvid=video["bvid"],
                )
            )
        folder.cursor = data["next_cursor"]
        if not folder.cursor:
            folder.state = "complete"
            self._active = None

    def _fail(self, code):
        if code == "RATE_LIMITED":
            self.error = code
            self.rate_limited = True
        if self._active is not None:
            folder = self.folders[self._active]
            folder.state, folder.error = "failed", code
            self._active = None

    async def _load_page(self, call, slot, serial):
        folder = self.folders[slot]
        args = dict(source="favorites", target=folder.media_id, limit=20, include_cover=True)
        if folder.cursor:
            args["cursor"] = folder.cursor
        try:
            data = await _page(call, args)
            error = data.get("partial_error")
        except SuiError as exc:
            data, error = None, exc.code
        if error in {"LOGIN_REQUIRED", "SESSION_EXPIRED"}:
            raise SuiError(error)
        with self._guard:
            # Discard late pages after a pause, switch or close. Throttling is global.
            current = serial == self._serial and not self.stopped.is_set()
            if current and data:
                self._append(slot, data)
            if error and (current or error == "RATE_LIMITED"):
                self._fail(SuiError(error).code)

    async def serve(self, call, pause=0.55, *, check_login=None):
        """Keep one local reader; sleep between explicit folder requests."""
        self._loop = asyncio.get_running_loop()
        await self.collect(call, pause=0)  # Directory continuations reuse the local projection.
        while not self.stopped.is_set():
            if check_login is None:
                await self._wake.wait()
            else:
                # A preview may sit idle while the CLI or a browser signs out.
                # Consult local state only; never poll the platform in the background.
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=2)
                except TimeoutError:
                    try:
                        await check_login()
                    except SuiError as exc:
                        if exc.code != "SESSION_BUSY":
                            raise
                    continue
            self._wake.clear()
            while not self.stopped.is_set():
                with self._guard:
                    slot, serial = self._active, self._serial
                    if slot is None:
                        break
                    if self.rate_limited:
                        self._fail("RATE_LIMITED")
                        break
                await self._load_page(call, slot, serial)
                if self._active is not None:
                    await asyncio.sleep(pause)

    def close(self):
        self.stopped.set()
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    async def read(self):
        # The owner's read-only window never starts or impersonates an MCP host.
        recent = RecentFavorites()
        searches = SearchSession(fixed_login=True)

        async def check_login():
            cookies = await app.session().cookies(refresh=False)
            if not cookies:
                raise SuiError("LOGIN_REQUIRED")
            if not searches.same_login(cookies["SESSDATA"], generation()):
                raise SuiError("SESSION_EXPIRED")

        async def listing(_tool, args):
            reply = await app.list_videos(**args, recent=recent, searches=searches)
            if not reply.get("error"):
                await check_login()
            return reply

        try:
            await self.serve(listing, check_login=check_login)
        except SuiError as exc:
            self.error = exc.code
            self.rate_limited = exc.code == "RATE_LIMITED"
        except Exception:
            self.error = self.error or "NETWORK_ERROR"
        finally:
            dismiss = None
            with self._guard:
                self.stopped.set()
                if self._active is not None:
                    self._fail(self.error or "NETWORK_ERROR")
                if self.folders and self.error in {"LOGIN_REQUIRED", "SESSION_EXPIRED"}:
                    self.folders.clear()
                    self.rows.clear()
                    self.keys.clear()
                    self.cache.clear()
                    dismiss = self.dismiss
                self.finished = True
            if dismiss:
                dismiss()

    def _select(self, request):
        if not isinstance(request, dict) or "slot" not in request or "serial" not in request:
            raise ValueError("INVALID_REQUEST")
        slot, serial = request["slot"], request["serial"]
        if type(serial) is not int or (
            slot is not None and (type(slot) is not int or not 0 <= slot < len(self.folders))
        ):
            raise ValueError("INVALID_REQUEST")
        # pywebview bridge calls can arrive from different threads, out of order.
        if serial <= self._serial or self.stopped.is_set():
            return
        self._serial = serial
        if self._active is not None:
            self.folders[self._active].state = "paused"
            self._active = None
        if slot is None or self.folders[slot].state == "complete":
            return
        folder = self.folders[slot]
        if self.rate_limited or folder.error:
            if request.get("retry") is not True:
                return
            self.rate_limited = False
            self.error = ""
            folder.error = ""
        self._active = slot
        folder.state = "reading"
        self._loop.call_soon_threadsafe(self._wake.set)

    def favorites(self, offset, request=None):
        with self._guard:
            if type(offset) is not int or not 0 <= offset <= len(self.rows):
                raise ValueError("INVALID_CURSOR")
            if request is not None:
                self._select(request)
            return dict(
                folders=[f.view() for f in self.folders],
                rows=self.rows[offset:],
                done=self.finished and self._active is None,
                error=self.error,
            )

    async def _images(self, ids):
        limit = asyncio.Semaphore(4)
        network = Network()

        async def fetch(key):
            async with limit:
                if key not in self.cache and not self.stopped.is_set() and not self.rate_limited:
                    try:
                        image = await thumbnail(network, key)
                        if not self.stopped.is_set():
                            self.cache[key] = image
                    except SuiError as exc:
                        if exc.code == "RATE_LIMITED":
                            self.rate_limited = True
                            self.error = exc.code
                        if not self.stopped.is_set():
                            self.cache[key] = None

        async with network.pool():
            await asyncio.gather(*(fetch(key) for key in {self.keys.get(i) for i in ids} if key))

    def covers(self, ids):
        if not isinstance(ids, list) or len(ids) > 16:
            raise ValueError("INVALID_REQUEST")
        ids = [i for i in ids if isinstance(i, str) and i in self.keys]
        with self.lock:
            if any((key := self.keys.get(i)) and key not in self.cache for i in ids):
                if self.plan_id:
                    with diagnostics.approval(app.home(), "review_covers", self.plan_id) as trace:
                        asyncio.run(self._images(ids))
                        if trace.failures:
                            trace.code = (
                                "RATE_LIMITED" if self.rate_limited else next(iter(trace.failures))
                            )
                else:
                    asyncio.run(self._images(ids))
            return {i: self.cache.get(self.keys.get(i)) for i in ids}


def preview_window(feed):
    from .window import shell

    win = shell("SuiBili  ·  真实收藏 / 只读")
    feed.dismiss = win.destroy
    win.expose(feed.favorites, feed.covers)
    win.events.closing += feed.close
    return win


def run():
    import webview

    feed = Feed()
    preview_window(feed)
    Thread(target=asyncio.run, args=(feed.read(),), daemon=True).start()
    webview.start(gui="edgechromium")
