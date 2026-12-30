"""Local, read-only favorites viewer. No database, proposed actions or approval bridge."""

import asyncio
import base64
import os
import re
import sys
from io import BytesIO
from pathlib import Path
from threading import Event, Lock, Thread

from PIL import Image

from suibili.contracts import SuiError
from suibili.network import Network


def duration(seconds):
    if type(seconds) is not int or seconds <= 0:
        return ""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


async def thumbnail(network, key):
    """Anonymous static CDN only. No arbitrary URL, redirects, SVG, or full-size files."""
    if not isinstance(key, str) or not re.fullmatch(
        r"i[012]/[a-fA-F0-9]{32,64}\.(?:jpe?g|png|webp)", key
    ):
        return None
    server, name = key.split("/")
    url = f"https://{server}.hdslb.com/bfs/archive/{name}@320w_180h_1c.webp"
    async with network._open("GET", url, timeout=7) as response:
        if response.status_code != 200:
            return None
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16384):
            body.extend(chunk)
            if len(body) > 256 * 1024:
                return None
    try:
        with Image.open(BytesIO(body), formats=["WEBP", "JPEG", "PNG"]) as pic:
            if max(pic.size) > 640 or getattr(pic, "is_animated", False):
                return None
            pic.load()
            mime = Image.MIME[pic.format]
    except (OSError, ValueError, Image.DecompressionBombError, KeyError):
        return None
    return "data:" + mime + ";base64," + base64.b64encode(body).decode("ascii")


class Feed:
    def __init__(self):
        self.folders = []
        self.rows = []
        self.keys = {}
        self.cache = {}
        self.finished = False
        self.error = ""
        self.stopped = Event()
        self.rate_limited = False
        self.lock = Lock()

    async def collect(self, call, pause=0.55):
        async def pages(**options):
            cursor = None
            while not self.stopped.is_set() and not self.rate_limited:
                args = {"source": "favorites", "limit": 30, **options}
                if cursor is not None:
                    args["cursor"] = cursor
                reply = await call("bili_list", args)
                data = reply.structuredContent
                if reply.isError or not data or data.get("error"):
                    raise SuiError((data or {}).get("error", "BAD_RESPONSE"))
                yield data["items"]
                cursor = data["next_cursor"]
                if not cursor:
                    return
                await asyncio.sleep(pause)

        pending = []
        async for group in pages():
            pending.extend(group)
        self.folders = [{"title": f["title"], "count": f["media_count"]} for f in pending]
        for slot, folder in enumerate(pending):
            if self.stopped.is_set() or self.rate_limited:
                break
            await asyncio.sleep(pause)
            async for page in pages(target=folder["media_id"], include_cover=True):
                for video in page:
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
        if self.rate_limited:
            raise SuiError("RATE_LIMITED")
        self.finished = True

    async def read(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = {"PYTHONUTF8": "1"}
        if os.environ.get("SUIBILI_HOME"):
            env["SUIBILI_HOME"] = os.environ["SUIBILI_HOME"]
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("python.exe")),
            args=["-I", "-B", "-m", "suibili", "mcp", "--access", "favorites"],
            env=env,
        )
        try:
            async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as client:
                await client.initialize()
                try:
                    await self.collect(client.call_tool)
                except SuiError as exc:
                    self.error = exc.code
                    self.rate_limited = exc.code == "RATE_LIMITED"
        except Exception:
            self.error = self.error or "NETWORK_ERROR"
        finally:
            self.finished = True

    def favorites(self, offset):
        if type(offset) is not int or not 0 <= offset <= len(self.rows):
            raise ValueError("INVALID_CURSOR")
        done = self.finished
        return dict(folders=self.folders, rows=self.rows[offset:], done=done, error=self.error)

    async def _images(self, ids):
        limit = asyncio.Semaphore(4)
        network = Network()

        async def fetch(key):
            async with limit:
                if key not in self.cache and not self.stopped.is_set() and not self.rate_limited:
                    try:
                        self.cache[key] = await thumbnail(network, key)
                    except SuiError as exc:
                        if exc.code == "RATE_LIMITED":
                            self.rate_limited = True
                            self.error = exc.code
                        self.cache[key] = None

        async with network.pool():
            await asyncio.gather(*(fetch(key) for key in {self.keys[i] for i in ids} if key))

    def covers(self, ids):
        if not isinstance(ids, list) or len(ids) > 16:
            raise ValueError("INVALID_REQUEST")
        ids = [i for i in ids if isinstance(i, str) and i in self.keys]
        with self.lock:
            if any(self.keys[i] and self.keys[i] not in self.cache for i in ids):
                asyncio.run(self._images(ids))
            return {i: self.cache.get(self.keys[i]) for i in ids}


def preview_window(feed):
    from .window import shell

    win = shell("SuiBili  ·  真实收藏 / 只读")
    win.expose(feed.favorites, feed.covers)
    win.events.closing += feed.stopped.set
    return win


def run():
    import webview

    feed = Feed()
    preview_window(feed)
    Thread(target=asyncio.run, args=(feed.read(),), daemon=True).start()
    webview.start(gui="edgechromium")
