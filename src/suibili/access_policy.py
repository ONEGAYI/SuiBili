"""Account-scoped grants and requests. Only the trusted console can decide."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import time
from typing import Literal, get_args
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from .auth.storage import Store
from .contracts import SuiError

Scope = Literal[
    "history",
    "toview",
    "favorites",
    "favorites_private",
    "content",
    "media",
    "notes",
    "asr",
    "favorite_proposals",
]
SCOPES = get_args(Scope)
ALL = frozenset(SCOPES)
DEPENDENTS = {"favorites_private", "favorite_proposals"}


def ordered(scopes) -> list[str]:
    return [s for s in SCOPES if s in scopes]


def allowed(scopes) -> frozenset[str]:
    scopes = ALL.intersection(scopes)
    return scopes if "favorites" in scopes else scopes - DEPENDENTS


def _id() -> str:
    return uuid4().hex


def client_marker(key: str) -> str:
    """Public cross-check shown in the console, unrelated to the host's private binding."""
    return key[:10]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Grant(_Record):
    scopes: list[Scope]
    revision: str = Field(default_factory=_id)


class Client(_Record):
    binding: str = Field(repr=False)
    name: str
    initial: list[Scope]
    limit: list[Scope]
    registered: bool = False
    grants: dict[str, Grant] = Field(default_factory=dict)
    revision: str = Field(default_factory=_id)

    def version(self, space: str) -> str:
        grant = self.grants.get(space)
        return self.revision + (grant.revision if grant else "")

    def saved(self, space: str) -> list[str]:
        grant = self.grants.get(space)
        return grant.scopes if grant and self.registered else []

    def effective(self, space: str) -> frozenset[str]:
        return allowed(set(self.limit).intersection(self.saved(space)))

    def describe(self, space: str) -> dict:
        return {
            "name": self.name,
            "registered": self.registered,
            "source": "management" if self.registered else "startup",
            "grants": self.saved(space) if self.registered else self.initial,
            "effective": ordered(self.effective(space)),
            "restricted": ordered(ALL.difference(self.limit)),
            "revision": self.version(space),
        }


class Request(_Record):
    client_id: str
    space: str
    scope: Scope
    reason: str
    status: Literal["pending", "approved", "rejected", "expired"] = "pending"
    created_at: int = Field(default_factory=lambda: int(time()))


class Policy(_Record):
    clients: dict[str, Client] = Field(default_factory=dict)
    requests: dict[str, Request] = Field(default_factory=dict)

    def introduce(self, binding: str, name: str, initial: list, limit: list) -> str:
        """A new host is only a candidate. Never replay startup grants on a registered host."""
        for key, client in self.clients.items():
            if client.binding != binding:
                continue
            if not client.registered and (client.initial != initial or client.name != name):
                client.initial, client.name = initial, name
                client.revision = _id()
            if client.limit != limit:
                client.limit = limit
                client.revision = _id()
                for req in self.requests.values():
                    if req.client_id == key and req.status == "pending" and req.scope not in limit:
                        req.status = "expired"
            return key
        markers = {client_marker(k) for k in self.clients}
        key = _id()
        while client_marker(key) in markers:
            key = _id()
        self.clients[key] = Client(binding=binding, name=name, initial=initial, limit=limit)
        return key

    def describe(self, space: str) -> dict:
        return {
            "scopes": list(SCOPES),
            "clients": [dict(id=k, **c.describe(space)) for k, c in self.clients.items()],
            "requests": [
                dict(id=k, **r.model_dump(exclude={"space"}))
                for k, r in reversed(self.requests.items())
                if r.space == space
            ],
        }

    def update(self, space: str, key: str, grants: list, revision: str | None = None) -> None:
        client = self.clients.get(key)
        if not client or not isinstance(grants, list) or any(s not in SCOPES for s in grants):
            raise SuiError("INVALID_REQUEST")
        if revision is not None and client.version(space) != revision:
            raise SuiError("SESSION_BUSY")
        if set(grants).difference(client.limit, client.saved(space)):
            raise SuiError("ACCESS_DENIED")
        # Revoking the base permission also revokes its children. A later approval
        # for public folders alone must not silently restore private access.
        grants = ordered(allowed(grants))
        if not client.registered:
            client.registered = True
            client.initial = []
            client.revision = _id()
        if space not in client.grants or grants != client.saved(space):
            client.grants[space] = Grant(scopes=grants)
        active = client.effective(space)
        for req in self.requests.values():
            if req.space != space or req.client_id != key or req.status != "pending":
                continue
            if req.scope in active:
                req.status = "approved"
            elif req.scope in DEPENDENTS and "favorites" not in active:
                req.status = "expired"

    def decide(self, space: str, key: str, approve: bool) -> None:
        req = self.requests.get(key)
        if not req or req.space != space or req.status != "pending" or type(approve) is not bool:
            raise SuiError("INVALID_REQUEST")
        if not approve:
            req.status = "rejected"
            return
        client = self.clients[req.client_id]
        if (
            not client.registered
            or req.scope not in client.limit
            or (req.scope in DEPENDENTS and "favorites" not in client.effective(space))
        ):
            raise SuiError("ACCESS_DENIED")
        self.update(space, req.client_id, [*client.saved(space), req.scope])

    def submit(self, space: str, key: str, scope: str, reason: str) -> str:
        client = self.clients[key]
        active = client.effective(space)
        if (
            scope not in client.limit
            or not client.registered
            or (scope in DEPENDENTS and "favorites" not in active)
        ):
            raise SuiError("ACCESS_DENIED")
        if scope in active:
            raise SuiError("INVALID_REQUEST")
        for rid, req in reversed(self.requests.items()):
            if req.client_id == key and req.space == space and req.scope == scope:
                if req.status in ("pending", "rejected"):
                    return rid
                break
        rid = _id()
        self.requests[rid] = Request(space=space, client_id=key, scope=scope, reason=reason)
        return rid

    def clear(self, space: str) -> None:
        for client in self.clients.values():
            if space in client.grants:
                # Keep the registration, with a fresh epoch even if the grant was already empty.
                client.grants[space] = Grant(scopes=[])
        self.requests = {key: row for key, row in self.requests.items() if row.space != space}


def read(home: Path) -> Policy:
    """Atomic storage replacement allows readers to proceed during a short update."""
    path = home / "access" / "policy.dpapi"
    try:
        return Policy.model_validate_json(Store._unseal(path)) if path.exists() else Policy()
    except (OSError, ValueError):
        raise SuiError("STORE_ERROR") from None


@contextmanager
def edit(home: Path) -> Iterator[Policy]:
    path = home / "access" / "policy.dpapi"
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with FileLock(path.with_suffix(".lock"), mode=0o600, timeout=2):
            state = read(home)
            before = state.model_dump_json()
            yield state
            after = state.model_dump_json()
            if after != before:
                Store._seal(path, after.encode())
    except Timeout:
        raise SuiError("SESSION_BUSY") from None
    except (OSError, ValueError):
        raise SuiError("STORE_ERROR") from None
