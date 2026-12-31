"""Host binding and a frozen authorization snapshot for one MCP call."""

import argparse
import os
import re
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import blake2b
from pathlib import Path
from uuid import uuid4

from . import access_policy
from .access_policy import ALL, SCOPES, Policy, allowed, ordered
from .auth.storage import Store
from .contracts import SuiError

_override: ContextVar[frozenset[str] | None] = ContextVar("mcp_access", default=None)


def _split(value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in value.split(","))


class _Access(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("--access 只能指定一次")
        scopes = _split(values)
        if not scopes.issubset(SCOPES):
            parser.error("--access 需要非空、逗号分隔的授权项：" + ",".join(SCOPES))
        setattr(namespace, self.dest, scopes)


def add_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--access",
        action=_Access,
        metavar="SCOPES",
        help="以逗号分隔，覆盖 SUIBILI_MCP_ACCESS。可选：" + ",".join(SCOPES),
    )


@contextmanager
def override(scopes: frozenset[str] | None) -> Iterator[None]:
    token = _override.set(scopes)
    try:
        yield
    finally:
        _override.reset(token)


def _startup() -> frozenset[str]:
    scopes = _override.get()
    if scopes is None:
        # Legacy hosts may supply other names. Never grant or echo unknown values.
        scopes = _split(os.environ.get("SUIBILI_MCP_ACCESS", ""))
    return scopes & ALL


def _limit() -> frozenset[str]:
    raw = os.environ.get("SUIBILI_MCP_LIMIT")
    if raw is None:
        return ALL
    scopes = _split(raw)
    return allowed(scopes) if scopes <= ALL else frozenset()


def _digest(value: str) -> str:
    return blake2b(value.encode(), digest_size=32).hexdigest()


def _login(home: Path) -> tuple[str, str, str | None]:
    """Read only the local atomic snapshot. Never renew, verify online or take a write lease."""
    store = Store(home)
    if not store.path.exists():
        return "", "", "LOGIN_REQUIRED"
    try:
        state = store.load()
    except SuiError as exc:
        return "", "", exc.code
    if state.expired:
        return "", "", "SESSION_EXPIRED"
    # Old DPAPI sessions do not yet have an explicit epoch.
    epoch = getattr(state, "session_id", None) or _digest(state.ticket)
    return state.note_space or "", epoch, None if state.note_space else "LOGIN_REQUIRED"


def active_space(home: Path) -> str:
    space, _, error = _login(home)
    if error:
        raise SuiError(error)
    return space


@dataclass(frozen=True)
class View:
    connection: "Connection"
    actor: str
    source: str
    grants: frozenset[str]
    limit: frozenset[str]
    revision: str
    space: str = ""
    epoch: str = ""
    error: str | None = None
    blocked: frozenset[str] = frozenset()

    @property
    def generation(self) -> str:
        return _digest(
            f"{self.actor}:{self.space}:{self.epoch}:{self.revision}:{self.error}:"
            f"{ordered(self.grants)}:{ordered(self.limit)}"
        )

    def describe(self) -> dict:
        result = {"source": self.source, "restricted": ordered(ALL - self.limit)}
        if self.source in ("startup", "management"):
            result["client_marker"] = access_policy.client_marker(self.connection.client_id)
        if self.error:
            result["inactive"] = self.error
        return result


_view: ContextVar[View | None] = ContextVar("mcp_view", default=None)


class Connection:
    """One instance per stdio connection. No binding value reaches a tool or response."""

    def __init__(self, home: Path):
        self.home = home
        self.transient = "connection-" + uuid4().hex
        self.startup = _startup()
        self.limit = _limit()
        self._legacy_grants = None
        self.client_id = None
        self.failure = None
        raw = os.environ.get("SUIBILI_MCP_CLIENT")
        name = os.environ.get("SUIBILI_MCP_NAME")
        self.legacy = raw is None and name is None
        if self.legacy:
            return
        if not re.fullmatch("[a-f0-9]{64}", raw or ""):
            self.failure = "ACCESS_DENIED"
            return
        name = (name or "").strip()
        if not name or not name.isprintable() or len(name) > 64 or raw in name.lower():
            name = "MCP 客户端"
        self._binding = _digest(raw)
        try:
            with access_policy.edit(self.home) as policy:
                key = policy.introduce(
                    self._binding, name, ordered(self.startup & self.limit), ordered(self.limit)
                )
            self.client_id = key
        except SuiError as exc:
            # Do not turn a failed binding into a legacy host with startup permissions.
            self.failure = exc.code

    def permits_tool(self, *scopes: str) -> bool:
        ceiling = self.limit if self.client_id else self._legacy_access()
        return not self.failure and ceiling.issuperset(scopes)

    def _legacy_access(self) -> frozenset[str]:
        scopes = _override.get()
        return allowed((self.startup if scopes is None else scopes) & self.limit)

    def snapshot(self, policy: Policy | None = None) -> View:
        if self.legacy:
            grants = self._legacy_access()
            if grants != self._legacy_grants:
                self._legacy_grants = grants
                self._legacy_revision = uuid4().hex
            # Even unregistered calls cannot return a previous reader's in-flight results.
            # Do not require opening the account store just to start an anonymous host.
            try:
                info = Store(self.home).path.stat()
                epoch = f"{info.st_ino}:{info.st_mtime_ns}"
            except OSError:
                epoch = ""
            return View(
                self,
                self.transient,
                "legacy",
                grants,
                self.limit,
                self._legacy_revision,
                epoch=epoch,
            )
        try:
            if self.failure:
                raise SuiError(self.failure)
            if policy is None:
                policy = access_policy.read(self.home)
            client = policy.clients.get(self.client_id)
            if not client or client.binding != self._binding:
                raise SuiError("ACCESS_DENIED")
        except SuiError as exc:
            return View(
                self, self.transient, "unavailable", frozenset(), frozenset(), "", error=exc.code
            )
        ceiling = self.limit.intersection(client.limit)
        if not client.registered:
            return View(self, self.transient, "startup", frozenset(), ceiling, client.revision)
        space, epoch, error = _login(self.home)
        blocked = frozenset(
            r.scope
            for r in policy.requests.values()
            if r.client_id == self.client_id
            and r.space == space
            and r.status in ("pending", "rejected")
        )
        return View(
            self,
            "client-" + self.client_id,
            "management",
            client.effective(space) & ceiling if not error else frozenset(),
            ceiling,
            client.version(space),
            space,
            epoch,
            error,
            blocked,
        )

    @contextmanager
    def call(self) -> Iterator[View]:
        view = self.snapshot()
        token = _view.set(view)
        try:
            yield view
        finally:
            _view.reset(token)


def actor() -> str | None:
    view = _view.get()
    return view.actor if view else None


def generation() -> str:
    view = _view.get()
    return view.generation if view else "local"


def effective() -> list[str]:
    view = _view.get()
    if view:
        return ordered(view.grants)
    if "SUIBILI_MCP_CLIENT" in os.environ or "SUIBILI_MCP_NAME" in os.environ:
        # A caller without an authenticated connection has no way to validate a binding.
        return []
    return ordered(allowed(_startup() & _limit()))


def denial_code(scopes: Collection[str]) -> str:
    """A host ban comes first. Otherwise a missing login is not a missing grant."""
    view = _view.get()
    if view and view.error and (view.source == "unavailable" or view.limit.intersection(scopes)):
        return view.error
    return "ACCESS_DENIED"


def recheck() -> View | None:
    """For enqueue, opening a review window, each poll and the delivery boundary."""
    view = _view.get()
    if view:
        fresh = view.connection.snapshot()
        if fresh.generation != view.generation:
            if view.source == "legacy" and view.epoch and fresh.epoch != view.epoch:
                _, _, error = _login(view.connection.home)
                if error:
                    raise SuiError(error)
            raise SuiError(fresh.error or "ACCESS_DENIED")
        return fresh


def _managed() -> View:
    view = _view.get()
    if not view or view.source != "management":
        raise SuiError("ACCESS_DENIED")
    if view.error:
        raise SuiError(view.error)
    return view


def _receipt(policy: Policy, view: View, rid: str) -> dict:
    row = policy.requests.get(rid)
    if not row or row.space != view.space or row.client_id != view.connection.client_id:
        raise SuiError("INVALID_REQUEST")
    return {
        "id": rid,
        "scope": row.scope,
        "status": row.status,
        "effective": row.scope in view.grants,
    }


def request(scope: str, reason: str, consent: bool) -> dict:
    view = _managed()
    reason = reason.strip()
    if scope not in ALL or not reason or not reason.isprintable() or len(reason) > 240:
        raise SuiError("INVALID_REQUEST")
    if consent is not True or scope not in view.limit:
        raise SuiError("ACCESS_DENIED")
    conn = view.connection
    with Store(conn.home).locked(), access_policy.edit(conn.home) as policy:
        if conn.snapshot(policy).generation != view.generation:
            raise SuiError("ACCESS_DENIED")
        rid = policy.submit(view.space, conn.client_id, scope, reason)
        return _receipt(policy, view, rid)


def request_status(rid: str) -> dict:
    view = _managed()
    policy = access_policy.read(view.connection.home)
    fresh = view.connection.snapshot(policy)
    # Approval can itself change the permission epoch while a wait is in progress.
    # Only the original actor on the same login can adopt that change for this receipt.
    if (fresh.actor, fresh.space, fresh.epoch) != (view.actor, view.space, view.epoch):
        raise SuiError("INVALID_REQUEST")
    _view.set(fresh)
    return _receipt(policy, fresh, rid)


def clear_account(home: Path, space: str) -> None:
    if (home / "access" / "policy.dpapi").exists():
        with access_policy.edit(home) as policy:
            policy.clear(space)
