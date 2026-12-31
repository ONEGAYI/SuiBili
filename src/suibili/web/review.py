"""Trusted browser approval adapter. A review ID is only a versioned window handle."""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from uuid import uuid4

from suibili import diagnostics
from suibili.contracts import SuiError
from suibili.favorite_drafts import Inbox
from suibili.favorite_folders import require
from suibili.favorite_review import Review, blocked, display_receipt, indices
from suibili.favorites import local_reviewer

_FIELDS = {
    "review.list": (),
    "review.clear": (),
    "review.open": ("id",),
    "review.reconcile": ("id",),
    "review.status": ("review_id",),
    "review.decline": ("review_id",),
    "review.select": ("review_id", "indices", "serial"),
    "review.revise": ("review_id", "indices"),
    "review.contents": ("review_id", "index", "page", "query"),
    "review.covers": ("review_id", "ids"),
    "review.execute": ("review_id", "indices", "confirmed_deletions"),
}
_IDLE_SECONDS = 30 * 60
_MAX_WINDOWS = 32


def _receipt(row, *, submitted=False):
    """Business outcomes are not API failures; an accepted batch must never be resent."""
    if submitted and row["status"] == "pending":
        return blocked(row.get("error", "SESSION_BUSY"), row["id"])
    result = display_receipt(row)
    if "error" in result:
        result["code"] = result.pop("error")
    return result


@dataclass
class _Window:
    space: str
    device: str
    key: str
    view: Review | None = None
    expected: tuple | None = None
    submitted: bool = False
    running: bool = False
    touched: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def confirm(self, items):
        # Called synchronously by the engine inside its cross-process execution lock.
        expected, self.expected = self.expected, None
        return expected is not None and tuple(items) == expected

    def close(self):
        if self.view:
            self.view.close()


class Reviews:
    """One instance per Web service. The router passes an authenticated device generation."""

    def __init__(self, home: Path):
        self.home = home
        self._windows: dict[str, _Window] = {}
        self._jobs = set()
        self._closed = False

    def _retire(self, *, make_room=False):
        now = monotonic()
        free = [rid for rid, w in self._windows.items() if not w.running and not w.lock.locked()]
        for rid in sorted(free, key=lambda r: self._windows[r].touched):
            if now - self._windows[rid].touched < _IDLE_SECONDS and (
                not make_room or len(self._windows) < _MAX_WINDOWS
            ):
                break
            self._windows.pop(rid).close()

    def _publish(self, window, previous=None):
        if previous is not None:
            del self._windows[previous]
        self._retire(make_room=True)
        if self._closed or len(self._windows) >= _MAX_WINDOWS:
            window.close()
            raise SuiError("SESSION_BUSY")
        # Rotate even if a user checks A, then B, then A again. An old decision is stale.
        rid = uuid4().hex
        self._windows[rid] = window
        window.touched = monotonic()
        return rid

    def _lookup(self, rid, space, device):
        require(isinstance(rid, str))
        window = self._windows.get(rid)
        if not window or window.space != space or window.device != device:
            raise SuiError("ACCESS_DENIED")
        window.touched = monotonic()
        return window

    async def _checker(self, space, confirm, key=None):
        checker = await local_reviewer(False, confirm, request_id=key)
        if checker.inbox.space != space or checker.inbox.home.resolve() != self.home.resolve():
            checker.cancel()
            raise SuiError("ACCESS_DENIED")
        return checker

    async def _open(self, inbox, key, device):
        state = await asyncio.to_thread(inbox.status, key)
        window = _Window(inbox.space, device, key)
        if state["status"] == "pending":
            checker = await self._checker(inbox.space, window.confirm, key)
            window.view = Review(checker, editable=True)
            try:
                state = await window.view.open()
            except SuiError as exc:
                window.close()
                return blocked(exc.code, key)
            if state["status"] == "pending":
                require(state["id"] == key)
                return {**state, "review_id": self._publish(window)}
            # Another desk may have submitted between the cheap lookup and the open.
            window.close()
            window.view = None
            state = await asyncio.to_thread(inbox.status, key)
        if state["status"] == "running":
            window.submitted = True
            return {**_receipt(state), "review_id": self._publish(window)}
        return _receipt(state)

    async def _execute(self, window, data):
        view = window.view
        chosen = view.selection(data["indices"])
        checked = view.checker.checked
        deletes = [i for i in chosen if checked[i].change.action == "delete_folder"]
        require(indices(data["confirmed_deletions"], len(checked)) == deletes)
        window.expected = tuple(checked[i] for i in chosen)
        window.submitted = window.running = True
        loop = asyncio.get_running_loop()
        reply = loop.create_future()

        def deliver(result):
            if not reply.done():
                reply.set_result(result)

        def accepted(receipt):
            # The journal is now durable. Wake the browser before the network preflight.
            loop.call_soon_threadsafe(deliver, _receipt(receipt))

        def write():
            return asyncio.run(view.checker.execute(chosen, accepted=accepted))

        async def run():
            try:
                result = await asyncio.to_thread(write)
                deliver(_receipt(result, submitted=True))
            except SuiError as exc:
                deliver(blocked(exc.code, window.key))
            except Exception:
                deliver(blocked("INTERNAL_ERROR", window.key))
            finally:
                window.running = False
                window.expected = None
                window.touched = monotonic()

        # The service owns this job, not the HTTP task. A disconnected browser
        # can recover the full ID and progress directly from the account's inbox.
        job = asyncio.create_task(run())
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return await asyncio.shield(reply)

    async def dispatch(self, action: str, data: dict, space: str, device: str) -> dict:
        if self._closed or diagnostics.is_mcp() or not device:
            raise SuiError("ACCESS_DENIED")
        require(action in _FIELDS and isinstance(data, dict))
        fields = set(_FIELDS[action])
        optional = {"action", "target"} if action == "review.revise" else set()
        require(fields <= data.keys() <= fields | optional)
        self._retire()
        if action == "review.list":
            records = await asyncio.to_thread(Inbox(self.home, space).list_records)
            return {"items": [display_receipt(record) for record in records]}
        if action == "review.clear":
            await asyncio.to_thread(Inbox(self.home, space).clear_history)
            return {"ok": True}
        if action in {"review.open", "review.reconcile"}:
            key = data["id"]
            require(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key))
            inbox = Inbox(self.home, space)
            if action == "review.open":
                return await self._open(inbox, key, device)
            # A stale tab can still send the old button's request. Return the
            # stored outcome without constructing a platform reader.
            state = await asyncio.to_thread(inbox.status, key)
            if state.get("reconciliation") == "unavailable":
                return _receipt(state)
            checker = await self._checker(space, None)
            return _receipt(await checker.reconcile(key))

        rid = data["review_id"]
        window = self._lookup(rid, space, device)
        if action == "review.status":
            status = await asyncio.to_thread(Inbox(self.home, space).status, window.key)
            return _receipt(status, submitted=window.submitted)
        if action == "review.covers" and window.view:
            ids = data["ids"]
            require(isinstance(ids, list) and len(ids) <= 16)
            images = await asyncio.to_thread(window.view.images.covers, ids)
            return {"images": images}
        async with window.lock:
            # An overlapping save or revision can have rotated the handle while we waited.
            self._lookup(rid, space, device)
            view = window.view
            if action == "review.contents" and view:
                return view.folder_contents(data["index"], data["page"], data["query"])
            if window.submitted or view is None or view.state is None:
                raise SuiError("SESSION_BUSY")
            if action == "review.select":
                ok = view.save_selection(data["indices"], data["serial"])
                return (
                    {"ok": True, "review_id": self._publish(window, rid)} if ok else {"ok": False}
                )
            if action == "review.revise":
                state = await view.revise(data["indices"], data.get("action"), data.get("target"))
                return {**state, "review_id": self._publish(window, rid)}
            if action == "review.decline":
                result = view.checker.reject()
                window.submitted = True
                return _receipt(result)
            require(action == "review.execute")
            return await self._execute(window, data)

    async def close(self):
        self._closed = True
        if self._jobs:
            await asyncio.gather(*self._jobs)
        for window in self._windows.values():
            window.close()
        self._windows.clear()
