"""Windows user-scoped DPAPI. No plaintext storage, even for pending rotations."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import blake2b
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from suibili import diagnostics
from suibili.contracts import SuiError

try:
    import msvcrt

    import win32crypt
except ImportError:
    win32crypt = None

_UI_FORBIDDEN = 1  # CRYPTPROTECT_UI_FORBIDDEN; never set CRYPTPROTECT_LOCAL_MACHINE.
_Token = Annotated[str, Field(pattern=r"^[!-:<-~]+$")]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    ticket: _Token = Field(repr=False)
    csrf: _Token = Field(repr=False)
    refresh_token: _Token = Field(repr=False)
    checked_at: float
    pending_confirmation: _Token | None = Field(default=None, repr=False)
    expired: bool = False
    note_space: str | None = Field(default=None, pattern=r"^account-[a-f0-9]{32}$", repr=False)

    def cookies(self) -> dict[str, str]:
        return {"SESSDATA": self.ticket, "bili_jct": self.csrf}


class Store:
    def __init__(self, home: Path):
        self.path = home / "session.dpapi"
        self._lock_path = home / "session.lock"

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Serialize entire transitions across CLI/MCP processes without blocking asyncio."""
        if win32crypt is None:
            raise SuiError("STORE_UNAVAILABLE")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self._lock_path.open("a+b")
        except OSError:
            raise SuiError("STORE_ERROR") from None
        with handle:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SuiError("SESSION_BUSY") from None
            try:
                yield
            finally:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def load(self) -> Credentials:
        diagnostics.stage("session_load")
        try:
            return Credentials.model_validate_json(self._unseal(self.path))
        except Exception:
            # pywin32 and pydantic exceptions can contain local paths and credentials.
            raise SuiError("STORE_ERROR") from None

    def save(self, state: Credentials) -> None:
        diagnostics.stage("session_save")
        self._seal(self.path, state.model_dump_json().encode())

    def partition(self, mid: int) -> str:
        """Under the session lock. Keep only a per-install random key across logout."""
        path = self.path.with_name("note-seed.dpapi")
        if path.exists():
            seed = self._unseal(path)
            if len(seed) != 32:
                raise SuiError("STORE_ERROR")
        else:
            seed = os.urandom(32)
            self._seal(path, seed)
        # Avoid enumerable UID-derived names and cross-installation correlation.
        tag = blake2b(str(mid).encode(), key=seed, digest_size=16).hexdigest()
        return f"account-{tag}"

    @staticmethod
    def _unseal(path: Path) -> bytes:
        try:
            return win32crypt.CryptUnprotectData(
                path.read_bytes(), None, None, None, _UI_FORBIDDEN
            )[1]
        except Exception:
            raise SuiError("STORE_ERROR") from None

    @staticmethod
    def _seal(path: Path, raw: bytes) -> None:
        pending = None
        try:
            sealed = win32crypt.CryptProtectData(raw, "SuiBili", None, None, None, _UI_FORBIDDEN)
            with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                pending = Path(tmp.name)
                tmp.write(sealed)
                tmp.flush()
                os.fsync(tmp.fileno())
            pending.replace(path)
        except Exception:
            raise SuiError("STORE_ERROR") from None
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    def clear(self) -> None:
        diagnostics.stage("session_clear")
        if not self.path.exists() and not self._lock_path.exists():
            return
        with self.locked():
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                raise SuiError("STORE_ERROR") from None
