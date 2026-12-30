"""Encrypted, account-scoped favorite drafts and one-shot execution journal."""

import json
import re
from contextlib import contextmanager
from time import time
from typing import Literal, Self
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from . import diagnostics
from .auth.storage import Store
from .contracts import SuiError
from .favorite_folders import FolderChange, FolderId, Reason, require


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    bvid: str = Field(pattern=r"^BV[A-Za-z0-9]{10}$")
    source: FolderId | None = None
    target: FolderId | None = None
    action: Literal["move", "copy", "add", "remove", "cleanup"]
    reason: Reason

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.source is None) != (self.action == "add") or self.source == self.target:
            raise ValueError("来源与操作不符")
        if (self.target is None) != (self.action in {"remove", "cleanup"}):
            raise ValueError("目标与操作不符")
        return self


_CHANGES = TypeAdapter(list[Change | FolderChange])


def validate_plan(items):
    require(bool(items))
    folders = [c for c in items if isinstance(c, FolderChange)]
    require(len({c.source for c in folders}) == len(folders))
    names = [c.new_title.casefold() for c in folders if c.new_title]
    require(len(set(names)) == len(names))
    deleted = {c.source for c in folders if c.action == "delete_folder"}
    # A row identifies a membership, not just a BV. The same video may be
    # removed from two different folders or copied to multiple destinations.
    incoming, outgoing = set(), set()
    for c in items:
        if isinstance(c, FolderChange):
            continue
        require(isinstance(c, Change))
        if c.target is not None:
            key = (c.target, c.bvid)
            require(key not in incoming and c.target not in deleted)
            incoming.add(key)
        if c.action in {"move", "remove", "cleanup"}:
            key = (c.source, c.bvid)
            require(key not in outgoing)
            outgoing.add(key)
    require(not (incoming & outgoing))


def summary(p):
    return {k: p[k] for k in ("id", "status", "deadline", "results", "error") if k in p}


def _clear(p):
    for key in ("changes", "hints", "selection", "revision"):
        p.pop(key, None)


def _current(rows, expected, status):
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    for p in rows:
        if p["id"] == expected["id"]:
            if (
                p["status"] != status
                or p.get("revision") != expected.get("revision")
                or p.get("changes") != expected.get("changes")
                or not p.get("changes")
            ):
                raise SuiError("SESSION_BUSY")
            return p
    raise SuiError("INVALID_REQUEST")


class Inbox:
    """Short queue edits stay independent of the account's native confirmation/write lock."""

    def __init__(self, home, space):
        if not re.fullmatch(r"account-[0-9a-f]{32}", space):
            raise SuiError("LOGIN_REQUIRED")
        self.space = space
        self.home = home
        self.path = home / "favorite-proposals" / (space + ".dpapi")
        self.lock = FileLock(str(self.path.with_suffix(".lock")), timeout=2)
        self.write_lock = self.path.with_suffix(".execute.lock")

    def _recover(self, p):
        if p["status"] == "pending":
            # A legacy pending proposal has not sent a write, even if its old
            # timer has elapsed. Never resurrect a terminal receipt.
            p.pop("deadline", None)
        elif p["status"] == "running":
            if "deadline" in p:
                # Older executors used no write lock. They stop at this deadline.
                if time() < p["deadline"]:
                    return
                p["error"] = "EXPIRED"
            else:
                try:
                    # A separate handle also detects a sibling on this thread.
                    with FileLock(str(self.write_lock), timeout=0):
                        pass
                except Timeout:
                    return
            # A process may have died between sending a POST and recording its
            # reply. Keep the journal, never replay any part of this proposal.
            p["status"] = "uncertain"
            _clear(p)

    @contextmanager
    def _edit(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.lock:
                before = Store._unseal(self.path) if self.path.exists() else b"[]"
                rows = json.loads(before)
                for p in rows:
                    self._recover(p)
                yield rows
                active, completed = [], []
                for p in rows:
                    (active if p["status"] in {"pending", "running"} else completed).append(p)
                # The history limit must never evict a draft or a live journal.
                after = json.dumps(completed[-24:] + active, ensure_ascii=False).encode()
                if before != after:
                    Store._seal(self.path, after)
        except (OSError, ValueError, KeyError, Timeout) as exc:
            raise SuiError("STORE_ERROR") from exc

    @contextmanager
    def execution(self):
        """Serialize windows before prompting. No queue lock during user or network waits."""
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        with self._edit() as rows:
            if any(p["status"] == "running" for p in rows):
                raise SuiError("SESSION_BUSY")
        try:
            with FileLock(str(self.write_lock), timeout=0):
                yield
        except Timeout as exc:
            raise SuiError("SESSION_BUSY") from exc

    def submit(self, items, *, recent=None):
        validate_plan(items)
        p = dict(
            id=uuid4().hex,
            status="pending",
            changes=[c.model_dump() for c in items],
            results=["not_sent"] * len(items),
        )
        hints = recent.select(self.space, items) if recent else None
        if hints:
            p["hints"] = hints
        with self._edit() as rows:
            rows.append(p)
        return summary(p)

    def pending(self, key=None):
        with self._edit() as rows:
            for p in reversed(rows):
                if p["status"] == "pending" and (key is None or p["id"] == key):
                    return p

    def status(self, key):
        with self._edit() as rows:
            for p in rows:
                if p["id"] == key:
                    return summary(p)
        raise SuiError("INVALID_REQUEST")

    def save(self, expected, selection, *, reviewed=False):
        """Only the desk can save choices. An older window cannot revert newer edits."""
        with self._edit() as rows:
            p = _current(rows, expected, "pending")
            if reviewed:
                p.pop("error", None)
            if selection != p.get("selection", {}):
                p["selection"] = selection
                p["revision"] = p.get("revision", 0) + 1
        expected.update(p)
        if reviewed:
            expected.pop("error", None)

    def advance(self, expected, previous, status, results=None, error=None):
        """Compare identity, revision and ordered changes under the account lock."""
        with self._edit() as rows:
            p = _current(rows, expected, previous)
            if status == "pending":
                require(previous == "running" and error in {"RATE_LIMITED", "BAD_RESPONSE"})
                require(all(r in {"not_sent", "skipped", "stale"} for r in p["results"]))
                p["revision"] = p.get("revision", 0) + 1
            p["status"] = status
            if error:
                p["error"] = error
            else:
                p.pop("error", None)
            if results is not None:
                p["results"] = list(results)
            if status not in {"pending", "running"}:
                _clear(p)
        if status == "pending":
            # The window that hit a preflight error can still decline this draft.
            # Other open windows must reload before they can act.
            expected.update(p)
        return summary(p)
