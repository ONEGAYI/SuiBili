"""QR and refresh flow adapted from agy-bili © 2026 agy-bili Contributors (MIT)."""

import asyncio
import math
import re
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, time
from urllib.parse import parse_qs, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from pydantic import ValidationError

from suibili import diagnostics
from suibili.contracts import AuthTransport, SuiError

from .storage import Credentials, Store

_CHECK_INTERVAL = 12 * 3600
_POLL_INTERVAL = 2
_UNREAD = object()  # An older session actually read from disk may have session_id=None.
_REFRESH_KEY = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""


def _correspond(timestamp: int) -> str:
    key = serialization.load_pem_public_key(_REFRESH_KEY)
    encrypted = key.encrypt(
        f"refresh_{timestamp}".encode(),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return "correspond:" + encrypted.hex()


def _code(payload: dict, error: str) -> int:
    # JSON false and 0.0 compare equal to 0 in Python; only integer codes drive state.
    code = payload.get("code")
    if type(code) is not int:
        raise SuiError(error)
    diagnostics.api_code(code)
    return code


def _payload(response: httpx.Response, error: str) -> dict:
    try:
        result = response.json()
    except ValueError:
        raise SuiError(error) from None
    if not response.is_success or not isinstance(result, dict):
        raise SuiError(error)
    code = _code(result, error)
    if code == -101:
        raise SuiError("SESSION_EXPIRED")
    if code != 0:
        raise SuiError(error)
    data = result.get("data")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SuiError(error)
    return data


def _credentials(response: httpx.Response, data: dict, error: str) -> Credentials:
    try:
        return Credentials(
            ticket=response.cookies.get("SESSDATA"),
            csrf=response.cookies.get("bili_jct"),
            refresh_token=data.get("refresh_token"),
            checked_at=time(),
        )
    except (ValidationError, httpx.CookieConflict):
        raise SuiError(error) from None


def _scan_target(data: dict) -> tuple[str, str]:
    """Only display official login pages. The displayed ticket must match the poll."""
    url, key = data.get("url"), data.get("qrcode_key")
    if not isinstance(url, str) or not isinstance(key, str) or not key:
        raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_FIELDS_MISSING")
    try:
        target = urlsplit(url)
        query = parse_qs(target.query, keep_blank_values=True, max_num_fields=32)
    except ValueError:
        raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_URL_MALFORMED") from None
    if target.scheme != "https" or target.fragment or any(c.isspace() for c in url):
        raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_URL_MALFORMED")
    if target.netloc == "account.bilibili.com":
        if target.path != "/h5/account-h5/auth/scan-web":
            raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_PATH_REJECTED")
        if query.get("qrcode_key") != [key]:
            raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_KEY_MISMATCH")
    elif target.netloc == "passport.bilibili.com":
        # Older passport pages may use a separate, opaque "key" field.
        if "qrcode_key" in query and query["qrcode_key"] != [key]:
            raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_KEY_MISMATCH")
    else:
        raise SuiError("AUTH_RESPONSE_INVALID", reason="QR_HOST_REJECTED")
    return url, key


class Session:
    def __init__(self, home: Path, transport: AuthTransport):
        self._store = Store(home)
        self.transport = transport
        # The operation-scoped reader also remembers the login generation. An
        # identical ticket after an explicit re-login is still a new session.
        self._reader_id = _UNREAD

    async def login(
        self,
        show: Callable[[str], None],
        *,
        timeout: float = 180,
        on_scanned: Callable[[], None] | None = None,
    ) -> None:
        """Explicit local CLI login. Never persist a pending QR challenge."""
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        if not math.isfinite(timeout) or timeout <= 0:
            raise SuiError("LOGIN_TIMEOUT")
        with self._store.locked():
            self._store.prepare_login()
            deadline = monotonic() + timeout
            task = asyncio.current_task()
            cancellations = task.cancelling()
            try:
                async with asyncio.timeout(timeout) as timer:
                    state, mid = await self.scan(show, on_scanned)
            except TimeoutError:
                raise SuiError("LOGIN_TIMEOUT") from None
            # A transport may deliver a completed response despite cancellation.
            # Preserve explicit window cancellation separately from a timer expiry.
            if task.cancelling() > cancellations:
                raise asyncio.CancelledError
            if timer.expired() or monotonic() >= deadline:
                raise SuiError("LOGIN_TIMEOUT")
            state.note_space = self._store.partition(mid)
            self._store.save(state)

    async def scan(
        self,
        show: Callable[[str], None],
        on_scanned: Callable[[], None] | None,
    ) -> tuple[Credentials, int]:
        """An uncommitted candidate. Web must still compare the original session under lock."""
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        data = _payload(await self.transport.request("GET", "qr_start"), "LOGIN_FAILED")
        url, key = _scan_target(data)
        diagnostics.stage("qr_display")
        show(url)
        while True:
            response = await self.transport.request("GET", "qr_poll", params={"qrcode_key": key})
            data = _payload(response, "LOGIN_FAILED")
            status = _code(data, "LOGIN_FAILED")
            if status in (86090, 0) and on_scanned is not None:
                on_scanned()
                on_scanned = None
            match status:
                case 86101 | 86090:
                    await asyncio.sleep(_POLL_INTERVAL)
                case 86038:
                    raise SuiError("LOGIN_EXPIRED")
                case 0:
                    state = _credentials(response, data, "LOGIN_FAILED")
                    mid = await self.verified_mid(state)
                    if mid is None:
                        raise SuiError("LOGIN_FAILED")
                    return state, mid
                case _:
                    raise SuiError("LOGIN_FAILED")

    async def verified_mid(self, state: Credentials) -> int | None:
        try:
            response = await self.transport.request(
                "GET", "profile", cookies={"SESSDATA": state.ticket}
            )
            data = _payload(response, "AUTH_RESPONSE_INVALID")
        except SuiError as exc:
            if exc.code == "SESSION_EXPIRED":
                return None
            raise
        if not isinstance(data.get("isLogin"), bool):
            raise SuiError("AUTH_RESPONSE_INVALID", reason="PROFILE_FLAG_INVALID")
        if not data["isLogin"]:
            return None
        mid = data.get("mid")
        if type(mid) is not int or mid <= 0:
            raise SuiError("AUTH_RESPONSE_INVALID")
        if state.note_space and self._store.partition(mid) != state.note_space:
            raise SuiError("AUTH_RESPONSE_INVALID")
        return mid

    async def status(self, *, verify: bool = False) -> dict[str, bool | None]:
        if not self._store.path.exists():
            return {"logged_in": False, "remote_valid": None}
        if not verify:
            return {"logged_in": not self._store.load().expired, "remote_valid": None}
        with self._store.locked():
            state = self._store.load()
            remote = not state.expired and await self.verified_mid(state) is not None
            if not remote and not state.expired:
                state.expire()
                self._store.save(state)
            return {"logged_in": not state.expired, "remote_valid": remote}

    def logout(self) -> None:
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        self._store.clear()

    def expire_if_current(self, expected_ticket: str) -> None:
        """A remote rejection applies only to the ticket sent with that request."""
        if not self._store.path.exists():
            return
        with self._store.locked():
            self._expire_locked(expected_ticket, self._reader_id)

    def _expire_locked(self, expected_ticket: str, generation) -> None:
        if not self._store.path.exists():
            return
        state = self._store.load()
        if self._matches(state, expected_ticket, generation) and not state.expired:
            state.expire()
            self._store.save(state)

    @staticmethod
    def _matches(state: Credentials, expected_ticket: str, generation) -> bool:
        return state.ticket == expected_ticket and (
            generation is _UNREAD or generation == state.session_id
        )

    async def note_space(
        self, *, allow_lookup: bool = False, expected_ticket: str | None = None
    ) -> str:
        """Only a verified reader's scope; offline reads never validate or rotate remotely."""
        if not self._store.path.exists():
            raise SuiError("SESSION_BUSY" if expected_ticket is not None else "LOGIN_REQUIRED")

        def read() -> Credentials:
            if not self._store.path.exists():  # Logout won the race before lock acquisition.
                raise SuiError("SESSION_BUSY")
            state = self._store.load()
            if expected_ticket is not None and not self._matches(
                state, expected_ticket, self._reader_id
            ):
                raise SuiError("SESSION_BUSY")
            if state.expired:
                raise SuiError("SESSION_EXPIRED")
            return state

        try:
            with self._store.locked():
                state = read()
                if state.note_space:
                    return state.note_space
                if allow_lookup is not True:
                    raise SuiError("LOGIN_REQUIRED")
                mid = await self.verified_mid(state)
                if mid is None:
                    state.expire()
                    self._store.save(state)
                    raise SuiError("SESSION_EXPIRED")
                state.note_space = self._store.partition(mid)
                self._store.save(state)
                return state.note_space
        except SuiError as exc:
            if exc.code != "SESSION_BUSY" or allow_lookup is True:
                raise
            # A favorite execution holds the write lease throughout. An already
            # bound, atomic snapshot remains readable for status-only requests.
            state = read()
            if not state.note_space:
                raise
            return state.note_space

    async def cookies(self, *, refresh: bool = True) -> dict[str, str]:
        """MCP reads never initiate rotation or confirmation."""
        if not self._store.path.exists():
            return {}
        if not refresh or diagnostics.is_mcp():
            state = self._store.load()
            if state.expired:
                raise SuiError("SESSION_EXPIRED")
            self._reader_id = state.session_id
            return {"SESSDATA": state.ticket}
        with self._store.locked():
            state = self._store.load()
            if state.expired:
                raise SuiError("SESSION_EXPIRED")
            try:
                if state.pending_confirmation:
                    await self._confirm(state)
                elif not 0 <= time() - state.checked_at < _CHECK_INTERVAL:
                    state = await self._check(state)
            except SuiError as exc:
                if exc.code == "SESSION_EXPIRED":
                    state = self._store.load()
                    state.expire()
                    self._store.save(state)
                raise
            self._reader_id = state.session_id
            return {"SESSDATA": state.ticket}

    @contextmanager
    def favorite_lease(self, expected_space: str, *, session_id: str | None = None):
        """Only after a local user decision. Hold the session lock through verification."""
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        with self._store.locked():
            if not self._store.path.exists():
                raise SuiError("SESSION_BUSY")
            state = self._store.load()
            if not expected_space or state.expired or state.note_space != expected_space:
                raise SuiError("SESSION_BUSY")
            if session_id is not None and state.session_id != session_id:
                raise SuiError("SESSION_BUSY")
            try:
                yield state.cookies()
            except SuiError as exc:
                if exc.code == "SESSION_EXPIRED":
                    # The execution may use a newer ticket than the preview.
                    # Reuse our lease rather than acquiring a second session lock.
                    self._expire_locked(state.ticket, state.session_id)
                raise

    async def _check(self, state: Credentials) -> Credentials:
        cookies = state.cookies()
        response = await self.transport.request(
            "GET", "cookie_info", cookies=cookies, params={"csrf": state.csrf}
        )
        data = _payload(response, "REFRESH_FAILED")
        if data.get("refresh") is False:
            state.checked_at = time()
            self._store.save(state)
            return state
        timestamp = data.get("timestamp")
        if data.get("refresh") is not True or type(timestamp) is not int or timestamp <= 0:
            raise SuiError("REFRESH_FAILED")

        proof = await self.transport.request("GET", _correspond(timestamp), cookies=cookies)
        match = re.search(r'<div id="1-name">([^<]+)</div>', proof.text)
        if not proof.is_success or not match or not match[1].strip():
            raise SuiError("REFRESH_FAILED")
        rotated = await self.transport.request(
            "POST",
            "refresh",
            cookies=cookies,
            data={
                "csrf": state.csrf,
                "refresh_csrf": match[1].strip(),
                "source": "main_web",
                "refresh_token": state.refresh_token,
            },
        )
        data = _payload(rotated, "REFRESH_FAILED")
        updated = _credentials(rotated, data, "REFRESH_FAILED")
        updated.note_space = state.note_space
        updated.session_id = state.session_id
        # Commit the new session before invalidating the old token. Retain only
        # the encrypted confirmation task if interrupted between the two calls.
        updated.pending_confirmation = state.refresh_token
        self._store.save(updated)
        await self._confirm(updated)
        return updated

    async def _confirm(self, state: Credentials) -> None:
        result = await self.transport.request(
            "POST",
            "confirm",
            cookies=state.cookies(),
            data={"csrf": state.csrf, "refresh_token": state.pending_confirmation},
        )
        _payload(result, "CONFIRM_FAILED")
        state.pending_confirmation = None
        self._store.save(state)
