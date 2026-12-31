"""Account-scoped browser trust. The browser's proof is never an on-disk identifier."""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import blake2b
from pathlib import Path
from time import time
from typing import Annotated
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from suibili.contracts import SuiError

from . import vault
from .storage import Credentials, SignedOut, Store

_DeviceKey = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Id = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
_Space = Annotated[str, Field(pattern=r"^account-[a-f0-9]{32}$")]


def device_key(device: str) -> str:
    if not isinstance(device, str) or not re.fullmatch("[a-f0-9]{64}", device):
        raise SuiError("INVALID_REQUEST")
    return blake2b(device.encode(), person=b"SuiBili browser", digest_size=32).hexdigest()


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _Binding(_Record):
    id: _Id = Field(default_factory=lambda: uuid4().hex)
    created_at: int = Field(default_factory=lambda: int(time()))


class _Account(_Record):
    mid: int = Field(gt=0)
    devices: dict[_DeviceKey, _Binding] = Field(default_factory=dict)


class Trust(_Record):
    revision: _Id | None = None
    accounts: dict[_Space, _Account] = Field(default_factory=dict)

    @staticmethod
    @contextmanager
    def locked(home: Path):
        """When both are needed take the session lock first. Revocation only needs this one."""
        folder = home / "web"
        try:
            vault.prepare(folder)
            with FileLock(folder / "trust.lock", mode=0o600, timeout=0):
                yield
        except Timeout:
            raise SuiError("SESSION_BUSY") from None
        except OSError:
            raise SuiError("STORE_ERROR") from None

    @classmethod
    def load(cls, home: Path) -> "Trust":
        path = home / "web" / "trust.dpapi"
        if not path.exists():
            return cls()
        try:
            return cls.model_validate_json(Store._unseal(path))
        except ValidationError:
            raise SuiError("STORE_ERROR") from None

    def save(self, home: Path) -> None:
        self.revision = uuid4().hex
        Store._seal(home / "web" / "trust.dpapi", self.model_dump_json().encode())

    def bind(self, space: str, mid: int, device: str) -> None:
        account = self.accounts.setdefault(space, _Account(mid=mid))
        if account.mid != mid:
            raise SuiError("STORE_ERROR")
        account.devices[device] = _Binding()

    def revoke(self, space: str, binding_id: str) -> None:
        devices = self.accounts[space].devices
        for device, binding in devices.items():
            if binding.id == binding_id:
                del devices[device]
                return
        raise SuiError("INVALID_REQUEST")


@dataclass(repr=False)
class Browser:
    """A short-lived snapshot, re-read at each privileged operation."""

    device: str
    state: Credentials | SignedOut
    trust: Trust

    @property
    def account(self) -> _Account | None:
        return self.trust.accounts.get(self.state.note_space)

    def generation(self, expected: str | None = None) -> str:
        account = self.account
        if not account or self.device not in account.devices or not self.state.session_id:
            raise SuiError("ACCESS_DENIED")
        binding = account.devices[self.device]
        tag = self.state.session_id + binding.id
        current = blake2b(tag.encode(), digest_size=16).hexdigest()
        if expected is not None and expected != current:
            raise SuiError("SESSION_BUSY")
        return current

    def authorize(self, expected: str | None = None) -> str:
        self.generation(expected)
        if not isinstance(self.state, Credentials):
            raise SuiError("LOGIN_REQUIRED")
        if self.state.expired:
            raise SuiError("SESSION_EXPIRED")
        return self.state.note_space

    def status(self) -> dict:
        account = self.account
        if not account or self.device not in account.devices:
            return {"trusted": False, "logged_in": False}
        result = {"trusted": True, "logged_in": False, "session_id": self.generation()}
        if isinstance(self.state, Credentials) and not self.state.expired:
            result.update(
                logged_in=True,
                account_id=str(account.mid),
                devices=[
                    {**binding.model_dump(), "current": digest == self.device}
                    for digest, binding in account.devices.items()
                ],
            )
        return result

    def stamp(self) -> tuple:
        """CLI changes, revocations and concurrent attempts invalidate pending scans."""
        state = self.state
        legacy = None
        if isinstance(state, Credentials) and not state.session_id:
            legacy = blake2b(state.ticket.encode(), digest_size=16).digest()
        return (
            type(state),
            state.session_id,
            state.note_space,
            self.trust.revision,
            legacy,
            state.expired if isinstance(state, Credentials) else False,
        )
