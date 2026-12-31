"""Account-bound favorite proposals. MCP can enqueue and inspect, never execute."""

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Event
from time import time

from . import app, diagnostics, favorite_folders, mcp_access
from .auth.storage import Store
from .contracts import SuiError
from .cover_links import cover_key
from .favorite_drafts import _CHANGES, PREFLIGHT_RETRY, Change, Inbox, summary, validate_plan
from .favorite_folders import (
    CheckedFolder,
    FolderChange,
    Stale,
    parallel,
    require,
)
from .favorite_hints import FRESH_SECONDS, RecentFavorites, projection
from .favorite_reconcile import (
    VideoReads,
    folder_indexes,
    readback_indexes,
    recover_readback,
    video_outcome,
    video_page,
)
from .library import folder_visibility, invalid_candidate
from .network import Api, Network
from .network.favorites import Rejected, Writer


async def _inbox():
    app._grant("favorites")
    app._grant("favorite_proposals")
    # Bind an older login only on explicit proposal. No rotation, no credentials in the queue.
    auth, cookies = await app._access("favorites")
    space = await auth.note_space(allow_lookup=True, expected_ticket=cookies["SESSDATA"])
    return Inbox(app.home(), space)


_HANDOFF_ERRORS = {
    "DESKTOP_UNAVAILABLE": "桌面审批台不可用。请本人运行 suibili desk web，在审批中心打开原单。",
    "WEB_PORT_IN_USE": "本机端口冲突。请本人检查 config.toml 的 [review] port，换用空闲端口并运行 suibili desk web。",
    "REVIEW_CONFIG_ERROR": "无法读取审批配置。请本人检查 config.toml 的 [review] 设置。",
    "WEB_START_FAILED": "管理台启动失败。请本人运行 suibili desk web，检查端口和数据目录。",
    "SESSION_BUSY": "管理台正在启动或停止，请稍后再打开。",
    "WEB_UNAVAILABLE": "本机管理台不可用。请本人运行 suibili desk web 检查，或使用 Windows 桌面审批台。",
}


def handoff(plan):
    if plan["status"] == "pending":
        from .desktop import request_review

        if diagnostics.is_mcp():
            mcp_access.recheck()
        try:
            outcome = request_review(plan["id"], app.home())
            if outcome == "web":
                from .web.host import running_url

                if address := running_url(app.home()):
                    plan["review_url"] = address
                else:
                    outcome = "WEB_UNAVAILABLE"
        except (OSError, ImportError, ValueError, RuntimeError, SuiError):
            # A local launcher failure is not a rejection or a failed enqueue.
            outcome = "WEB_UNAVAILABLE"
        if outcome in ("web", "requested"):
            plan["window"] = outcome
        else:
            code = outcome if outcome in _HANDOFF_ERRORS else "WEB_UNAVAILABLE"
            plan.update(
                window="unavailable",
                window_error=code,
                next_action=_HANDOFF_ERRORS[code]
                + " 原单仍待审，可用 bili_fav_open 按原编号重开，不重投。",
            )
    return plan


@app.public
async def propose(
    changes: list[Change | FolderChange],
    *,
    open_review: bool = True,
    recent: RecentFavorites | None = None,
) -> dict:
    plan = (await _inbox()).submit(changes, recent=recent)
    if open_review:
        try:
            handoff(plan)
        except SuiError:
            # Revoked between commit and handoff: do not launch. The final MCP
            # delivery guard needs the accepted ID to suppress it AND forbid retry.
            plan["window"] = "unavailable"
    diagnostics.proposal_result(plan)
    return plan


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
            rows, more = await video_page(api, source, page)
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


async def inspect(reads, c, check, row):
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
            data = await reads.detail(c.bvid)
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
    folders = await reads.membership(aid, c)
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

    def __init__(
        self, inbox, api, lease, *, enabled=False, confirm=None, request_id=None, guard=None
    ):
        self.inbox = inbox
        self.api = api
        self.lease = lease
        self.enabled = enabled is True
        self.request_id = request_id
        self.confirm = confirm
        self.guard = guard
        self._accepted = False
        self.plan = None
        self.checked = ()
        self.mid = None
        self._cancelled = Event()
        self._pages = {}
        self._hints = {}

    def cancel(self):
        self._cancelled.set()

    def _check(self):
        if self._cancelled.is_set() and not self._accepted:
            raise SuiError("SESSION_BUSY")

    def _authorize(self):
        self._check()
        if diagnostics.is_mcp():
            raise SuiError("ACCESS_DENIED")
        if self._accepted:
            raise SuiError("SESSION_BUSY")
        if self.guard:
            self.guard()

    async def _snapshot(self, api, changes, indexes, last_pages, pages, *, recheck=False):
        videos = {}
        needed = []
        unmapped = {}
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
            # Compact IDs prove membership but not availability. Page numbers
            # remain useful at preflight; prior titles/validity flags do not.
            if hint and 0 <= now - hint[0] < FRESH_SECONDS:
                if idx and (2, hint[1]["id"]) not in idx.members:
                    stale[c] = Stale(c, "来源夹已没有此视频")
                    continue
                if not recheck:
                    videos[key] = hint[1]
                    continue
            if key in self._pages:
                needed.append((c.source, self._pages[key]))
            elif idx and c.action != "cleanup" and c.source in last_pages:
                unmapped.setdefault(c.source, set()).add(c.bvid)

        # Some compact lists contain only numeric IDs. When one pass over
        # the folder costs fewer calls than individual details, share it.
        for fid, bvids in unmapped.items():
            if last_pages[fid] < len(bvids):
                needed.extend((fid, pn) for pn in range(1, last_pages[fid] + 1))

        async def page(key):
            return await video_page(api, *key)

        uncached = (key for key in needed if key not in pages)
        pages.update(await parallel(uncached, page, self._check, width=3))
        for (fid, pn), (rows, _) in pages.items():
            for row in rows:
                require(isinstance(row, dict))
                key = fid, row.get("bvid") or row.get("bv_id")
                videos[key] = row
                if key[1] in unmapped.get(fid, ()):
                    self._pages[key] = pn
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

        reads = VideoReads(api, self.mid, indexes, single=len(self.plan["changes"]) == 1)

        async def read(c):
            if c in stale:
                return stale[c]
            item = await inspect(reads, c, self._check, videos.get((c.source, c.bvid)))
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
        self._authorize()
        key = self.plan["id"] if self.plan else self.request_id
        p = self.inbox.pending(key)
        if not p:
            self.checked = ()
            return {"status": "empty"}
        self.plan = p
        self.checked = ()
        with diagnostics.approval(self.inbox.home, "review_open", p["id"]) as trace:
            result = await self._open(p)
            trace.receipt(result)
            return result

    def _indices(self, selection):
        self._authorize()
        require(self.plan and self.checked and isinstance(selection, list))
        require(all(type(i) is int and 0 <= i < len(self.checked) for i in selection))
        chosen = sorted(set(selection))
        require(len(chosen) == len(selection))
        return chosen

    async def revise(
        self, indices: list[int], *, action: str | None = None, target: int | None = None
    ) -> dict:
        """Only the owner may change the routing of existing video rows."""
        chosen = self._indices(indices)
        self.inbox.assert_current(self.plan)
        require(chosen and (action is not None or target is not None))
        require(action in (None, "move", "copy"))
        require(target is None or (type(target) is int and 0 < target < 2**63))
        edits = list(self.plan["changes"])
        for i in chosen:
            old = edits[i]
            require(old["action"] in ("move", "copy") or (old["action"] == "add" and not action))
            require(target is None or target != old.get("source"))
            edits[i] = dict(old, action=action or old["action"], target=target or old["target"])
        return await self._open(self.plan, edits, chosen)

    async def _open(self, p, edits=None, revised=()):
        self._pages.clear()
        changes = _CHANGES.validate_python(edits if edits is not None else p["changes"])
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
            mid = owner(await self.api.get("profile"))
            if revised and mid != self.mid:
                raise SuiError("SESSION_BUSY")
            self.mid = mid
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
                indexes, last_pages, pages = await folder_indexes(
                    self.api,
                    self.mid,
                    videos,
                    self._check,
                    catalog,
                    single=len(changes) == 1,
                    previews=by_change.values(),
                )
                rows = await self._snapshot(self.api, videos, indexes, last_pages, pages)
                by_change.update(zip(videos, rows, strict=True))
            checked = [by_change[c] for c in changes]
        self._authorize()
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
        for i in revised:
            # An explicit target edit need not drop a checked row. It cannot
            # silently accept a changed resource, source, or unrelated action.
            item = checked[i]
            require(isinstance(item, Checked))
            old = self.checked[i]
            if str(i) in saved and isinstance(old, Checked):
                source = item.change.source
                if (
                    item.identity()[:4] == saved[str(i)][:4]
                    and item.folders.get(source) == old.folders.get(source)
                    and item.change.target != old.change.target
                ):
                    matched[str(i)] = item.identity()
        # Even an otherwise valid move can lose its checkmark (for example,
        # the target has been renamed). Do not restore a larger removal alone.
        for i in _dependents(checked, map(int, saved.keys() - matched.keys())):
            matched.pop(str(i), None)
        # Reopening can forget stale choices; it never selects new ones.
        self.inbox.save(p, matched, reviewed=True, changes=edits)
        self.checked = tuple(checked)
        original = p.get("original", p["changes"])
        return {
            **summary(p),
            "revision": p.get("revision", 0),
            "enabled": self.enabled,
            "interactive": self.request_id is not None,
            "selected": sorted(map(int, matched)),
            "rows": [
                dict(item.display(), original=original[i].copy())
                for i, item in enumerate(self.checked)
            ],
        }

    def save_selection(self, selection):
        chosen = self._indices(selection)
        require(not any(isinstance(self.checked[i], Stale) for i in chosen))
        self.inbox.save(self.plan, {str(i): self.checked[i].identity() for i in chosen})
        return chosen

    def reject(self):
        self._authorize()
        require(self.plan is not None)
        return self.inbox.advance(self.plan, "pending", "rejected")

    async def reconcile(self, proposal_id: str) -> dict:
        """Owner-initiated recovery. The writer and native confirmation are not involved."""
        self._authorize()
        inbox = self.inbox
        with inbox.execution():
            p = inbox.unresolved(proposal_id)
            if p:
                await self._verify_unresolved(inbox, p)
            receipt = inbox.status(proposal_id)
        self._authorize()
        return receipt

    async def _verify_unresolved(self, inbox, plan):
        results = plan["results"].copy()
        changes = _CHANGES.validate_python(plan["changes"])

        def save_verified():
            # Persist only verified transitions in the original account and
            # confirmation revision. Expiry revokes delivery, not this evidence.
            if results != plan["results"]:
                inbox.record_readback(plan, results)
                plan["results"] = results.copy()

        def checkpoint():
            save_verified()
            self._authorize()

        try:
            async with self.api.pool():
                require(owner(await self.api.get("profile")) == plan["mid"])
                await recover_readback(self.api, plan, changes, results, checkpoint)
        except asyncio.CancelledError:
            # A cancelled gather may skip the usual end-of-wave checkpoint.
            save_verified()
            raise

    async def execute(self, selection, *, accepted: Callable[[dict], None] | None = None):
        if diagnostics.is_mcp() or not self.confirm:
            raise SuiError("ACCESS_DENIED")
        delivery_error = None

        def notify(receipt):
            nonlocal delivery_error
            # A broken browser response channel cannot cancel an accepted write.
            try:
                accepted(receipt)
            except Exception as exc:
                delivery_error = exc

        with diagnostics.approval(
            self.inbox.home, "review_execute", (self.plan or {}).get("id", "")
        ) as trace:
            with self.inbox.execution():
                try:
                    result = await self._execute(selection, notify if accepted else None)
                finally:
                    self._accepted = False
            trace.receipt(result)
        if delivery_error:
            raise delivery_error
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
            indexes, last_pages, pages = await folder_indexes(
                api, self.mid, changes, self._check, catalog, single=len(self.checked) == 1
            )
            fresh = await self._snapshot(api, changes, indexes, last_pages, pages, recheck=True)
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
                defer_until_renamed=not videos,
            )
            stale.update(i for i in folders if self.checked[i].change.source in changed)
        # Comparison only: a post-write decision always requires a fresh read.
        baseline = {fid: idx.members for fid, idx in indexes.items() if idx}
        return stale.union(_dependents(self.checked, stale)), baseline

    async def _execute(self, selection, accepted):
        if not self.enabled and not (self.plan and self.request_id == self.plan["id"]):
            raise SuiError("ACCESS_DENIED")
        require(selection)
        chosen = self.save_selection(selection)
        expected = self.plan.copy()
        if self.confirm([self.checked[i] for i in chosen]) is not True:
            return self.inbox.status(self.plan["id"])
        self._authorize()
        results = ["stale" if isinstance(item, Stale) else "skipped" for item in self.checked]
        for i in chosen:
            results[i] = "not_sent"
        receipt = self.inbox.advance(expected, "pending", "running", results, mid=self.mid)
        self._accepted = True
        final = "applied"
        error = None
        try:
            with self.lease(self.inbox.space) as (api, post):
                if accepted is not None:
                    accepted(receipt)
                    await asyncio.sleep(0)
                async with api.pool():
                    excluded, baseline = await self._preflight(api, chosen)
                    for i in excluded.intersection(chosen):
                        results[i] = "stale"
                    eligible = [i for i in chosen if i not in excluded]
                    await self._apply(api, post, eligible, results, baseline)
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
            if error in PREFLIGHT_RETRY and all(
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

    async def _apply(self, api, post, chosen, results, baseline):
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
        incoming, outgoing = {}, {}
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
            if not await self._write(api, post, group, results, items, before=baseline):
                return
            for item in items:
                c = item.change
                if c.action in ("move", "remove", "cleanup"):
                    delta[c.source] = delta.get(c.source, 0) - 1
                    removed.setdefault(c.source, set()).add(item.aid)
                    if c.source in baseline:
                        baseline[c.source].discard((2, item.aid))
                    if item.cover_key:
                        outgoing.setdefault(c.source, set()).add(item.cover_key)
                if c.target is not None:
                    delta[c.target] = delta.get(c.target, 0) + 1
                    if c.target in baseline:
                        baseline[c.target].add((2, item.aid))
                    if item.cover_key:
                        incoming.setdefault(c.target, set()).add(item.cover_key)

        def after_moves(i):
            item = self.checked[i]
            fid = item.change.source
            folder = replace(item.folder, count=item.folder.count + delta.get(fid, 0))
            gone = removed.get(fid, set())
            members = tuple(m for m in item.members if m.kind != 2 or m.rid not in gone)
            return replace(
                item,
                folder=folder,
                members=members,
                incoming=frozenset(incoming.get(fid, ())),
                outgoing=frozenset(outgoing.get(fid, ())),
            )

        for i in renames:
            if not await self._write(api, post, [i], results, [after_moves(i)]):
                return
        if deletes:
            items = [after_moves(i) for i in deletes]
            if groups or renames:
                diagnostics.begin_group()
                changed = await favorite_folders.verify_selection(api, self.mid, items, self._check)
                # With only independent folder edits this is the first member
                # check. Report the same stale rows as a deletion-only plan.
                if not groups:
                    for i in deletes:
                        if self.checked[i].change.source in changed:
                            results[i] = "stale"
                deletes = [i for i in deletes if self.checked[i].change.source not in changed]
                items = [item for item in items if item.change.source not in changed]
            if deletes:
                await self._write(api, post, deletes, results, items)

    async def _write(self, api, post, group, results, items, *, before=None) -> bool:
        """Persist the receipt, then say whether the next independent write may start."""
        diagnostics.begin_group()
        c = items[0].change
        folders = isinstance(items[0], CheckedFolder)
        form = None
        if folders and c.action == "rename_folder":
            self._check()
            fresh = await favorite_folders.prepare_rename(api, self.mid, items[0])
            if fresh is None:
                results[group[0]] = "stale"
                return True
            items = [fresh]
            form = {str(group[0]): fresh.identity()}
        self._check()
        for i in group:
            results[i] = "uncertain"
        self.inbox.advance(self.plan, "running", "running", results, form=form)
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
            if isinstance(exc, Rejected) or exc.code not in {
                "BAD_RESPONSE",
                "NETWORK_TIMEOUT",
                "NETWORK_ERROR",
                "HTTP_ERROR",
            }:
                raise
            # The server may already have committed. Reconcile via GET, never replay a POST.
            lost_ack = exc

        self._check()
        if folders:
            if c.action == "rename_folder":
                outcome = await favorite_folders.read_rename(api, self.mid, items[0])
                verified = [outcome == "applied"]
                # Names are unique and no folder can be both renamed and deleted.
                # An acknowledged edit still showing the intact old form is local
                # to this row. A conflicting form or a lost reply is not.
                proceed = outcome != "conflict"
            else:
                verified = await favorite_folders.read_deletions(api, self.mid, items)
                proceed = all(verified)
            for i, ok in zip(group, verified, strict=True):
                if ok:
                    results[i] = "applied"
            if lost_ack and not all(verified):
                raise lost_ack
            self.inbox.advance(self.plan, "running", "running", results)
            return proceed
        # Each POST must be confirmed before sending the next one. When
        # that POST has just one resource, one direct read covers both
        # folders and their metadata, which /ids alone does not include.
        single = len(items) == 1
        indexes = {}
        if not single:
            indexes = await readback_indexes(api, self.mid, items, self._check, before)
        reads = VideoReads(api, self.mid, indexes, single=single)

        def record(i, actual):
            item = self.checked[i]
            results[i] = video_outcome(c, item.folders, actual)

        # Preserve all already established outcomes even when the first
        # wave of residual lookups fails or is rate-limited.
        residual = []
        for i in group:
            actual = reads.observed(self.checked[i].aid, c)
            if actual is None:
                residual.append(i)
            else:
                record(i, actual)

        async def verify(i):
            record(i, await reads.membership(self.checked[i].aid, c))

        await parallel(residual, verify, self._check)
        if lost_ack and "uncertain" in results:
            raise lost_ack
        self.inbox.advance(self.plan, "running", "running", results)
        return all(results[i] == "applied" for i in group)


async def local_reviewer(enabled, confirm, *, request_id=None):
    """Only the local approval window supplies native consent, never an MCP tool."""
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    auth = app.session()
    cookies = await auth.cookies(refresh=False)
    if not cookies:
        raise SuiError("LOGIN_REQUIRED")
    space = await auth.note_space(expected_ticket=cookies["SESSDATA"])
    home = app.home()
    store = Store(home)
    state = store.load()
    if state.expired or state.note_space != space or state.ticket != cookies["SESSDATA"]:
        raise SuiError("SESSION_BUSY")
    session_id = state.session_id

    def guard():
        current = store.load()
        if current.expired:
            raise SuiError("SESSION_EXPIRED")
        if (
            current.note_space != space
            or current.session_id != session_id
            or (session_id is None and current.ticket != cookies["SESSDATA"])
        ):
            raise SuiError("SESSION_BUSY")

    @contextmanager
    def lease(expected):
        with auth.favorite_lease(expected, session_id=session_id) as current:
            if session_id is None:
                # Legacy readers have no epoch to pass into favorite_lease.
                # Recheck both the missing epoch and ticket now the lock is held.
                guard()
            network = Network()
            # The lease retires rejected credentials under the lock already
            # held across preflight, mutation and readback. Never take it twice.
            yield Api(network, current), Writer(network, current)

    return Reviewer(
        Inbox(home, space),
        Api(Network(), cookies, on_expired=auth.expire_if_current),
        lease,
        enabled=enabled,
        confirm=confirm,
        request_id=request_id,
        guard=guard,
    )
