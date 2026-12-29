"""Account-bound favorite proposals. MCP can enqueue and inspect, never execute."""

import json
import re
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from threading import Event
from time import time
from typing import Annotated, Literal, Self
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import app, diagnostics
from .auth.storage import Store
from .contracts import SuiError
from .library import invalid_candidate
from .network import Api, Network
from .network.favorites import deal

FolderId = Annotated[int, Field(gt=0, lt=2**63, strict=True)]
TTL = 600


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    bvid: str = Field(pattern=r"^BV[A-Za-z0-9]{10}$")
    source: FolderId | None = None
    target: FolderId | None = None
    action: Literal["move", "copy", "add", "remove", "cleanup"]
    reason: str = Field(min_length=1, max_length=80)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.source is None) != (self.action == "add") or self.source == self.target:
            raise ValueError("来源与操作不符")
        if (self.target is None) != (self.action in {"remove", "cleanup"}):
            raise ValueError("目标与操作不符")
        if not self.reason.strip() or any(
            unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in self.reason
        ):
            raise ValueError("理由必须为单行可见文字")
        return self


def validate_batch(items):
    if not 1 <= len(items) <= 20 or len({c.bvid for c in items}) != len(items):
        raise SuiError("INVALID_REQUEST")
    if len({c.action == "cleanup" for c in items}) > 1:
        raise SuiError("INVALID_REQUEST")


def summary(p):
    return {k: p[k] for k in ("id", "status", "deadline", "results", "error") if k in p}


class Inbox:
    """Single outstanding proposal per local account; encrypted, atomic, no session data."""

    def __init__(self, home, space):
        if not re.fullmatch(r"account-[0-9a-f]{32}", space):
            raise SuiError("LOGIN_REQUIRED")
        self.space = space
        self.path = home / "favorite-proposals" / (space + ".dpapi")
        self.lock = FileLock(str(self.path.with_suffix(".lock")), timeout=2)

    @contextmanager
    def _edit(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.lock:
                rows = json.loads(Store._unseal(self.path)) if self.path.exists() else []
                before = json.dumps(rows)
                for p in rows:
                    if p["status"] in {"pending", "running"} and time() >= p["deadline"]:
                        p["status"] = "expired" if p["status"] == "pending" else "uncertain"
                        p["error"] = "EXPIRED"
                        p.pop("changes", None)
                yield rows
                after = json.dumps(rows[-24:])
                if before != after:
                    Store._seal(self.path, after.encode())
        except (OSError, ValueError, KeyError, Timeout) as exc:
            raise SuiError("STORE_ERROR") from exc

    def submit(self, items):
        validate_batch(items)
        with self._edit() as rows:
            if rows and rows[-1]["status"] in {"pending", "running"}:
                raise SuiError("SESSION_BUSY")
            p = dict(
                id=uuid4().hex,
                deadline=int(time()) + TTL,
                status="pending",
                changes=[c.model_dump() for c in items],
                results=["not_sent"] * len(items),
            )
            rows.append(p)
            return summary(p)

    def pending(self):
        with self._edit() as rows:
            if rows and rows[-1]["status"] == "pending":
                return rows[-1]

    def status(self, key):
        with self._edit() as rows:
            for p in rows:
                if p["id"] == key:
                    return summary(p)
        raise SuiError("INVALID_REQUEST")

    def advance(self, expected, previous, status, results=None, error=None):
        """Compare the entire proposal under the lock, including order and account."""
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        with self._edit() as rows:
            if not rows:
                raise SuiError("INVALID_REQUEST")
            p = rows[-1]
            if p["status"] != previous or any(
                p.get(k) != expected[k] for k in ("id", "deadline", "changes")
            ):
                raise SuiError("SESSION_BUSY")
            p["status"] = status
            if error:
                p["error"] = error
            if results is not None:
                p["results"] = list(results)
            if status not in {"pending", "running"}:
                p.pop("changes", None)
            return summary(p)


async def _inbox():
    app._grant("favorites")
    app._grant("favorite_proposals")
    # Bind an older login only on explicit proposal. No rotation, no credentials in the queue.
    auth, cookies = await app._access("favorites")
    space = await auth.note_space(allow_lookup=True, expected_ticket=cookies["SESSDATA"])
    return Inbox(app.home(), space)


@app.public
async def propose(changes: list[Change]) -> dict:
    validate_batch(changes)
    return (await _inbox()).submit(changes)


@app.public
async def proposal_status(plan_id: str) -> dict:
    app._grant("favorites")
    app._grant("favorite_proposals")
    return Inbox(app.home(), await app.session().note_space()).status(plan_id)


def require(condition):
    if not condition:
        raise SuiError("INVALID_REQUEST")


def owner(profile):
    mid = profile.get("mid")
    require(profile.get("isLogin") is True and type(mid) is int and mid > 0)
    return mid


async def membership(api, mid, aid, change):
    raw = await api.get("favorite_membership", up_mid=mid, rid=aid, type=2)
    records = {}
    for row in raw.get("list") or []:
        require(isinstance(row, dict) and type(row.get("id")) is int)
        folder = row["id"]
        if folder not in (change.source, change.target):
            continue
        require(type(row.get("mid")) is int and row["mid"] == mid and folder not in records)
        require(isinstance(row.get("title"), str) and row["title"].strip())
        require(type(row.get("attr")) is int and row["attr"] >= 0)
        flag = row.get("fav_state")
        require(type(flag) is int and flag in (0, 1))
        records[folder] = (row["title"], row["attr"], bool(flag))
    require(all(k in records for k in [change.source, change.target] if k is not None))
    return records


async def invalid_in_folder(api, source, requested, check, pages=None):
    # One scan per folder at display time. Before a write re-fetch the exact page;
    # earlier approved deletions can also shift one row onto the preceding page.
    found = {}
    for page in pages or range(1, 501):
        check()
        data = await api.get("favorites", media_id=source, pn=page, ps=20, platform="web")
        check()
        rows = data.get("medias") or []
        require(isinstance(rows, list) and len(rows) <= 20)
        for row in rows:
            require(isinstance(row, dict))
            bv = row.get("bvid") or row.get("bv_id")
            if bv in requested:
                require(invalid_candidate(row) and bv not in found)
                found[bv] = (row, page)
        if len(found) == len(requested):
            return found
        if pages is None and (not rows or data.get("has_more") is not True):
            break
    raise SuiError("INVALID_REQUEST")


@dataclass(frozen=True)
class Checked:
    change: Change
    aid: int
    title: str
    author: str
    folders: dict
    invalid_flag: int | None

    def display(self):
        def describe(fid):
            if fid is not None:
                title, attr, _ = self.folders[fid]
                return {"name": title, "visibility": "私密" if attr & 1 else "公开", "id": str(fid)}

        return dict(
            bvid=self.change.bvid,
            action=self.change.action,
            source=describe(self.change.source),
            target=describe(self.change.target),
            reason=self.change.reason,
            title=self.title,
            uploader=self.author,
            invalid=self.invalid_flag,
        )


async def inspect(api, mid, c, check, invalid=None):
    check()
    if c.action == "cleanup":
        row = invalid
        require(row is not None and invalid_candidate(row))
        aid = row["id"]
        title = row["title"]
        name = (row.get("upper") or {}).get("name") or ""
        flag = row["attr"]
    else:
        data = await api.detail(c.bvid)
        require(data["bvid"] == c.bvid)
        aid, title, name, flag = data["aid"], data["title"], data["uploader"], None
    require(
        type(aid) is int
        and aid > 0
        and isinstance(title, str)
        and title.strip()
        and isinstance(name, str)
    )
    check()
    folders = await membership(api, mid, aid, c)
    check()
    if c.source is not None:
        require(folders[c.source][2])
    if c.target is not None:
        require(not folders[c.target][2])
    return Checked(c, aid, title, name, folders, flag)


class Reviewer:
    """Local-only executor. No write without the opt-in, a frozen selection and native consent."""

    def __init__(self, inbox, api, lease, *, enabled=False, confirm=None):
        self.inbox = inbox
        self.api = api
        self.lease = lease
        self.enabled = enabled is True
        self.confirm = confirm
        self.plan = None
        self.checked = ()
        self.mid = None
        self._cancelled = Event()
        self._invalid = {}

    def cancel(self):
        self._cancelled.set()

    def _check(self):
        if self._cancelled.is_set() or time() >= self.plan["deadline"]:
            raise SuiError("SESSION_BUSY")

    async def open(self):
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        p = self.inbox.pending()
        if not p:
            return {"status": "empty"}
        self.plan = p
        self.checked = ()
        changes = [Change.model_validate(row) for row in p["changes"]]
        validate_batch(changes)
        self._check()
        self.mid = owner(await self.api.get("profile"))
        self._invalid = {}
        for source in dict.fromkeys(c.source for c in changes if c.action == "cleanup"):
            wanted = {c.bvid for c in changes if c.source == source}
            self._invalid.update(await invalid_in_folder(self.api, source, wanted, self._check))
        self.checked = tuple(
            [
                await inspect(
                    self.api,
                    self.mid,
                    c,
                    self._check,
                    self._invalid[c.bvid][0] if c.action == "cleanup" else None,
                )
                for c in changes
            ]
        )
        require(self.inbox.status(p["id"])["status"] == "pending")
        return {
            **summary(p),
            "enabled": self.enabled,
            "rows": [item.display() for item in self.checked],
        }

    def reject(self):
        require(self.plan is not None)
        return self.inbox.advance(self.plan, "pending", "rejected")

    async def execute(self, selection):
        if diagnostics.is_mcp() or not self.enabled or not self.confirm:
            raise SuiError("ACCESS_DENIED")
        require(self.plan and self.checked and isinstance(selection, list) and selection)
        require(all(type(i) is int and 0 <= i < len(self.checked) for i in selection))
        chosen = sorted(set(selection))
        require(len(chosen) == len(selection))
        self._check()
        require(self.inbox.status(self.plan["id"])["status"] == "pending")
        if self.confirm([self.checked[i] for i in chosen]) is not True:
            return self.inbox.status(self.plan["id"])
        results = ["not_sent" if i in chosen else "skipped" for i in range(len(self.checked))]
        self.inbox.advance(self.plan, "pending", "running", results)
        final = "applied"
        error = None
        try:
            with self.lease(self.inbox.space) as (api, post):
                require(owner(await api.get("profile")) == self.mid)
                for i in chosen:
                    checked = self.checked[i]
                    c = checked.change
                    row = None
                    if c.action == "cleanup":
                        page = self._invalid[c.bvid][1]
                        pages = [page, page - 1] if page > 1 else [page]
                        fresh = await invalid_in_folder(api, c.source, {c.bvid}, self._check, pages)
                        row = fresh[c.bvid][0]
                    require(await inspect(api, self.mid, c, self._check, row) == checked)
                    await self._write(api, post, i, checked, results)
        except Exception as exc:
            # Never retry: a timed-out server may have committed the request.
            error = exc.code if isinstance(exc, SuiError) else "INTERNAL_ERROR"
            if "uncertain" in results:
                final = "uncertain"
            elif "applied" in results or "copied" in results:
                final = "partial"
            else:
                final = "stale" if error in ("INVALID_REQUEST", "SESSION_BUSY") else "failed"
        if time() >= self.plan["deadline"]:
            return self.inbox.status(self.plan["id"])
        return self.inbox.advance(self.plan, "running", final, results, error)

    async def _write(self, api, post, i, checked, results):
        c = checked.change
        expected = checked.folders.copy()

        async def step(folder, add):
            # Persist an uncertain intent before sending, even if the process dies mid-call.
            self._check()
            results[i] = "uncertain"
            self.inbox.advance(self.plan, "running", "running", results)
            self._check()
            await post(checked.aid, folder, add)
            expected[folder] = (*expected[folder][:2], add)
            self._check()
            require(await membership(api, self.mid, checked.aid, c) == expected)
            results[i] = "copied" if add and c.action == "move" else "applied"
            self.inbox.advance(self.plan, "running", "running", results)

        if c.target:
            await step(c.target, True)
        if c.action in {"move", "cleanup", "remove"}:
            await step(c.source, False)


async def local_reviewer(enabled, confirm):
    """Only the user-launched approval window calls this, never a tool or read-only viewer."""
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    auth = app.session()
    cookies = await auth.cookies(refresh=False)
    if not cookies:
        raise SuiError("LOGIN_REQUIRED")
    space = await auth.note_space(expected_ticket=cookies["SESSDATA"])

    @contextmanager
    def lease(expected):
        with auth.favorite_lease(expected) as current:
            network = Network()
            yield Api(network, current), partial(deal, network, current)

    return Reviewer(
        Inbox(app.home(), space), Api(Network(), cookies), lease, enabled=enabled, confirm=confirm
    )
