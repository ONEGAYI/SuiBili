"""Account-bound favorite proposals. MCP can enqueue and inspect, never execute."""

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Event
from time import time
from typing import Literal, Self
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from . import app, diagnostics, favorite_folders
from .auth.storage import Store
from .contracts import SuiError
from .cover_links import cover_key
from .favorite_folders import (
    CheckedFolder,
    FolderChange,
    FolderId,
    Reason,
    folder_records,
    parallel,
    require,
)
from .library import folder_visibility, invalid_candidate
from .network import Api, Network
from .network.favorites import Writer

TTL = 600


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


_BATCH = TypeAdapter(list[Change | FolderChange])


def validate_batch(items):
    if not 1 <= len(items) <= 20:
        raise SuiError("INVALID_REQUEST")
    if all(isinstance(c, FolderChange) for c in items):
        require(len({c.source for c in items}) == len(items))
        require(len({c.action for c in items}) == 1)
        if items[0].action == "rename_folder":
            require(len({c.new_title.casefold() for c in items}) == len(items))
        return
    require(all(isinstance(c, Change) for c in items))
    require(len({c.bvid for c in items}) == len(items))
    require(len({c.action == "cleanup" for c in items}) == 1)


def summary(p):
    return {k: p[k] for k in ("id", "status", "deadline", "results", "error") if k in p}


class Inbox:
    """Single outstanding proposal per local account; encrypted, atomic, no session data."""

    def __init__(self, home, space):
        if not re.fullmatch(r"account-[0-9a-f]{32}", space):
            raise SuiError("LOGIN_REQUIRED")
        self.space = space
        self.home = home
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
            else:
                p.pop("error", None)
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


def handoff(plan):
    if plan["status"] == "pending":
        from .desktop import request_review

        plan["window"] = request_review(plan["id"], app.home())
    return plan


@app.public
async def propose(changes: list[Change | FolderChange], *, open_review: bool = True) -> dict:
    validate_batch(changes)
    plan = (await _inbox()).submit(changes)
    result = handoff(plan) if open_review else plan
    diagnostics.proposal_result(result)
    return result


@app.public
async def open_proposal(plan_id: str) -> dict:
    result = handoff((await _inbox()).status(plan_id))
    diagnostics.proposal_result(result)
    return result


@app.public
async def proposal_status(plan_id: str) -> dict:
    app._grant("favorites")
    app._grant("favorite_proposals")
    result = Inbox(app.home(), await app.session().note_space()).status(plan_id)
    diagnostics.proposal_result(result)
    return result


def owner(profile):
    mid = profile.get("mid")
    require(profile.get("isLogin") is True and type(mid) is int and mid > 0)
    return mid


@dataclass
class FolderIndex:
    name: str
    attr: int
    aids: set[int]
    pages: dict[str, int]


async def folder_indexes(api, mid, changes, check):
    """One directory and one compact ID list per folder instead of one lookup per BV."""
    folders = {f for c in changes for f in (c.source, c.target) if f is not None}
    if len(folders) + 1 >= len(changes):
        return {}

    async def fetch(fid):
        if fid is None:
            return await api.get("folders", up_mid=mid)
        return await api.get("favorite_ids", media_id=fid, platform="web")

    data = await parallel([None, *sorted(folders)], fetch, check)
    meta = folder_records(data[None], mid, folders)
    indexes = {}
    for fid, record in meta.items():
        rows = data[fid].get("medias")
        count = record.get("media_count")
        # Only a complete set proves absence. Use the exact per-video query on count drift.
        if not isinstance(rows, list) or type(count) is not int or len(rows) != count:
            continue
        aids, pages, seen = set(), {}, set()
        for pos, row in enumerate(rows):
            require(isinstance(row, dict))
            kind, aid = row.get("type"), row.get("id")
            require(type(kind) is int and type(aid) is int and aid > 0)
            seen.add((kind, aid))
            if kind == 2:
                aids.add(aid)
                bv = row.get("bvid") or row.get("bv_id")
                if isinstance(bv, str):
                    pages[bv] = pos // 20 + 1
        if len(seen) == count:
            indexes[fid] = FolderIndex(record["title"], record["attr"], aids, pages)
    return indexes


async def membership(api, mid, aid, change, indexes):
    wanted = {change.source, change.target} - {None}
    if wanted <= indexes.keys():
        return {
            fid: (indexes[fid].name, indexes[fid].attr, aid in indexes[fid].aids) for fid in wanted
        }
    raw = await api.get("favorite_membership", up_mid=mid, rid=aid, type=2)
    records = folder_records(raw, mid, wanted)
    for row in records.values():
        flag = row.get("fav_state")
        require(type(flag) is int and flag in (0, 1))
    return {fid: (r["title"], r["attr"], bool(r["fav_state"])) for fid, r in records.items()}


async def invalid_in_folder(api, source, requested, check):
    # Without page hints, scan once per folder, not once per invalid video.
    found = {}
    for page in range(1, 501):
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
        if not rows or data.get("has_more") is not True:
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
    cover_key: str | None = field(default=None, compare=False)
    duration: int | None = field(default=None, compare=False)

    def display(self):
        def describe(fid):
            if fid is not None:
                title, attr, _ = self.folders[fid]
                label = {"private": "私密", "public": "公开"}[folder_visibility(attr)]
                return {"name": title, "visibility": label, "id": str(fid)}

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


async def inspect(api, mid, c, check, indexes, row):
    check()
    if row is not None:
        require(row.get("type") == 2)
        require(invalid_candidate(row) if c.action == "cleanup" else not invalid_candidate(row))
        aid = row["id"]
        title = row["title"]
        name = (row.get("upper") or row.get("owner") or {}).get("name") or ""
        flag = row["attr"] if c.action == "cleanup" else None
        key, duration = cover_key(row.get("cover")), row.get("duration")
    else:
        require(c.action != "cleanup")
        data = await api.detail(c.bvid, include_cover=True)
        require(data["bvid"] == c.bvid)
        aid, title, name, flag = data["aid"], data["title"], data["uploader"], None
        key, duration = data.get("cover_key"), data.get("total_duration")
    require(
        type(aid) is int
        and aid > 0
        and isinstance(title, str)
        and title.strip()
        and isinstance(name, str)
    )
    check()
    folders = await membership(api, mid, aid, c, indexes)
    check()
    if c.source is not None:
        require(folders[c.source][2])
    if c.target is not None:
        require(not folders[c.target][2])
    return Checked(c, aid, title, name, folders, flag, key, duration)


class Reviewer:
    """Local-only executor. No write without the opt-in, a frozen selection and native consent."""

    def __init__(self, inbox, api, lease, *, enabled=False, confirm=None, request_id=None):
        self.inbox = inbox
        self.api = api
        self.lease = lease
        self.enabled = enabled is True
        self.request_id = request_id
        self.confirm = confirm
        self.plan = None
        self.checked = ()
        self.mid = None
        self._cancelled = Event()
        self._pages = {}

    def cancel(self):
        self._cancelled.set()

    def _check(self):
        if self._cancelled.is_set() or time() >= self.plan["deadline"]:
            raise SuiError("SESSION_BUSY")

    async def _snapshot(self, api, changes):
        indexes = await folder_indexes(api, self.mid, changes, self._check)
        for c in changes:
            if c.source in indexes and c.bvid in indexes[c.source].pages:
                self._pages[c.bvid] = indexes[c.source].pages[c.bvid]

        async def page(key):
            source, pn = key
            data = await api.get("favorites", media_id=source, pn=pn, ps=20, platform="web")
            rows = data.get("medias") or []
            require(isinstance(rows, list) and len(rows) <= 20)
            return rows

        pages = await parallel(
            ((c.source, self._pages[c.bvid]) for c in changes if c.bvid in self._pages),
            page,
            self._check,
        )
        videos = {}
        for (fid, _), rows in pages.items():
            for row in rows:
                require(isinstance(row, dict))
                videos[fid, row.get("bvid") or row.get("bv_id")] = row

        missing = {}
        for c in changes:
            if c.action == "cleanup" and (c.source, c.bvid) not in videos:
                missing.setdefault(c.source, set()).add(c.bvid)
        for source, wanted in missing.items():
            found = await invalid_in_folder(api, source, wanted, self._check)
            for bv, (row, pn) in found.items():
                self._pages[bv] = pn
                videos[source, bv] = row

        async def read(c):
            return await inspect(
                api, self.mid, c, self._check, indexes, videos.get((c.source, c.bvid))
            )

        checked = await parallel(changes, read, self._check)
        return tuple(checked.values())

    async def open(self):
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        p = self.inbox.pending()
        if not p or (self.request_id is not None and self.request_id != p["id"]):
            return {"status": "empty"}
        if self.plan is not None and self.plan["id"] != p["id"]:
            return {"status": "empty"}
        self.plan = p
        with diagnostics.approval(self.inbox.home, "review_open", p["id"]) as trace:
            result = await self._open(p)
            trace.receipt(result)
            return result

    async def _open(self, p):
        self.checked = ()
        self._pages.clear()
        changes = _BATCH.validate_python(p["changes"])
        validate_batch(changes)
        self._check()
        async with self.api.pool():
            self.mid = owner(await self.api.get("profile"))
            if isinstance(changes[0], FolderChange):
                checked = await favorite_folders.snapshot(self.api, self.mid, changes, self._check)
            else:
                checked = await self._snapshot(self.api, changes)
        self._check()
        if p.get("error") == "RATE_LIMITED":
            # Successful manual reload, after a preflight with no write attempts.
            self.inbox.advance(p, "pending", "pending")
            p.pop("error", None)
        else:
            require(self.inbox.status(self.plan["id"])["status"] == "pending")
        self.checked = checked
        return {
            **summary(p),
            "enabled": self.enabled,
            "interactive": self.request_id is not None,
            "rows": [item.display() for item in self.checked],
        }

    def reject(self):
        require(self.plan is not None)
        return self.inbox.advance(self.plan, "pending", "rejected")

    async def execute(self, selection):
        if diagnostics.is_mcp() or not self.confirm:
            raise SuiError("ACCESS_DENIED")
        with diagnostics.approval(
            self.inbox.home, "review_execute", (self.plan or {}).get("id", "")
        ) as trace:
            result = await self._execute(selection)
            trace.receipt(result)
            return result

    async def _execute(self, selection):
        if not self.enabled and not (self.plan and self.request_id == self.plan["id"]):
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
                async with api.pool():
                    require(owner(await api.get("profile")) == self.mid)
                    selection = tuple(self.checked[i] for i in chosen)
                    if isinstance(selection[0], CheckedFolder):
                        await favorite_folders.verify_selection(
                            api, self.mid, selection, self._check
                        )
                        batches = (
                            [chosen]
                            if selection[0].change.action == "delete_folder"
                            else [[i] for i in chosen]
                        )
                    else:
                        require(
                            await self._snapshot(api, [r.change for r in selection]) == selection
                        )
                        groups = {}
                        for i in chosen:
                            c = self.checked[i].change
                            # Add (no source folder) has only a single-video endpoint.
                            route = (c.action, c.source, c.target, i if c.action == "add" else None)
                            groups.setdefault(route, []).append(i)
                        batches = groups.values()
                    for group in batches:
                        diagnostics.begin_group()
                        await self._write(api, post, group, results)
                        if any(results[i] != "applied" for i in group):
                            if isinstance(selection[0], CheckedFolder) and "applied" in results:
                                final = "partial"
                            else:
                                final = "uncertain" if "uncertain" in results else "partial"
                            break
        except Exception as exc:
            # Never retry: a timed-out server may have committed the request.
            error = exc.code if isinstance(exc, SuiError) else "INTERNAL_ERROR"
            if (
                error == "RATE_LIMITED"
                and isinstance(self.checked[0], CheckedFolder)
                and all(s in {"not_sent", "skipped"} for s in results)
            ):
                # No POST began. Keep this plan, but require a new review and native confirmation.
                self.checked = ()
                return self.inbox.advance(
                    self.plan, "running", "pending", ["not_sent"] * len(results), error
                )
            if "uncertain" in results:
                final = "uncertain"
            elif "applied" in results or "copied" in results:
                final = "partial"
            else:
                final = "stale" if error in ("INVALID_REQUEST", "SESSION_BUSY") else "failed"
        if time() >= self.plan["deadline"]:
            return self.inbox.status(self.plan["id"])
        return self.inbox.advance(self.plan, "running", final, results, error)

    async def _write(self, api, post, group, results):
        items = [self.checked[i] for i in group]
        c = items[0].change
        folders = isinstance(items[0], CheckedFolder)
        if folders and c.action == "rename_folder":
            self._check()
            await favorite_folders.verify_rename(api, self.mid, items[0])
        self._check()
        for i in group:
            results[i] = "uncertain"
        self.inbox.advance(self.plan, "running", "running", results)
        self._check()
        lost_ack = None
        try:
            if folders:
                await post.folders(items)
            else:
                await post(
                    self.mid, [r.aid for r in items], c.source, c.target, move=c.action == "move"
                )
        except SuiError as exc:
            if exc.code not in {"BAD_RESPONSE", "NETWORK_TIMEOUT", "NETWORK_ERROR", "HTTP_ERROR"}:
                raise
            # The server may already have committed. Reconcile via GET, never replay a POST.
            lost_ack = exc

        self._check()
        if folders:
            verified = await favorite_folders.readback(api, self.mid, items)
            for i, ok in zip(group, verified, strict=True):
                if ok:
                    results[i] = "applied"
            if lost_ack and not all(verified):
                raise lost_ack
            self.inbox.advance(self.plan, "running", "running", results)
            return
        try:
            indexes = await folder_indexes(api, self.mid, [r.change for r in items], self._check)
        except SuiError as exc:
            if exc.code != "BAD_RESPONSE":
                raise
            # An unreadable compact index is not evidence that a video is absent.
            indexes = {}

        async def verify(i):
            item = self.checked[i]
            # Copy retains the source; a native move must change both memberships.
            expected = {
                fid: (title, attr, fid == c.target or c.action == "copy")
                for fid, (title, attr, _) in item.folders.items()
            }
            actual = await membership(api, self.mid, item.aid, c, indexes)
            if actual != expected and expected.keys() <= indexes.keys():
                # A folder index can lag the write. Only recheck conflicting rows.
                self._check()
                actual = await membership(api, self.mid, item.aid, c, {})
            if actual == expected:
                results[i] = "applied"
            elif c.action == "move" and actual == {**expected, c.source: item.folders[c.source]}:
                results[i] = "copied"

        await parallel(group, verify, self._check)
        if lost_ack and "uncertain" in results:
            raise lost_ack
        self.inbox.advance(self.plan, "running", "running", results)


async def local_reviewer(enabled, confirm, *, request_id=None):
    """Only the local approval window supplies native consent, never an MCP tool."""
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
            yield Api(network, current), Writer(network, current)

    return Reviewer(
        Inbox(app.home(), space),
        Api(Network(), cookies),
        lease,
        enabled=enabled,
        confirm=confirm,
        request_id=request_id,
    )
