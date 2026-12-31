"""Owner-only management of the account, in-memory QR challenges and browser trust."""

import asyncio
import base64
import math
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from time import monotonic
from uuid import uuid4

import qrcode

from suibili import app, diagnostics, mcp_access
from suibili.auth import Session
from suibili.auth.browsers import Browser, Trust, device_key
from suibili.auth.storage import Credentials, Store
from suibili.contracts import AuthTransport, SuiError

_CAPACITY = 64


def browser_generation(home: Path, device: str) -> str:
    """Non-secret freshness check, including device revocation and re-pairing."""
    return Browser(device_key(device), Store(home).snapshot(), Trust.load(home)).generation()


@dataclass(repr=False)
class _Attempt:
    key: str
    stamp: tuple
    switch: bool
    check_legacy: bool
    deadline: float
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "waiting"
    image: str | None = None
    error: str | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None

    def live(self) -> bool:
        return self.status in ("waiting", "scanned") and monotonic() < self.deadline

    def show(self, url: str) -> None:
        if not self.live():
            raise asyncio.CancelledError
        with BytesIO() as buffer:
            qrcode.make(url).save(buffer, format="PNG")
            self.image = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
        self.ready.set()

    def scanned(self) -> None:
        if not self.live():
            raise asyncio.CancelledError
        self.status = "scanned"
        self.image = None

    def cancel(self) -> None:
        if self.status in ("waiting", "scanned"):
            self.status = "cancelled"
            self.image = None
            if self.task:
                self.task.cancel()
            self.ready.set()

    def poll(self) -> dict:
        if self.error:
            raise SuiError(self.error)
        if self.status == "waiting" and self.image:
            return {"status": "waiting", "qr": self.image}
        return {"status": self.status}


class Identity:
    """One instance per management service. No page or HTTP request owns a poller."""

    def __init__(
        self,
        home: Path,
        *,
        transport: AuthTransport | None = None,
        timeout: float = 180,
    ):
        self.home = home
        self.store = Store(home)
        self.session = Session(home, transport if transport is not None else app.Network())
        self.timeout = timeout
        self._attempts: dict[str, _Attempt] = {}
        # Completed results outlive QR expiry, not service restart. Only the
        # browser digest, local attempt ID and resulting generation are needed.
        self._verified: dict[str, tuple[str, str]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def _browser(self, key: str) -> Browser:
        return Browser(key, self.store.snapshot(), Trust.load(self.home))

    async def authorize(self, device: str) -> str:
        if diagnostics.is_mcp() or self._closed:
            raise SuiError("ACCESS_DENIED")
        return self._browser(device_key(device)).authorize()

    async def generation(self, device: str) -> str:
        return browser_generation(self.home, device)

    async def dispatch(
        self,
        action: str,
        data: dict,
        device: str,
        *,
        expected_generation: str | None = None,
    ) -> dict:
        if diagnostics.is_mcp() or self._closed:
            raise SuiError("ACCESS_DENIED")
        key = device_key(device)
        if not isinstance(data, dict):
            raise SuiError("INVALID_REQUEST")
        if action == "auth.status" and not data:
            return self._browser(key).status()
        if action == "auth.start" and not data.keys() - {"switch"}:
            switch = data.get("switch", False)
            if type(switch) is not bool:
                raise SuiError("INVALID_REQUEST")
            return await self._start(key, switch, expected_generation)
        if action == "auth.logout" and set(data) == {"clear"} and type(data["clear"]) is bool:
            return self._logout(key, data["clear"], expected_generation)
        ident = data.get("id")
        if (
            set(data) != {"id"}
            or not isinstance(ident, str)
            or not re.fullmatch("[0-9a-f]{32}", ident)
        ):
            raise SuiError("INVALID_REQUEST")
        if action == "auth.revoke":
            with Trust.locked(self.home):
                browser = self._browser(key)
                browser.trust.revoke(browser.authorize(expected_generation), ident)
                browser.trust.save(self.home)
            return {"ok": True}
        attempt = self._attempts.get(key)
        valid = attempt is not None and attempt.id == ident
        receipt = self._verified.get(key)
        if action == "auth.cancel":
            if valid:
                attempt.cancel()
            if receipt and receipt[0] == ident:
                del self._verified[key]
            return {"ok": True}
        if action == "auth.poll":
            if receipt and receipt[0] == ident:
                browser = self._browser(key)
                try:
                    browser.authorize(receipt[1])
                except SuiError:
                    del self._verified[key]
                    return {"status": "expired"}
                return {"status": "verified"}
            if not valid or monotonic() >= attempt.deadline:
                return {"status": "expired"}
            return attempt.poll()
        raise SuiError("INVALID_REQUEST")

    def _logout(self, key: str, clear: bool, expected: str | None) -> dict:
        with self.store.locked(), Trust.locked(self.home):
            browser = self._browser(key)
            space = browser.authorize(expected)
            if clear:
                mcp_access.clear_account(self.home, space)
                del browser.trust.accounts[space]
                browser.trust.save(self.home)
            self.store.clear_locked(forget_account=clear)
        return {"ok": True}

    async def _start(self, key: str, switch: bool, expected: str | None) -> dict:
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise SuiError("LOGIN_TIMEOUT")
        with self.store.locked():
            initial = Browser(key, self.store.prepare_login(), Trust.load(self.home))
            if switch:
                # Never turn a new-device challenge into an account switch.
                initial.generation(expected)
            stamp = initial.stamp()
            check_legacy = isinstance(initial.state, Credentials) and not initial.state.note_space
        for old_key, old in list(self._attempts.items()):
            if old_key == key or monotonic() >= old.deadline:
                old.cancel()
                del self._attempts[old_key]
        if len(self._attempts) >= _CAPACITY:
            raise SuiError("RATE_LIMITED")
        self._verified.pop(key, None)
        attempt = _Attempt(key, stamp, switch, check_legacy, monotonic() + self.timeout)
        self._attempts[key] = attempt
        task = asyncio.create_task(self._run(attempt))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        attempt.task = task
        await attempt.ready.wait()
        if attempt.error:
            raise SuiError(attempt.error)
        return {"id": attempt.id}

    async def _run(self, attempt: _Attempt) -> None:
        try:
            async with asyncio.timeout(attempt.deadline - monotonic()) as timer:
                candidate, mid = await self.session.scan(attempt.show, attempt.scanned)
                # A timer can fire a clock tick early, and a transport can swallow
                # its cancellation. Neither that signal nor the absolute cutoff
                # (checked by live() and under the commit lock) may be ignored.
                if timer.expired():
                    raise TimeoutError
                if not attempt.live():
                    return
                # An old CLI login may predate note partitions. Prove the old
                # account as well, without changing it on a wrong-account scan.
                if attempt.check_legacy:
                    prior = self._browser(attempt.key)
                    if prior.stamp() != attempt.stamp:
                        raise SuiError("SESSION_BUSY")
                    if prior.state.expired:
                        raise SuiError("ACCESS_DENIED")
                    previous_mid = await self.session.verified_mid(prior.state)
                    if timer.expired():
                        raise TimeoutError
                    if previous_mid != mid:
                        raise SuiError("ACCESS_DENIED")
                self._commit(attempt, candidate, mid)
        except TimeoutError:
            attempt.status = "expired"
        except SuiError as exc:
            if exc.code == "LOGIN_EXPIRED":
                attempt.status = "expired"
            elif exc.code in {"ACCESS_DENIED", "SESSION_BUSY", "STORE_ERROR", "STORE_UNAVAILABLE"}:
                attempt.error = exc.code
            else:
                attempt.error = "LOGIN_FAILED"
        except Exception:
            attempt.error = "LOGIN_FAILED"
        finally:
            attempt.image = None
            attempt.ready.set()
            attempt.task = None

    def _commit(self, attempt: _Attempt, candidate: Credentials, mid: int) -> None:
        # The only account mutation after any network await. Serialize with CLI,
        # rotation, revocation and the entire accepted favorite write lease.
        key = attempt.key
        with self.store.locked(), Trust.locked(self.home):
            current = self._browser(key)
            if self._closed or self._attempts.get(key) is not attempt or not attempt.live():
                return
            if current.stamp() != attempt.stamp:
                raise SuiError("SESSION_BUSY")
            if attempt.switch:
                current.generation()
            space = self.store.partition(mid)
            state = current.state
            if not attempt.switch and state.note_space and space != state.note_space:
                raise SuiError("ACCESS_DENIED")
            current.trust.bind(space, mid, key)
            update = None
            if isinstance(state, Credentials) and not state.expired and not attempt.switch:
                # Pair to the active account; never replace its ticket or in-flight rotation.
                if not state.note_space or not state.session_id:
                    state.note_space = space
                    update = state
            else:
                candidate.note_space = space
                update = candidate
            with self.store.install(update):
                current.trust.save(self.home)
            generation = Browser(key, update or state, current.trust).generation()
            del self._attempts[key]
            if len(self._verified) >= _CAPACITY:
                del self._verified[next(iter(self._verified))]
            self._verified[key] = (attempt.id, generation)

    async def close(self) -> None:
        self._closed = True
        for attempt in self._attempts.values():
            attempt.cancel()
        self._attempts.clear()
        self._verified.clear()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
