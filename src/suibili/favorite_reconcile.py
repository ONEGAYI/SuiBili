"""Fresh, phase-local membership evidence for the local favorites reviewer."""

import asyncio
from dataclasses import dataclass, field

from . import diagnostics
from .contracts import SuiError
from .favorite_folders import (
    CheckedFolder,
    Folder,
    FolderChange,
    folder_records,
    parallel,
    read_deletions,
    read_rename,
    require,
)


@dataclass
class FolderIndex:
    name: str
    attr: int
    members: set[tuple[int, int]]
    pages: dict[str, int]
    video_ids: dict[str, int]
    disputed: set[tuple[int, int]] = field(default_factory=set)


@dataclass
class _Effect:
    """What changed in one folder. This is a comparison target, never a read result."""

    keys: set[tuple[int, int]]
    present: bool
    projected: set[tuple[int, int]] | None
    identity: tuple[str, int]

    def conflicts(self, index):
        return self.keys - index.members if self.present else self.keys & index.members

    def matches(self, index):
        if self.projected is not None:
            return index.members == self.projected
        # A direct preflight lookup certified only its own resource.
        return not self.conflicts(index)


def _index(record, rows, effect):
    count = record.get("media_count")
    # The caller has checked for the key: null is the platform's empty
    # list representation, not a missing response. It still needs a count.
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        return None, "index_missing"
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
    if type(count) is not int or count < 0 or len(seen) != len(rows):
        return None, "index_incomplete"
    index = FolderIndex(record["title"], record["attr"], seen, pages, video_ids)
    # A lagging count does not negate positive evidence for every requested
    # member. Missing IDs, even from an otherwise expected set, need proof.
    if len(seen) != count and not (effect and effect.present and seen == effect.projected):
        return index, "index_incomplete"
    if effect:
        index.disputed = effect.conflicts(index)
    if index.disputed:
        return index, "index_conflict"
    return index, None


async def _page(api, source, pn):
    data = await api.get("favorites", media_id=source, pn=pn, ps=20, platform="web")
    rows, more = data.get("medias"), data.get("has_more", False)
    if rows is None and "medias" in data:
        rows = []
    if not isinstance(rows, list) or len(rows) > 20 or type(more) is not bool:
        raise SuiError("BAD_RESPONSE")
    return rows, more, data.get("info")


async def video_page(api, source, pn):
    rows, more, _ = await _page(api, source, pn)
    return rows, more


async def _page_index(api, fid, record, effect, compact, check, pages, limit):
    """An independent enumeration, shared with this phase's display/cleanup scans."""
    rows = []
    details = []
    for pn in range(1, limit + 1):
        check()
        page, more, info = await _page(api, fid, pn)
        pages[fid, pn] = page, more
        if info is not None:
            details.append(info)
        rows.extend(page)
        if not more:
            full, reason = _index(record, rows, effect)
            if not full:
                return None
            # The list may hide the same resource omitted by a truncated
            # index. Their agreement (even on an empty set) cannot establish
            # absence while the directory still reports missing members.
            if reason == "index_incomplete":
                if not effect or not compact or compact.members != full.members:
                    return None
                if not details:
                    check()
                    details.append(await api.get("folder_info", media_id=fid))
            for detail in details:
                current = folder_records({"list": [detail]}, record["mid"], {fid}).get(fid)
                if (
                    not current
                    or (current["title"], current["attr"]) != (full.name, full.attr)
                    or type(current.get("media_count")) is not int
                    or current["media_count"] != len(full.members)
                ):
                    return None
            # A complete enumeration can confirm a genuine partial move.
            full.disputed.clear()
            return full
    return None


def _changed(meta, effects):
    for fid, effect in effects.items():
        if fid not in meta:
            diagnostics.reconcile("index_missing")
            return True
        if (meta[fid]["title"], meta[fid]["attr"]) != effect.identity:
            diagnostics.reconcile("index_conflict")
            return True
    return False


async def _compact_reads(api, meta, needed, check, effects):
    """Refresh only the indexes which could be incomplete or lagging a write."""

    async def fetch(fid):
        try:
            data = await api.get("favorite_ids", media_id=fid, platform="web")
        except SuiError as exc:
            if effects is None or exc.code != "BAD_RESPONSE":
                raise
            return None, "index_missing"
        if "medias" not in data:
            return None, "index_missing"
        return _index(meta[fid], data["medias"], effects[fid] if effects else None)

    reads = await parallel(sorted(needed), fetch, check)
    refresh = []
    for fid, (index, reason) in reads.items():
        if not reason:
            continue
        diagnostics.reconcile(reason)
        if reason == "index_incomplete" and index and effects and effects[fid].matches(index):
            continue  # Check the directory, not the same potentially empty index.
        refresh.append(fid)
    if refresh:
        if effects:
            await asyncio.sleep(0.2)
        diagnostics.reconcile("index_refresh", len(refresh))
        reads.update(await parallel(refresh, fetch, check))
    return reads


def _page_counts(meta):
    return {
        fid: max(1, (count + 19) // 20)
        for fid, record in meta.items()
        if type(count := record.get("media_count")) is int and 0 <= count <= 100_000
    }


async def folder_indexes(
    api, mid, changes, check, catalog=None, *, single=False, previews=(), effects=None
):
    """Batch by folder, including short routes of a larger proposal."""
    folders = {f for c in changes for f in (c.source, c.target) if f is not None}
    if single:
        # A standalone video costs one direct query. Cleanup must also
        # establish that its source still exists before reading a page.
        folders = {c.source for c in changes if c.action == "cleanup"}
        if not folders:
            return {}, {}, {}

    check()
    if catalog is None:
        catalog = await api.get("folders", up_mid=mid)
    meta = folder_records(catalog, mid, folders)
    if effects and _changed(meta, effects):
        # No video-specific request can undo a folder identity change.
        return dict.fromkeys(folders), {}, {}
    # None is a deleted folder, not an empty folder. Missing keys need
    # additional evidence before making any membership decisions.
    indexes = dict.fromkeys(folders - meta.keys())
    if single:
        return indexes, _page_counts(meta), {}
    # A verified deletion preview already enumerated the entire folder in
    # this read phase. It is never reused at consent or after a write.
    for item in previews:
        fid = item.change.source
        if (
            isinstance(item, CheckedFolder)
            and item.change.action == "delete_folder"
            and fid in meta
        ):
            indexes[fid] = FolderIndex(
                item.folder.title,
                item.folder.attr,
                {m.key for m in item.members},
                {},
                {m.bvid: m.rid for m in item.members if m.kind == 2 and m.bvid},
            )

    reads = await _compact_reads(api, meta, meta.keys() - indexes.keys(), check, effects)
    # A truncated source may look exactly like a successful removal. Ask
    # for the current count of all ambiguous folders in one directory read.
    check_counts = [
        fid for fid, (index, reason) in reads.items() if index and reason == "index_incomplete"
    ]
    if check_counts:
        check()
        diagnostics.reconcile("index_refresh", len(check_counts))
        current = folder_records(await api.get("folders", up_mid=mid), mid, folders)
        if effects and _changed(current, effects):
            return dict.fromkeys(folders), {}, {}
        for fid in check_counts:
            row = current.get(fid)
            if not row or (row["title"], row["attr"]) != (meta[fid]["title"], meta[fid]["attr"]):
                raise SuiError("BAD_RESPONSE")
            meta[fid] = row
            count = row.get("media_count")
            index = reads[fid][0]
            if type(count) is int and count == len(index.members):
                if effects:
                    index.disputed = effects[fid].conflicts(index)
                reads[fid] = index, "index_conflict" if index.disputed else None
    last_pages = _page_counts(meta)
    pages = {}
    for fid, (index, reason) in reads.items():
        if reason and fid in last_pages:
            # One isolated mismatch is cheaper to ask for directly. Prefer
            # the page list over making a whole group of individual queries.
            disputed = (
                len(index.disputed)
                if reason == "index_conflict"
                else sum(fid in (c.source, c.target) for c in changes)
            )
            if disputed > 1 and last_pages[fid] <= disputed:
                page_index = await _page_index(
                    api,
                    fid,
                    meta[fid],
                    effects.get(fid) if effects else None,
                    index,
                    check,
                    pages,
                    last_pages[fid],
                )
                if page_index:
                    indexes[fid] = page_index
                    continue
        if reason in {None, "index_conflict"}:
            indexes[fid] = index
    return indexes, last_pages, pages


async def readback_indexes(api, mid, items, check, before):
    """Compare live IDs with preflight plus verified changes, never the POST alone."""
    change = items[0].change
    keys = {(2, item.aid) for item in items}
    effects = {}
    for fid in items[0].folders:
        present = fid == change.target or change.action == "copy"
        prior = before.get(fid)
        projected = None
        if prior is not None:
            projected = prior | keys if present else prior - keys
        effects[fid] = _Effect(keys, present, projected, items[0].folders[fid][:2])
    indexes, _, _ = await folder_indexes(
        api, mid, [r.change for r in items], check, effects=effects
    )
    return indexes


class VideoReads:
    """Share identical requests for one snapshot, including concurrent reads."""

    def __init__(self, api, mid, indexes, *, single):
        self.api = api
        self.mid = mid
        self.indexes = indexes
        self.single = single
        self._details = {}
        self._direct = {}

    async def detail(self, bvid):
        if bvid not in self._details:
            self._details[bvid] = asyncio.create_task(self.api.detail(bvid, include_cover=True))
        return await self._details[bvid]

    def observed(self, aid, change):
        wanted = {change.source, change.target} - {None}
        indexes = self.indexes
        if wanted <= indexes.keys() and not any(
            indexes[fid] and (2, aid) in indexes[fid].disputed for fid in wanted
        ):
            return {
                fid: (indexes[fid].name, indexes[fid].attr, (2, aid) in indexes[fid].members)
                for fid in wanted
                if indexes[fid] is not None
            }

    async def membership(self, aid, change):
        observed = self.observed(aid, change)
        if observed is not None:
            return observed
        wanted = {change.source, change.target} - {None}
        if aid not in self._direct:
            if not self.single:
                diagnostics.reconcile("exact_fallback")
            self._direct[aid] = asyncio.create_task(
                self.api.get("favorite_membership", up_mid=self.mid, rid=aid, type=2)
            )
        records = folder_records(await self._direct[aid], self.mid, wanted)
        for row in records.values():
            flag = row.get("fav_state")
            require(type(flag) is int and flag in (0, 1))
        return {fid: (r["title"], r["attr"], bool(r["fav_state"])) for fid, r in records.items()}


def video_outcome(change, folders, observed):
    """A successful move needs both changed memberships; retaining both is a copy."""
    expected = {
        fid: (title, attr, fid == change.target or change.action == "copy")
        for fid, (title, attr, _) in folders.items()
    }
    if observed == expected:
        return "applied"
    if change.action == "move" and observed == {**expected, change.source: folders[change.source]}:
        return "copied"
    return "uncertain"


async def recover_readback(api, plan, changes, results, checkpoint):
    """Read only unresolved routes against the durable confirmation, never a new proposal."""
    mid = plan["mid"]
    reads = VideoReads(api, mid, {}, single=True)
    deletes = {}
    videos = []
    for i, result in enumerate(results):
        if result != "uncertain":
            continue
        change = changes[i]
        if not isinstance(change, FolderChange):
            videos.append(i)
            continue
        key = str(i)
        identity = plan.get("rename_form", {}).get(key, plan["selection"][key])
        item = CheckedFolder(change, Folder(*identity[:6]))
        if change.action == "delete_folder":
            deletes[i] = item
        else:
            checkpoint()
            if await read_rename(api, mid, item) == "applied":
                results[i] = "applied"
                checkpoint()
    if deletes:
        checkpoint()
        verified = await read_deletions(api, mid, list(deletes.values()))
        for i, ok in zip(deletes, verified, strict=True):
            if ok:
                results[i] = "applied"
        checkpoint()

    async def verify(i):
        identity = plan["selection"][str(i)]
        folders = {fid: (title, attr, flag) for fid, title, attr, flag in identity[4]}
        actual = await reads.membership(identity[0], changes[i])
        results[i] = video_outcome(changes[i], folders, actual)

    # parallel calls this before each wave and after gathering it, including
    # successful siblings of an error, before propagating the first rejection.
    await parallel(videos, verify, checkpoint)
