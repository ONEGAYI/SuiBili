"""Account-bound favorite proposals. MCP can enqueue and inspect, never execute."""

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Event
from time import time

from . import app, diagnostics, favorite_folders
from .contracts import SuiError
from .cover_links import cover_key
from .favorite_drafts import _CHANGES, Change, Inbox, summary, validate_plan
from .favorite_folders import (
    CheckedFolder,
    FolderChange,
    Stale,
    folder_records,
    parallel,
    require,
)
from .favorite_hints import FRESH_SECONDS, RecentFavorites, projection
from .library import folder_visibility, invalid_candidate
from .network import Api, Network
from .network.favorites import Writer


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
    if profile.get("isLogin") is False:
        raise SuiError("SESSION_EXPIRED")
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
    """Compact indexes and expected page counts for fallback invalid-video scans."""
    folders = {f for c in changes for f in (c.source, c.target) if f is not None}
    exact = catalog is None and len(folders) + 1 >= len(changes)
    if exact:
        # Cleanup must open the source itself before it can ask for video
        # membership. Avoid requesting pages from a folder that no longer exists.
        folders = {c.source for c in changes if c.action == "cleanup"}
        if not folders:
            return {}, {}

    async def fetch(fid):
        return await api.get("favorite_ids", media_id=fid, platform="web")

    # A deleted folder has no ID endpoint left to read. A missing key below
    # means "use an exact lookup"; a present None means "not in the catalog".
    check()
    if catalog is None:
        catalog = await api.get("folders", up_mid=mid)
    meta = folder_records(catalog, mid, folders)
    indexes = dict.fromkeys(folders - meta.keys())
    last_pages = {
        fid: max(1, (count + 19) // 20)
        for fid, record in meta.items()
        if type(count := record.get("media_count")) is int and 0 <= count <= 100_000
    }
    if exact:
        return indexes, last_pages
    data = await parallel(sorted(meta), fetch, check)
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
    return indexes, last_pages


async def membership(api, mid, aid, change, indexes):
    wanted = {change.source, change.target} - {None}
    if wanted <= indexes.keys():
        return {
            fid: (indexes[fid].name, indexes[fid].attr, (2, aid) in indexes[fid].members)
            for fid in wanted
            if indexes[fid] is not None
        }
    raw = await api.get("favorite_membership", up_mid=mid, rid=aid, type=2)
    records = folder_records(raw, mid, wanted)
    for row in records.values():
        flag = row.get("fav_state")
        require(type(flag) is int and flag in (0, 1))
    return {fid: (r["title"], r["attr"], bool(r["fav_state"])) for fid, r in records.items()}


async def _video_page(api, source, pn):
    data = await api.get("favorites", media_id=source, pn=pn, ps=20, platform="web")
    rows, more = data.get("medias"), data.get("has_more", False)
    if rows is None and "medias" in data:
        rows = []
    if not isinstance(rows, list) or len(rows) > 20 or type(more) is not bool:
        raise SuiError("BAD_RESPONSE")
    return rows, more


async def invalid_in_folder(api, source, requested, check, scanned, last_page=None):
    # Without page hints, scan once per folder, not once per invalid video.
    found = {}
    page = 0
    empty = 0
    previous = None
    while True:
        page += 1
        check()
        if (source, page) in scanned:
            rows, more = scanned[source, page]
        else:
            rows, more = await _video_page(api, source, page)
            check()
        if rows and any(r.get("bvid") or r.get("bv_id") for r in rows if isinstance(r, dict)):
            require(rows != previous)
        previous = rows
        for row in rows:
            require(isinstance(row, dict))
            bv = row.get("bvid") or row.get("bv_id")
            if bv in requested:
                require(bv not in found)
                found[bv] = (row, page)
        if len(found) == len(requested):
            return found
        if not more:
            break
        # The platform pages by slots before excluding hidden resources. Even
        # a completely empty page can precede the candidate. Contradictory
        # pagination is a read failure, not evidence that a video disappeared.
        empty = 0 if rows else empty + 1
        if empty and (page >= last_page if last_page else empty >= 8):
            raise SuiError("BAD_RESPONSE")
    return found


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

    def identity(self):
        return [
            self.aid,
            self.title,
            self.author,
            self.invalid_flag,
            [[fid, *self.folders[fid]] for fid in sorted(self.folders)],
        ]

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
        if c.action == "cleanup" and not invalid_candidate(row):
            return Stale(c, "当前没有可核实的失效标记")
        if c.action != "cleanup" and invalid_candidate(row):
            return Stale(c, "视频已失效，不能按原建议操作")
        aid = row["id"]
        title = row["title"]
        name = (row.get("upper") or row.get("owner") or {}).get("name") or ""
        flag = row["attr"] if c.action == "cleanup" else None
        key, duration = cover_key(row.get("cover")), row.get("duration")
    else:
        if c.action == "cleanup":
            return Stale(c, "在来源夹中未找到这条失效收藏")
        try:
            data = await api.detail(c.bvid, include_cover=True)
        except SuiError as exc:
            if exc.code == "VIDEO_UNAVAILABLE":
                return Stale(c, "视频已不可用")
            raise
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
    if not ({c.source, c.target} - {None}) <= folders.keys():
        return Stale(c, "未找到来源或目标收藏夹")
    item = Checked(c, aid, title, name, folders, flag, key, duration)
    if c.target is not None and folders[c.target][2]:
        return Stale(c, "目标夹已有此视频", item)
    if c.source is not None and not folders[c.source][2]:
        return Stale(c, "来源夹已没有此视频", item)
    return item


def _dependents(rows, stale):
    """A skipped copy/move must not turn a linked action into a larger removal."""
    affected = set()
    copies = set()
    for i in stale:
        change = rows[i].change
        if isinstance(change, Change):
            affected.add(change.source)
            if change.action == "copy":
                copies.add((change.source, change.bvid))
    for i, item in enumerate(rows):
        c = item.change
        if c.action == "delete_folder" and c.source in affected:
            yield i
        if c.action in {"move", "cleanup", "remove"} and (c.source, c.bvid) in copies:
            yield i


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
        if self._cancelled.is_set():
            raise SuiError("SESSION_BUSY")

    async def _snapshot(self, api, changes, indexes, last_pages, *, recheck=False):
        videos = {}
        needed = []
        stale = {}
        now = time()
        for c in changes:
            key = c.source, c.bvid
            if any(fid in indexes and indexes[fid] is None for fid in (c.source, c.target)):
                stale[c] = Stale(c, "未找到来源或目标收藏夹")
                continue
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
                if idx and (2, row["id"]) not in idx.members:
                    stale[c] = Stale(c, "来源夹已没有此视频")
                    continue
                videos[key] = row
                continue
            if key in self._pages:
                needed.append((c.source, self._pages[key]))

        async def page(key):
            return await _video_page(api, *key)

        pages = await parallel(needed, page, self._check, width=3)
        for (fid, _), (rows, _) in pages.items():
            for row in rows:
                require(isinstance(row, dict))
                key = fid, row.get("bvid") or row.get("bv_id")
                videos[key] = row
                if not recheck and key in self._pages and (data := projection(row)):
                    self._hints[key] = (now, data)

        missing = {}
        for c in changes:
            if c not in stale and c.action == "cleanup" and (c.source, c.bvid) not in videos:
                missing.setdefault(c.source, set()).add(c.bvid)
        for source, wanted in missing.items():
            found = await invalid_in_folder(
                api, source, wanted, self._check, pages, last_pages.get(source)
            )
            for bv, (row, pn) in found.items():
                self._pages[source, bv] = pn
                videos[source, bv] = row

        async def read(c):
            if c in stale:
                return stale[c]
            item = await inspect(
                api, self.mid, c, self._check, indexes, videos.get((c.source, c.bvid))
            )
            idx = indexes.get(c.source)
            if (
                idx
                and isinstance(item, Checked)
                and idx.video_ids.get(c.bvid, item.aid) != item.aid
            ):
                return Stale(c, "视频编号已变化")
            return item

        checked = await parallel(changes, read, self._check)
        return tuple(checked.values())

    async def open(self):
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        key = self.plan["id"] if self.plan else self.request_id
        p = self.inbox.pending(key)
        if not p:
            self.checked = ()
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
        saved = p.get("selection", {})
        for key in saved:
            c = changes[int(key)]
            if c.action == "cleanup":
                # A restored destructive choice needs the current invalid flag.
                hint = self._hints.pop((c.source, c.bvid), None)
                if hint and "page" in hint[1]:
                    self._pages[c.source, c.bvid] = hint[1]["page"]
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
                indexes, last_pages = await folder_indexes(
                    self.api, self.mid, videos, self._check, catalog
                )
                rows = await self._snapshot(self.api, videos, indexes, last_pages)
                by_change.update(zip(videos, rows, strict=True))
            checked = [by_change[c] for c in changes]
        self._check()
        stale = {i for i, item in enumerate(checked) if isinstance(item, Stale)}
        for i in _dependents(checked, stale):
            if i not in stale:
                item = checked[i]
                checked[i] = Stale(item.change, "关联的视频操作已变化，已暂停移除", item)
        matched = {
            str(i): saved[str(i)]
            for i, item in enumerate(checked)
            if not isinstance(item, Stale) and str(i) in saved and saved[str(i)] == item.identity()
        }
        # Even an otherwise valid move can lose its checkmark (for example,
        # the target has been renamed). Do not restore a larger removal alone.
        for i in _dependents(checked, map(int, saved.keys() - matched.keys())):
            matched.pop(str(i), None)
        # Reopening can forget stale choices; it never selects new ones.
        self.inbox.save(p, matched, reviewed=True)
        self.checked = tuple(checked)
        return {
            **summary(p),
            "enabled": self.enabled,
            "interactive": self.request_id is not None,
            "selected": [int(key) for key in matched],
            "rows": [item.display() for item in self.checked],
        }

    def save_selection(self, selection):
        self._check()
        require(self.plan and self.checked and isinstance(selection, list))
        require(all(type(i) is int and 0 <= i < len(self.checked) for i in selection))
        chosen = sorted(set(selection))
        require(len(chosen) == len(selection))
        require(not any(isinstance(self.checked[i], Stale) for i in chosen))
        self.inbox.save(self.plan, {str(i): self.checked[i].identity() for i in chosen})
        return chosen

    def reject(self):
        require(self.plan is not None)
        return self.inbox.advance(self.plan, "pending", "rejected")

    async def execute(self, selection):
        if diagnostics.is_mcp() or not self.confirm:
            raise SuiError("ACCESS_DENIED")
        with diagnostics.approval(
            self.inbox.home, "review_execute", (self.plan or {}).get("id", "")
        ) as trace:
            with self.inbox.execution():
                result = await self._execute(selection)
            trace.receipt(result)
            return result

    async def _preflight(self, api, chosen):
        """Only confirmed, unchanged rows can reach the writer. Global errors still abort."""
        require(owner(await api.get("profile")) == self.mid)
        videos = [i for i in chosen if isinstance(self.checked[i], Checked)]
        folders = [i for i in chosen if isinstance(self.checked[i], CheckedFolder)]
        catalog = await api.get("folders", up_mid=self.mid) if folders else None
        indexes = {}
        stale = set()
        if videos:
            changes = [self.checked[i].change for i in videos]
            indexes, last_pages = await folder_indexes(api, self.mid, changes, self._check, catalog)
            fresh = await self._snapshot(api, changes, indexes, last_pages, recheck=True)
            stale.update(
                i for i, current in zip(videos, fresh, strict=True) if current != self.checked[i]
            )
        if folders:
            changed = await favorite_folders.verify_selection(
                api,
                self.mid,
                [self.checked[i] for i in folders],
                self._check,
                catalog=catalog,
                known_members={fid: idx.members for fid, idx in indexes.items() if idx},
            )
            stale.update(i for i in folders if self.checked[i].change.source in changed)
        return stale.union(_dependents(self.checked, stale))

    async def _execute(self, selection):
        if not self.enabled and not (self.plan and self.request_id == self.plan["id"]):
            raise SuiError("ACCESS_DENIED")
        require(selection)
        chosen = self.save_selection(selection)
        if self.confirm([self.checked[i] for i in chosen]) is not True:
            return self.inbox.status(self.plan["id"])
        self._check()
        results = ["stale" if isinstance(item, Stale) else "skipped" for item in self.checked]
        for i in chosen:
            results[i] = "not_sent"
        self.inbox.advance(self.plan, "pending", "running", results)
        final = "applied"
        error = None
        try:
            with self.lease(self.inbox.space) as (api, post):
                async with api.pool():
                    excluded = await self._preflight(api, chosen)
                    for i in excluded.intersection(chosen):
                        results[i] = "stale"
                    eligible = [i for i in chosen if i not in excluded]
                    await self._apply(api, post, eligible, results)
                    if "uncertain" in results:
                        folders = any(isinstance(self.checked[i], CheckedFolder) for i in eligible)
                        final = "partial" if folders and "applied" in results else "uncertain"
                    elif "copied" in results:
                        final = "partial"
                    elif any(results[i] != "applied" for i in chosen):
                        final = "partial" if "applied" in results else "stale"
        except Exception as exc:
            # Never retry: a timed-out server may have committed the request.
            error = exc.code if isinstance(exc, SuiError) else "INTERNAL_ERROR"
            if error in {"RATE_LIMITED", "BAD_RESPONSE"} and all(
                s in {"not_sent", "skipped", "stale"} for s in results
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
            if results[i] not in {"applied", "stale"}:
                return
        if deletes:
            items = [after_moves(i) for i in deletes]
            if groups or renames:
                diagnostics.begin_group()
                changed = await favorite_folders.verify_selection(api, self.mid, items, self._check)
                deletes = [i for i in deletes if self.checked[i].change.source not in changed]
                items = [item for item in items if item.change.source not in changed]
            if deletes:
                await self._write(api, post, deletes, results, items)

    async def _write(self, api, post, group, results, items):
        diagnostics.begin_group()
        c = items[0].change
        folders = isinstance(items[0], CheckedFolder)
        if folders and c.action == "rename_folder":
            self._check()
            if not await favorite_folders.verify_rename(api, self.mid, items[0]):
                results[group[0]] = "stale"
                return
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
            indexes, _ = await folder_indexes(api, self.mid, [r.change for r in items], self._check)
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
