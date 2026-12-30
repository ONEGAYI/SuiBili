"""Account-bound favorite proposals. MCP can enqueue and inspect, never execute."""

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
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
from .favorite_hints import FRESH_SECONDS, RecentFavorites, projection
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
    p.pop("changes", None)
    p.pop("hints", None)


class Inbox:
    """One encrypted proposal per account. Tabs are views of the same proposal."""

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
                        _clear(p)
                yield rows
                after = json.dumps(rows[-24:])
                if before != after:
                    Store._seal(self.path, after.encode())
        except (OSError, ValueError, KeyError, Timeout) as exc:
            raise SuiError("STORE_ERROR") from exc

    def submit(self, items, *, recent=None):
        validate_plan(items)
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
            hints = recent.select(self.space, items) if recent else None
            if hints:
                p["hints"] = hints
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
                _clear(p)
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
async def propose(
    changes: list[Change | FolderChange],
    *,
    open_review: bool = True,
    recent: RecentFavorites | None = None,
) -> dict:
    plan = (await _inbox()).submit(changes, recent=recent)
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
    members: set[tuple[int, int]]
    pages: dict[str, int]
    video_ids: dict[str, int]


async def folder_indexes(api, mid, changes, check, catalog=None):
    """One directory and one compact ID list per folder instead of one lookup per BV."""
    folders = {f for c in changes for f in (c.source, c.target) if f is not None}
    if catalog is None and len(folders) + 1 >= len(changes):
        return {}

    async def fetch(fid):
        if fid is None:
            return catalog if catalog is not None else await api.get("folders", up_mid=mid)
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
        pages, seen, video_ids = {}, set(), {}
        for pos, row in enumerate(rows):
            require(isinstance(row, dict))
            kind, aid = row.get("type"), row.get("id")
            require(type(kind) is int and type(aid) is int and aid > 0)
            seen.add((kind, aid))
            if kind == 2:
                bv = row.get("bvid") or row.get("bv_id")
                if isinstance(bv, str):
                    pages[bv] = pos // 20 + 1
                    video_ids[bv] = aid
        if len(seen) == count:
            indexes[fid] = FolderIndex(record["title"], record["attr"], seen, pages, video_ids)
    return indexes


async def membership(api, mid, aid, change, indexes):
    wanted = {change.source, change.target} - {None}
    if wanted <= indexes.keys():
        return {
            fid: (indexes[fid].name, indexes[fid].attr, (2, aid) in indexes[fid].members)
            for fid in wanted
        }
    raw = await api.get("favorite_membership", up_mid=mid, rid=aid, type=2)
    records = folder_records(raw, mid, wanted)
    for row in records.values():
        flag = row.get("fav_state")
        require(type(flag) is int and flag in (0, 1))
    return {fid: (r["title"], r["attr"], bool(r["fav_state"])) for fid, r in records.items()}


async def invalid_in_folder(api, source, requested, check, scanned):
    # Without page hints, scan once per folder, not once per invalid video.
    found = {}
    page = 0
    previous = None
    while True:
        page += 1
        if (source, page) in scanned:
            if not scanned[source, page]:
                break
            continue
        check()
        data = await api.get("favorites", media_id=source, pn=page, ps=20, platform="web")
        check()
        rows = data.get("medias") or []
        require(isinstance(rows, list) and len(rows) <= 20)
        if rows and any(r.get("bvid") or r.get("bv_id") for r in rows if isinstance(r, dict)):
            require(rows != previous)
        previous = rows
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
        self._hints = {}

    def cancel(self):
        self._cancelled.set()

    def _check(self):
        if self._cancelled.is_set() or time() >= self.plan["deadline"]:
            raise SuiError("SESSION_BUSY")

    def _require_current(self):
        require(self.inbox.status(self.plan["id"])["status"] == "pending")

    async def _snapshot(self, api, changes, indexes, *, recheck=False):
        videos = {}
        needed = []
        now = time()
        for c in changes:
            key = c.source, c.bvid
            idx = indexes.get(c.source)
            if idx and c.bvid in idx.pages:
                self._pages[key] = idx.pages[c.bvid]
            hint = self._hints.get(key)
            if hint and "page" in hint[1]:
                self._pages.setdefault(key, hint[1]["page"])
            # Hints are for presentation only. Membership and identity are checked
            # against fresh indexes or a per-resource membership query at each step.
            if (
                hint
                and 0 <= now - hint[0] < FRESH_SECONDS
                and not (recheck and c.action == "cleanup")
            ):
                row = hint[1]
                if idx:
                    require((2, row["id"]) in idx.members)
                videos[key] = row
                continue
            if key in self._pages:
                needed.append((c.source, self._pages[key]))

        async def page(key):
            source, pn = key
            data = await api.get("favorites", media_id=source, pn=pn, ps=20, platform="web")
            rows = data.get("medias") or []
            require(isinstance(rows, list) and len(rows) <= 20)
            return rows, data.get("has_more") is True

        pages = await parallel(needed, page, self._check, width=3)
        scanned = {}
        for (fid, pn), (rows, more) in pages.items():
            scanned[fid, pn] = more
            for row in rows:
                require(isinstance(row, dict))
                key = fid, row.get("bvid") or row.get("bv_id")
                videos[key] = row
                if not recheck and key in self._pages and (data := projection(row)):
                    self._hints[key] = (now, data)

        missing = {}
        for c in changes:
            if c.action == "cleanup" and (c.source, c.bvid) not in videos:
                missing.setdefault(c.source, set()).add(c.bvid)
        for source, wanted in missing.items():
            found = await invalid_in_folder(api, source, wanted, self._check, scanned)
            for bv, (row, pn) in found.items():
                self._pages[source, bv] = pn
                videos[source, bv] = row

        async def read(c):
            item = await inspect(
                api, self.mid, c, self._check, indexes, videos.get((c.source, c.bvid))
            )
            if c.source in indexes and c.bvid in indexes[c.source].video_ids:
                require(indexes[c.source].video_ids[c.bvid] == item.aid)
            return item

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
        changes = _CHANGES.validate_python(p["changes"])
        validate_plan(changes)
        for key, entry in p.get("hints", {}).items():
            c = changes[int(key)]
            if isinstance(c, Change):
                self._hints.setdefault((c.source, c.bvid), entry)
        self._check()
        async with self.api.pool():
            self.mid = owner(await self.api.get("profile"))
            folders = [c for c in changes if isinstance(c, FolderChange)]
            videos = [c for c in changes if isinstance(c, Change)]
            catalog = await self.api.get("folders", up_mid=self.mid) if folders else None
            by_change = {}
            if folders:
                # A deletion already needs the contents of its source. Reuse
                # those rows for any video actions in that same folder.
                wanted = {(c.source, c.bvid) for c in videos}

                def remember(fid, pn, rows):
                    for row in rows:
                        key = fid, row.get("bvid") or row.get("bv_id")
                        if key in wanted and (data := projection(row)):
                            self._pages[key] = pn
                            self._hints[key] = (time(), data)

                rows = await favorite_folders.snapshot(
                    self.api,
                    self.mid,
                    folders,
                    self._check,
                    catalog=catalog,
                    remember=remember if videos else None,
                )
                by_change.update(zip(folders, rows, strict=True))
            if videos:
                indexes = await folder_indexes(self.api, self.mid, videos, self._check, catalog)
                rows = await self._snapshot(self.api, videos, indexes)
                by_change.update(zip(videos, rows, strict=True))
            checked = tuple(by_change[c] for c in changes)
        self._check()
        if p.get("error") == "RATE_LIMITED":
            # Successful manual reload, after a preflight with no write attempts.
            self.inbox.advance(p, "pending", "pending")
            p.pop("error", None)
        else:
            self._require_current()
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
        self._require_current()
        if self.confirm([self.checked[i] for i in chosen]) is not True:
            return self.inbox.status(self.plan["id"])
        results = ["skipped"] * len(self.checked)
        for i in chosen:
            results[i] = "not_sent"
        self.inbox.advance(self.plan, "pending", "running", results)
        final = "applied"
        error = None
        try:
            with self.lease(self.inbox.space) as (api, post):
                async with api.pool():
                    require(owner(await api.get("profile")) == self.mid)
                    selection = tuple(self.checked[i] for i in chosen)
                    videos = tuple(r for r in selection if isinstance(r, Checked))
                    folders = tuple(r for r in selection if isinstance(r, CheckedFolder))
                    catalog = await api.get("folders", up_mid=self.mid) if folders else None
                    indexes = {}
                    if videos:
                        changes = [r.change for r in videos]
                        indexes = await folder_indexes(api, self.mid, changes, self._check, catalog)
                        fresh = await self._snapshot(api, changes, indexes, recheck=True)
                        require(fresh == videos)
                    if folders:
                        await favorite_folders.verify_selection(
                            api,
                            self.mid,
                            folders,
                            self._check,
                            catalog=catalog,
                            known_members={fid: idx.members for fid, idx in indexes.items()},
                        )
                    await self._apply(api, post, chosen, results)
                    if "uncertain" in results:
                        final = "partial" if folders and "applied" in results else "uncertain"
                    elif "copied" in results:
                        final = "partial"
        except Exception as exc:
            # Never retry: a timed-out server may have committed the request.
            error = exc.code if isinstance(exc, SuiError) else "INTERNAL_ERROR"
            if error == "RATE_LIMITED" and all(s in {"not_sent", "skipped"} for s in results):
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

    async def _apply(self, api, post, chosen, results):
        # Resolve video memberships first, then rename, then remove whole
        # folders. No failed route can silently discard the next route's source.
        groups = {}
        renames, deletes = [], []
        for i in chosen:
            c = self.checked[i].change
            if isinstance(c, FolderChange):
                (renames if c.new_title else deletes).append(i)
            else:
                action = "remove" if c.action == "cleanup" else c.action
                key = (action, c.source, c.target, i if action == "add" else None)
                groups.setdefault(key, []).append(i)

        delta = {}
        removed = {}
        # Delay a destructive route only when another selected action still
        # needs the very same membership. Keep unrelated requests in order.
        copies = {
            (c.source, c.bvid)
            for c in (self.checked[i].change for i in chosen)
            if c.action == "copy"
        }

        def after_copy(group):
            return any(
                c.action in ("move", "remove", "cleanup") and (c.source, c.bvid) in copies
                for c in (self.checked[i].change for i in group)
            )

        video_routes = sorted(groups.values(), key=after_copy)
        for group in video_routes:
            items = [self.checked[i] for i in group]
            await self._write(api, post, group, results, items)
            if any(results[i] != "applied" for i in group):
                return
            for item in items:
                c = item.change
                if c.action in ("move", "remove", "cleanup"):
                    delta[c.source] = delta.get(c.source, 0) - 1
                    removed.setdefault(c.source, set()).add(item.aid)
                if c.target is not None:
                    delta[c.target] = delta.get(c.target, 0) + 1

        def after_moves(i):
            item = self.checked[i]
            fid = item.change.source
            folder = replace(item.folder, count=item.folder.count + delta.get(fid, 0))
            gone = removed.get(fid, set())
            members = tuple(m for m in item.members if m.kind != 2 or m.rid not in gone)
            return replace(item, folder=folder, members=members)

        for i in renames:
            await self._write(api, post, [i], results, [after_moves(i)])
            if results[i] != "applied":
                return
        if deletes:
            items = [after_moves(i) for i in deletes]
            if groups or renames:
                diagnostics.begin_group()
                await favorite_folders.verify_selection(api, self.mid, items, self._check)
            await self._write(api, post, deletes, results, items)

    async def _write(self, api, post, group, results, items):
        diagnostics.begin_group()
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
