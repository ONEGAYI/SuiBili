"""Encrypted, account-scoped favorite drafts and one-shot execution journal."""

import json
import re
from contextlib import contextmanager
from time import time
from typing import Literal, Self
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from . import access_policy, diagnostics, mcp_access
from .auth.storage import Store
from .contracts import SuiError
from .favorite_folders import FolderChange, FolderId, Reason, require
from .library import folder_visibility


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


_RETENTION = 30 * 86400
_ACTIVE = {"pending", "running"}
PREFLIGHT_RETRY = frozenset(
    {
        "RATE_LIMITED",
        "BAD_RESPONSE",
        "NETWORK_TIMEOUT",
        "NETWORK_ERROR",
        "HTTP_ERROR",
        "SESSION_EXPIRED",
    }
)


def _local():
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")


def _actor():
    if diagnostics.is_mcp():
        mcp_access.recheck()
        actor = mcp_access.actor()
        if not actor or not {"favorites", "favorite_proposals"}.issubset(mcp_access.effective()):
            raise SuiError("ACCESS_DENIED")
        return actor


def _reconciliation(p) -> Literal["available", "unavailable"] | None:
    """Legacy receipts can say 'uncertain' without a confirmed execution to read back."""
    if p["status"] in _ACTIVE or p["status"] == "cleared":
        return None
    if p["status"] == "uncertain" or "uncertain" in p["results"]:
        # An interrupted legacy writer may still have display rows. Only the
        # durable acceptance binds the selection and account for recovery.
        return "available" if "accepted_at" in p else "unavailable"
    return None


def _details(p):
    """Owner-only projection. Never archive hints, credentials, cover URLs or edit forms."""
    changes = p.get("changes", [])
    original = p.get("original", changes)
    items = []
    for i, change in enumerate(changes):
        result = p["results"][i]
        row = dict(change, original=original[i], result=result)
        if result == "copied":
            row["action"] = "copy"
        snapshot = p.get("selection", {}).get(str(i))
        if snapshot:
            if "bvid" in change:
                row["title"] = snapshot[1]
                for fid, name, *_ in snapshot[4]:
                    field = "source_name" if fid == change.get("source") else "target_name"
                    row[field] = name
            else:
                row["title"] = row["source_name"] = snapshot[0]
        items.append(row)
    return items


def _facts(p):
    """Compact per-row evidence, never returned directly to an MCP caller."""
    facts = []
    for i, change in enumerate(p.get("changes", [])):
        fact = {"action": change["action"]}
        snapshot = p.get("selection", {}).get(str(i))
        if snapshot and change.get("target") is not None:
            for fid, _, attr, _ in snapshot[4]:
                if fid == change["target"]:
                    fact.update(target=fid, visibility=folder_visibility(attr))
        facts.append(fact)
    return facts


def summary(p, *, visible=()):
    response = {k: p[k] for k in ("id", "status", "deadline", "results", "error") if k in p}
    local = not diagnostics.is_mcp()
    if local and (mode := _reconciliation(p)):
        response["reconciliation"] = mode
    if p["status"] == "pending" or "accepted_at" not in p:
        return response
    private = local or "favorites_private" in mcp_access.effective()
    items = []
    for fact, result in zip(p.get("facts") or _facts(p), p["results"], strict=True):
        action = "copy" if result == "copied" else fact["action"]
        verified = result in {"applied", "copied"}
        row = dict(action=action, result=result, verified=verified)
        visibility = fact.get("visibility")
        # A snapshot establishes what happened, not who may see the target
        # today. Local polling omits it until delivery has a fresh directory.
        if (
            verified
            and (local or fact.get("target") in visible)
            and (visibility == "public" or (private and visibility == "private"))
        ):
            row["target"] = fact["target"]
        items.append(row)
    response["items"] = items
    return response


def _current(rows, expected, status):
    _local()
    for p in rows:
        if p["id"] == expected["id"]:
            if (
                p["status"] != status
                or p.get("revision") != expected.get("revision")
                or p.get("changes") != expected.get("changes")
                or p.get("selection") != expected.get("selection")
                or not p.get("changes")
            ):
                raise SuiError("SESSION_BUSY")
            return p
    raise SuiError("INVALID_REQUEST")


def _validate_routing(original, edits):
    require(len(original) == len(edits))
    for old, new in zip(original, edits, strict=True):
        if old == new:
            continue
        if old["action"] == "add":
            require(new.get("action") == "add")
        else:
            require(old["action"] in ("move", "copy") and new.get("action") in ("move", "copy"))
        require(new == dict(old, action=new["action"], target=new.get("target")))
    try:
        validate_plan(_CHANGES.validate_python(edits))
    except ValueError as exc:
        raise SuiError("INVALID_REQUEST") from exc


def _recovered_status(p):
    # A row already stale in the preview was never part of the confirmation.
    results = [p["results"][int(i)] for i in p["selection"]]
    if "uncertain" in results:
        return "uncertain"
    if "copied" in results or ("applied" in results and {"not_sent", "stale"} & set(results)):
        return "partial"
    if "applied" in results:
        return "applied"
    return "failed" if "not_sent" in results else "stale"


def _encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


class Inbox:
    """One encrypted queue/journal, plus owner-only history under the same short lock."""

    def __init__(self, home, space):
        if not isinstance(space, str) or not re.fullmatch(r"account-[0-9a-f]{32}", space):
            raise SuiError("LOGIN_REQUIRED")
        self.space = space
        self.home = home
        self.path = home / "favorite-proposals" / (space + ".dpapi")
        self.history_path = self.path.with_suffix(".history.dpapi")
        self.lock = FileLock(str(self.path.with_suffix(".lock")), timeout=2, mode=0o600)
        self.write_lock = self.path.with_suffix(".execute.lock")

    def _recover(self, p):
        if p["status"] == "pending":
            p.pop("deadline", None)
        elif p["status"] == "running":
            if "deadline" in p:
                if time() < p["deadline"]:
                    return
                p["error"] = "EXPIRED"
            else:
                try:
                    # A separate handle also detects a sibling on this thread.
                    with FileLock(str(self.write_lock), timeout=0, mode=0o600):
                        pass
                except Timeout:
                    return
            # Legacy writers did not record an acceptance or a reliable zero-send state.
            p["status"] = _recovered_status(p) if "accepted_at" in p else "uncertain"
            p["completed_at"] = time()

    def _history(self):
        if not self.history_path.exists():
            return {}
        details = json.loads(Store._unseal(self.history_path))
        if not isinstance(details, dict):
            raise SuiError("STORE_ERROR")
        return details

    @staticmethod
    def _expire(p, *, clear=False):
        if p["status"] in _ACTIVE or p["status"] == "cleared" or _reconciliation(p) == "available":
            return
        # Older receipts have no date. Start a retention clock without inventing
        # a creation or completion time for the history view.
        expires = p.setdefault("expires_at", p.get("completed_at", time()) + _RETENTION)
        if clear or time() >= expires:
            marker = dict(id=p["id"], status="cleared", archived=p.get("archived", False))
            p.clear()
            p.update(marker)

    def _commit(self, rows, before):
        added = {}
        removed = []
        for p in rows:
            if p["status"] == "cleared":
                if p.get("archived"):
                    removed.append(p)
                continue
            if p["status"] in _ACTIVE or "changes" not in p:
                continue
            # Retain the exact selection for GET-only recovery until the last
            # ambiguous route has been resolved. Do not fabricate old evidence.
            if _reconciliation(p) == "available":
                continue
            added[p["id"]] = _details(p)
            p["archived"] = True
            if "accepted_at" in p:
                p["facts"] = _facts(p)
            for key in ("changes", "original", "selection", "hints", "rename_form", "mid"):
                p.pop(key, None)

        # The queue is authoritative: publish history before pointing at it.
        # A failed queue save never exposes a newer receipt or loses its draft.
        # An unreadable archive must fail before clearing any queue references.
        history = self._history() if added or removed else {}
        if added:
            history.update(added)
            Store._seal(self.history_path, _encode(history))
        after = _encode(rows)
        if before != after:
            Store._seal(self.path, after)
        if removed:
            # Hide the receipt first. If interrupted, the marker makes physical
            # erasure retryable, and the stale window still cannot execute again.
            for p in removed:
                history.pop(p["id"], None)
                p.pop("archived")
            Store._seal(self.history_path, _encode(history))
            Store._seal(self.path, _encode(rows))

    @contextmanager
    def _edit(self):
        try:
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            with self.lock:
                before = Store._unseal(self.path) if self.path.exists() else b"[]"
                rows = json.loads(before)
                if not isinstance(rows, list):
                    raise SuiError("STORE_ERROR")
                for p in rows:
                    self._recover(p)
                    self._expire(p)
                yield rows
                self._commit(rows, before)
        except (OSError, ValueError, TypeError, IndexError, KeyError, Timeout) as exc:
            raise SuiError("STORE_ERROR") from exc

    @contextmanager
    def execution(self):
        """Serialize windows before prompting. No queue lock during user or network waits."""
        _local()
        with self._edit() as rows:
            if any(p["status"] == "running" for p in rows):
                raise SuiError("SESSION_BUSY")
        try:
            with FileLock(str(self.write_lock), timeout=0, mode=0o600):
                yield
        except Timeout as exc:
            raise SuiError("SESSION_BUSY") from exc

    def submit(self, items, *, recent=None):
        validate_plan(items)
        p = dict(
            id=uuid4().hex,
            status="pending",
            created_at=time(),
            changes=[c.model_dump() for c in items],
            results=["not_sent"] * len(items),
        )
        hints = recent.select(self.space, items) if recent else None
        if hints:
            p["hints"] = hints
        with self._edit() as rows:
            if actor := _actor():
                p["actor"] = actor
            require(not any(other["id"] == p["id"] for other in rows))
            rows.append(p)
        return summary(p)

    def pending(self, key=None):
        _local()
        with self._edit() as rows:
            for p in reversed(rows):
                if p["status"] == "pending" and (key is None or p["id"] == key):
                    return p

    def assert_current(self, expected):
        """Fail a stale editor before requesting a new platform preview."""
        with self._edit() as rows:
            _current(rows, expected, "pending")

    def status(self, key, *, visible=()):
        with self._edit() as rows:
            actor = _actor()
            for p in rows:
                if p["id"] == key and p["status"] != "cleared":
                    if actor is None or actor == p.get("actor"):
                        return summary(p, visible=visible)
        raise SuiError("INVALID_REQUEST")

    def list_records(self) -> list[dict]:
        _local()
        with self._edit() as rows:
            history = self._history()
            records = []
            for p in reversed(rows):
                if p["status"] == "cleared":
                    continue
                items = history[p["id"]] if p.get("archived") else _details(p)
                record = dict(
                    id=p["id"],
                    status=p["status"],
                    created_at=p.get("created_at", 0),
                    results=p["results"],
                    items=items,
                )
                if mode := _reconciliation(p):
                    record["reconciliation"] = mode
                if "completed_at" in p:
                    record["completed_at"] = p["completed_at"]
                if actor := p.get("actor"):
                    if actor.startswith("client-"):
                        marker = access_policy.client_marker(actor.removeprefix("client-"))
                        record["client"] = f"客户端 · {marker}"
                    else:
                        record["client"] = f"未登记连接 · {actor[-8:].upper()}"
                records.append(record)
            return records

    def clear_history(self) -> None:
        _local()
        with self._edit() as rows:
            for p in rows:
                self._expire(p, clear=True)

    def save(self, expected, selection, *, reviewed=False, changes=None):
        """Compare-and-swap the full revision after the owner's fresh preview."""
        with self._edit() as rows:
            p = _current(rows, expected, "pending")
            if reviewed:
                p.pop("error", None)
            edited = changes is not None and changes != p["changes"]
            if edited:
                _validate_routing(p["changes"], changes)
                p.setdefault("original", p["changes"])
                p["changes"] = changes
            if edited or selection != p.get("selection", {}):
                p["selection"] = selection
                p["revision"] = p.get("revision", 0) + 1
        expected.update(p)
        if reviewed:
            expected.pop("error", None)

    def advance(self, expected, previous, status, results=None, error=None, *, mid=None, form=None):
        """Compare identity, revision, choices and ordered changes under the account lock."""
        with self._edit() as rows:
            p = _current(rows, expected, previous)
            require(previous in _ACTIVE)
            if previous == "pending":
                require(status in {"running", "rejected"})
                if status == "running":
                    require(bool(p.get("selection")) and type(mid) is int and mid > 0)
                    p.update(accepted_at=time(), mid=mid)
                    p.pop("hints", None)
            elif status == "pending":
                require(error in PREFLIGHT_RETRY)
                require(all(r in {"not_sent", "skipped", "stale"} for r in p["results"]))
                p["revision"] = p.get("revision", 0) + 1
                p.pop("accepted_at", None)
                p.pop("mid", None)
            if form:
                p.setdefault("rename_form", {}).update(form)
            p["status"] = status
            if error:
                p["error"] = error
            else:
                p.pop("error", None)
            if results is not None:
                require(len(results) == len(p["changes"]))
                p["results"] = list(results)
            if status not in _ACTIVE:
                p["completed_at"] = time()
        if status == "pending":
            # Only this window can decline after a zero-send preflight failure.
            expected.update(p)
        return summary(p)

    def unresolved(self, key):
        _local()
        with self._edit() as rows:
            for p in rows:
                if p["id"] == key and _reconciliation(p) == "available":
                    return p

    def record_readback(self, expected, results):
        with self._edit() as rows:
            p = _current(rows, expected, expected["status"])
            require(_reconciliation(p) == "available")
            require(p["results"] == expected["results"] and len(results) == len(p["results"]))
            for old, new in zip(p["results"], results, strict=True):
                require(old == new or (old == "uncertain" and new in {"copied", "applied"}))
            p["results"] = results
            if "uncertain" not in results:
                p["status"] = _recovered_status(p)
                p["completed_at"] = time()
                p.pop("error", None)
        return summary(p)
