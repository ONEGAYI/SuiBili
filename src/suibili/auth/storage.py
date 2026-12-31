"""A locked session and a common, atomic store for private local records."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import blake2b
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from suibili import diagnostics
from suibili.contracts import SuiError

from . import vault

try:
    import win32crypt
except ImportError:
    win32crypt = None

_PLATFORM = sys.platform
_UI_FORBIDDEN = 1  # CRYPTPROTECT_UI_FORBIDDEN; never set CRYPTPROTECT_LOCAL_MACHINE.
_Token = Annotated[str, Field(pattern=r"^[!-:<-~]+$")]
_Space = Annotated[str, Field(pattern=r"^account-[a-f0-9]{32}$")]
_Generation = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


def backend_name(home: Path) -> str:
    """Safe for an offline diagnostic. No key or session is opened."""
    try:
        return vault.select(home, _PLATFORM)
    except SuiError:
        return "unsupported"


def _require_backend(home: Path) -> str:
    name = vault.select(home, _PLATFORM)
    if name == "windows_dpapi" and _PLATFORM == "win32" and win32crypt is not None:
        return name
    if name in ("encrypted_file", "secret_service") and _PLATFORM == "linux":
        return name
    raise SuiError("STORE_UNAVAILABLE")


class SignedOut(BaseModel):
    """Keep ordinary sign-out bound to the former account, without login material."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    note_space: _Space | None = None
    session_id: _Generation | None = None


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    ticket: _Token = Field(repr=False)
    csrf: _Token = Field(repr=False)
    refresh_token: _Token = Field(repr=False)
    checked_at: float
    pending_confirmation: _Token | None = Field(default=None, repr=False)
    expired: bool = False
    note_space: _Space | None = Field(default=None, repr=False)
    session_id: _Generation | None = Field(default=None, repr=False)

    def expire(self) -> None:
        self.expired = True
        self.session_id = uuid4().hex

    def cookies(self) -> dict[str, str]:
        return {"SESSDATA": self.ticket, "bili_jct": self.csrf}


class Store:
    def __init__(self, home: Path):
        self.path = home / "session.dpapi"
        self._lock_path = home / "session.lock"
        self._signed_out = home / "web" / "signed-out.dpapi"

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Serialize entire transitions across CLI/MCP processes without blocking asyncio."""
        _require_backend(self.path.parent)
        try:
            vault.prepare(self.path.parent)
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            handle = os.fdopen(os.open(self._lock_path, flags, 0o600), "r+b")
        except OSError:
            raise SuiError("STORE_ERROR") from None
        with handle:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SuiError("SESSION_BUSY") from None
            # Closing this handle releases the lock, even on cancellation/process exit.
            yield

    def load(self) -> Credentials:
        diagnostics.stage("session_load")
        try:
            return Credentials.model_validate_json(self._unseal(self.path))
        except ValidationError:
            raise SuiError("STORE_ERROR") from None

    def snapshot(self) -> Credentials | SignedOut:
        """Atomic readback; never wait on a live favorite execution."""
        if self.path.exists():
            return self.load()
        if self._signed_out.exists():
            try:
                return SignedOut.model_validate_json(self._unseal(self._signed_out))
            except ValidationError:
                raise SuiError("STORE_ERROR") from None
        return SignedOut()

    def prepare_login(self) -> Credentials | SignedOut:
        """Under lock. Fail before requesting any QR if the old vault cannot open."""
        try:
            name = _require_backend(self.path.parent)
            if name != "windows_dpapi":
                vault.cipher(self.path.parent, name, create=True)
            snapshot = self.snapshot()
            seed = self.path.with_name("note-seed.dpapi")
            if seed.exists():
                if len(self._unseal(seed)) != 32:
                    raise SuiError("STORE_ERROR")
            elif snapshot.note_space is not None:
                raise SuiError("STORE_ERROR")
            return snapshot
        except OSError:
            raise SuiError("STORE_ERROR") from None

    def save(self, state: Credentials) -> None:
        diagnostics.stage("session_save")
        if state.session_id is None:
            state.session_id = uuid4().hex
        self._seal(self.path, state.model_dump_json().encode())

    @contextmanager
    def install(self, candidate: Credentials | None) -> Iterator[None]:
        """Under the session lock. Undo a candidate login if saving its browser binding fails."""
        if candidate is None:
            yield  # Pairing an already active session needs no session write.
            return
        try:
            original = self.path.read_bytes() if self.path.exists() else None
            self.save(candidate)
            try:
                yield
            except SuiError:
                if original is None:
                    self.path.unlink(missing_ok=True)
                else:
                    vault.write(self.path, original)
                raise
        except OSError:
            raise SuiError("STORE_ERROR") from None

    def partition(self, mid: int) -> str:
        """Under the session lock. Keep only a per-install random key across logout."""
        if type(mid) is not int or mid <= 0:
            raise SuiError("AUTH_RESPONSE_INVALID")
        path = self.path.with_name("note-seed.dpapi")
        if path.exists():
            seed = self._unseal(path)
            if len(seed) != 32:
                raise SuiError("STORE_ERROR")
        else:
            if self.snapshot().note_space is not None:
                raise SuiError("STORE_ERROR")
            seed = os.urandom(32)
            self._seal(path, seed)
        # Avoid enumerable UID-derived names and cross-installation correlation.
        tag = blake2b(str(mid).encode(), key=seed, digest_size=16).hexdigest()
        return f"account-{tag}"

    @staticmethod
    def _unseal(path: Path) -> bytes:
        try:
            name = _require_backend(vault.home_for(path))
            if name != "windows_dpapi":
                return vault.unseal(path, name)
            return win32crypt.CryptUnprotectData(
                path.read_bytes(), None, None, None, _UI_FORBIDDEN
            )[1]
        except SuiError:
            raise
        except Exception:
            raise SuiError("STORE_ERROR") from None

    @staticmethod
    def _seal(path: Path, raw: bytes) -> None:
        try:
            home = vault.home_for(path)
            name = _require_backend(home)
            vault.prepare(home)
            if path.parent != home:
                vault.prepare(path.parent)
            if path.exists() or path.is_symlink():
                Store._unseal(path)  # Cannot replace unreadable records, even at login.
            if name == "windows_dpapi":
                sealed = win32crypt.CryptProtectData(
                    raw, "SuiBili", None, None, None, _UI_FORBIDDEN
                )
            else:
                sealed = vault.seal(path, raw, name)
            vault.write(path, sealed)
        except SuiError:
            raise
        except Exception:
            raise SuiError("STORE_ERROR") from None

    def clear(self) -> None:
        if not self.path.exists() and not self._lock_path.exists():
            return
        with self.locked():
            self.clear_locked()

    def clear_locked(self, *, forget_account: bool = False) -> None:
        diagnostics.stage("session_clear")
        previous = self.snapshot()
        # Only a verified owner's explicit clear releases the next login. Do not
        # discard the partition seed, prior records, or any revoked-client state.
        signed_out = SignedOut(
            note_space=None if forget_account else previous.note_space,
            session_id=uuid4().hex,
        )
        self._seal(self._signed_out, signed_out.model_dump_json().encode())
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise SuiError("STORE_ERROR") from None
