"""Folder proposals. The approval window owns all metadata and member snapshots."""

import asyncio
import unicodedata
from dataclasses import dataclass, replace
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from . import diagnostics
from .contracts import SuiError
from .cover_links import cover_key
from .library import folder_visibility, invalid_candidate

FolderId = Annotated[int, Field(gt=0, lt=2**63, strict=True)]


def _visible(value: str) -> str:
    if not value.strip() or any(
        unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in value
    ):
        raise ValueError("必须为单行可见文字")
    return value


Reason = Annotated[str, Field(min_length=1, max_length=80), AfterValidator(_visible)]


class FolderChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    action: Literal["rename_folder", "delete_folder"]
    source: FolderId
    reason: Reason
    new_title: str | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.action == "rename_folder") != (self.new_title is not None):
            raise ValueError("仅改名时填写新名称")
        if self.new_title is not None:
            name = _visible(self.new_title)
            if name != name.strip() or len(name.encode("utf-16-le")) > 40:
                raise ValueError("新名称首尾不留空格且不超过 20 个字符")
        return self


def require(condition, diagnostic: str | None = None):
    if not condition:
        if diagnostic:
            diagnostics.reconcile(diagnostic)
        raise SuiError("INVALID_REQUEST")


@dataclass(frozen=True)
class Stale:
    """A specific inapplicable proposal, never a catch-all for failed network reads."""

    change: BaseModel
    message: str
    original: object | None = None

    def display(self):
        if self.original is not None:
            return dict(self.original.display(), stale=self.message)

        def place(fid):
            if fid is not None:
                return dict(id=str(fid), name=f"收藏夹 {fid}", visibility="未核实")

        c = self.change
        row = dict(action=c.action, source=place(c.source), reason=c.reason, stale=self.message)
        if isinstance(c, FolderChange):
            return dict(row, newTitle=c.new_title, count=None, invalidCount=0, unlistedCount=0)
        return dict(
            row, bvid=c.bvid, title=c.bvid, uploader="", target=place(c.target), invalid=None
        )


def folder_records(raw, mid, wanted, *, renames=()):
    records = {}
    require(isinstance(raw.get("list"), list))
    for row in raw["list"]:
        require(isinstance(row, dict) and type(row.get("id")) is int)
        folder = row["id"]
        if folder not in wanted:
            continue
        rename = folder in renames
        require(folder not in records)
        require(
            type(row.get("mid")) is int and row["mid"] == mid, "rename_owner" if rename else None
        )
        require(
            isinstance(row.get("title"), str) and row["title"].strip(),
            "rename_title" if rename else None,
        )
        require(folder_visibility(row.get("attr")) is not None, "rename_attr" if rename else None)
        records[folder] = row
    return records


async def parallel(keys, read, check, *, width=6):
    """Short read waves, preserving proposal order even if responses arrive out of order."""
    keys = list(dict.fromkeys(keys))
    result = {}
    for start in range(0, len(keys), width):
        check()
        group = keys[start : start + width]
        values = await asyncio.gather(*(read(k) for k in group), return_exceptions=True)
        check()
        # A concurrent throttle also stops this wave, but must not mask a
        # confirmed rejection that the account lease needs to persist.
        for value in values:
            if isinstance(value, SuiError) and value.code == "SESSION_EXPIRED":
                raise value
        for value in values:
            if isinstance(value, SuiError) and value.code in {
                "RATE_LIMITED",
                "LOGIN_REQUIRED",
                "ACCESS_DENIED",
            }:
                raise value
        for key, value in zip(group, values, strict=True):
            if isinstance(value, BaseException):
                raise value
            result[key] = value
    return result


@dataclass(frozen=True)
class Member:
    kind: int
    rid: int
    bvid: str
    title: str
    uploader: str
    invalid: bool
    unlisted: bool
    cover_key: str | None
    duration: int | None

    @property
    def key(self):
        return self.kind, self.rid

    @property
    def image_id(self):
        return f"{self.kind}:{self.rid}"

    @property
    def label(self):
        if self.kind == 2:
            return self.bvid or f"av{self.rid}"
        return f"资源类型 {self.kind} · ID {self.rid}"


@dataclass(frozen=True)
class Folder:
    title: str
    attr: int
    count: int
    intro: str = ""
    cover: str = ""
    cover_type: int | None = None


@dataclass(frozen=True)
class CheckedFolder:
    change: FolderChange
    folder: Folder
    members: tuple[Member, ...] = ()
    # Archive cover keys of memberships verified in this execution, never draft inputs.
    incoming: frozenset[str] = frozenset()
    outgoing: frozenset[str] = frozenset()

    def identity(self):
        # Order, image links and durations do not change which resources get removed.
        f = self.folder
        return [
            f.title,
            f.attr,
            f.count,
            f.intro,
            f.cover,
            f.cover_type,
            sorted(m.image_id for m in self.members),
        ]

    def display(self):
        f = self.folder
        return dict(
            action=self.change.action,
            source=dict(
                name=f.title,
                visibility="私密" if f.attr & 1 else "公开",
                id=str(self.change.source),
            ),
            reason=self.change.reason,
            newTitle=self.change.new_title,
            count=f.count,
            invalidCount=sum(m.invalid for m in self.members),
            unlistedCount=sum(m.unlisted for m in self.members),
        )


def _folder(row):
    count = row.get("media_count")
    require(type(count) is int and 0 <= count <= 100_000)
    # attr bit 0 is privacy; bit 1 distinguishes ordinary folders from the default.
    require(row["attr"] & 2 and not row.get("is_kid_playlist"))
    return Folder(row["title"], row["attr"], count)


def _form_fields(row):
    fields = {key: row[key] for key in ("intro", "cover") if isinstance(row.get(key), str)}
    kind = row.get("cover_type")
    if type(kind) is int and kind >= 0:
        fields["cover_type"] = kind
    return fields


def _edit_form(row, *, preview=False) -> Folder | None:
    fields = _form_fields(row)
    if preview:
        # Sparse directory rows must be completed from the detail endpoint, not defaults.
        if len(fields) < 3:
            return None
    else:
        require("intro" in fields, "rename_intro")
        require("cover" in fields, "rename_cover")
        require(row.get("cover_type") is None or "cover_type" in fields, "rename_type")
    return replace(_folder(row), **fields)


async def _catalog(api, mid, changes, check, catalog=None, *, preview=False):
    check()
    raw = catalog if catalog is not None else await api.get("folders", up_mid=mid)
    check()
    records = folder_records(
        raw, mid, {c.source for c in changes}, renames={c.source for c in changes if c.new_title}
    )
    taken = {r["title"].strip().casefold() for r in raw["list"] if isinstance(r.get("title"), str)}
    result = {}
    for c in changes:
        row = records.get(c.source)
        if row is None:
            if c.new_title:
                diagnostics.reconcile("rename_missing")
            value = Stale(c, "未找到这个收藏夹")
        elif not row["attr"] & 2 or row.get("is_kid_playlist"):
            if c.new_title:
                diagnostics.reconcile("rename_attr")
            value = Stale(c, "默认收藏夹或宝贝片单不能这样修改")
        elif c.new_title and c.new_title.casefold() in taken:
            diagnostics.reconcile("rename_title")
            message = "已是这个名称" if c.new_title == row["title"] else "新名称已被占用"
            value = Stale(c, message, CheckedFolder(c, _folder(row)))
        elif preview and c.new_title and (form := _edit_form(row, preview=True)):
            value = CheckedFolder(c, form)
        else:
            value = _folder(row)
        result[c.source] = value
    return result, records


async def _detail(api, mid, fid):
    info = await api.get("folder_info", media_id=fid)
    row = folder_records({"list": [info]}, mid, {fid}, renames={fid}).get(fid)
    if not row:
        diagnostics.reconcile("rename_missing")
        return None
    if not row["attr"] & 2 or row.get("is_kid_playlist"):
        diagnostics.reconcile("rename_attr")
        return None
    return _edit_form(row)


def _key(row):
    require(isinstance(row, dict))
    kind, rid = row.get("type"), row.get("id")
    require(type(kind) is int and type(rid) is int and rid > 0)
    return kind, rid


def _member(row):
    kind, rid = _key(row)
    author = row.get("upper") or row.get("owner") or {}
    title = row.get("title")
    bvid = row.get("bvid") or row.get("bv_id") or ""
    require(isinstance(bvid, str) and isinstance(author, dict))
    require(isinstance(author.get("name") or "", str))
    known = isinstance(title, str) and bool(title.strip())
    return Member(
        kind,
        rid,
        bvid,
        title if known else "平台未返回标题",
        author.get("name") or "",
        invalid_candidate(row),
        not known,
        cover_key(row.get("cover")),
        row.get("duration"),
    )


async def _index(api, fid, count):
    data = await api.get("favorite_ids", media_id=fid, platform="web")
    rows = data["medias"]
    if rows is None:
        return None if count else {}
    require(isinstance(rows, list))
    if len(rows) != count:
        return None
    catalog = {_key(row): row for row in rows}
    require(len(catalog) == count)
    return catalog


def _directory_agrees(item: CheckedFolder, row: dict) -> bool:
    # Compare every field actually reported, even on sparse rows. A lagging
    # detail read must not clear a conflict. Never send this projection to edit.
    observed = replace(
        item.folder,
        title=row["title"],
        attr=row["attr"],
        count=row["media_count"],
        **_form_fields(row),
    )
    return _same_form(item, observed, title=item.folder.title)


async def snapshot(api, mid, changes, check, *, catalog=None, remember=None):
    """Read each page once, without per-video lookups. Only the local window gets the rows."""
    folders, records = await _catalog(api, mid, changes, check, catalog, preview=True)

    async def load(c):
        details = await _detail(api, mid, c.source)
        if details:
            item = CheckedFolder(c, details)
            if _directory_agrees(item, records[c.source]):
                return item
        return Stale(c, "收藏夹资料已变化，请重新核对")

    available = [c for c in changes if isinstance(folders[c.source], Folder)]
    checked = {c: folders[c.source] for c in changes if not isinstance(folders[c.source], Folder)}
    checked.update(await parallel([c for c in available if c.new_title], load, check))
    deletions = {c.source: c for c in available if c.action == "delete_folder"}

    # Schedule pages across all folders through one bounded reader.
    async def page(key):
        fid, pn = key
        data = await api.get("favorites", media_id=fid, ps=20, pn=pn, platform="web")
        rows = data["medias"]
        if rows is None:
            rows = []
        require(isinstance(rows, list) and len(rows) <= 20)
        if pn * 20 >= folders[fid].count and data.get("has_more", False) is not False:
            return None
        members = tuple(_member(row) for row in rows)
        if remember:
            remember(fid, pn, rows)
        return members

    pages = await parallel(
        ((fid, pn) for fid in deletions for pn in range(1, (folders[fid].count + 19) // 20 + 1)),
        page,
        check,
        width=3,
    )
    members = {fid: [] for fid in deletions}
    for (fid, _), rows in pages.items():
        if rows is None:
            checked[deletions[fid]] = Stale(deletions[fid], "夹内收藏已变化，无法核齐清单")
        else:
            members[fid].extend(rows)
    for fid, items in members.items():
        c = deletions[fid]
        if c in checked:
            continue
        known = {m.key: m for m in items}
        count = folders[fid].count
        require(len(items) == len(known))
        if len(items) > count:
            checked[c] = Stale(c, "夹内收藏已变化，无法核齐清单")
            continue
        if len(items) < count:
            # The list sometimes omits unavailable items. Only actual resource IDs
            # can fill the gap; never guess what a directory counter stands for.
            check()
            catalog = await _index(api, fid, count)
            if catalog is None or not known.keys() <= catalog.keys():
                checked[c] = Stale(c, "夹内收藏已变化，无法核齐清单")
                continue
            items = [known.get(k) or _member(raw) for k, raw in catalog.items()]
        checked[c] = CheckedFolder(c, folders[fid], tuple(items))
    return tuple(checked[c] for c in changes)


async def verify_selection(
    api, mid, selection, check, *, catalog=None, known_members=None, defer_until_renamed=False
):
    """Confirm the selected scope, including same-sized replacements, just before writing."""
    current, records = await _catalog(api, mid, [i.change for i in selection], check, catalog)
    stale = set()
    for item in selection:
        f = item.folder
        row = current[item.change.source]
        if item.change.action == "rename_folder":
            changed = not isinstance(row, Folder) or not _directory_agrees(
                item, records[item.change.source]
            )
        else:
            changed = row != Folder(f.title, f.attr, f.count)
        if changed:
            stale.add(item.change.source)
    # A folder-only plan edits independent names before checking the exact
    # deletion set. If every rename is stale, this is already the final check.
    if defer_until_renamed and any(
        i.change.new_title and i.change.source not in stale for i in selection
    ):
        return stale
    deletions = [
        item
        for item in selection
        if item.change.action == "delete_folder" and item.change.source not in stale
    ]
    if deletions:

        async def index(fid):
            if known_members is not None and fid in known_members:
                return known_members[fid]
            rows = await _index(api, fid, current[fid].count)
            return set(rows) if rows is not None else None

        indexes = await parallel([item.change.source for item in deletions], index, check)
        for item in deletions:
            if indexes[item.change.source] != {m.key for m in item.members}:
                stale.add(item.change.source)
    return stale


def _archive_file(key: str | None) -> str | None:
    # Compare validated archive keys by object, not by the serving CDN host.
    return key.partition("/")[2] if key else None


def _same_form(item: CheckedFolder, current: Folder, *, title: str) -> bool:
    expected = item.folder
    # Directory and detail counters may advance independently of the edit form.
    if current.count != expected.count:
        diagnostics.reconcile("rename_count")
    if current.title != title:
        diagnostics.reconcile("rename_title")
        return False
    if current.attr != expected.attr:
        diagnostics.reconcile("rename_attr")
        return False
    if expected.intro != current.intro:
        diagnostics.reconcile("rename_intro")
        return False
    if expected.cover_type != current.cover_type:
        diagnostics.reconcile("rename_type")
        return False
    if expected.cover == current.cover:
        return True
    diagnostics.reconcile("rename_cover")
    # Don't guess which cover_type values mean "automatic". Only a canonical
    # video cover can follow a known member; uploads and lost images must stop.
    before = _archive_file(cover_key(expected.cover))
    after = _archive_file(cover_key(current.cover))
    if not after or (expected.cover and not before):
        return False
    return (
        before == after
        or any(_archive_file(key) == after for key in item.incoming)
        or any(_archive_file(key) == before for key in item.outgoing)
    )


async def prepare_rename(api, mid, item: CheckedFolder) -> CheckedFolder | None:
    """Read the actual edit form after any video moves. Count is not an edit field."""
    current = await _detail(api, mid, item.change.source)
    if current is None or not _same_form(item, current, title=item.folder.title):
        return None
    return replace(item, folder=current)


def _rename_matches(item: CheckedFolder, current: Folder) -> bool:
    """Verify the edited fields, not flags recomputed by folder/edit."""
    expected = item.folder
    # Before editing we compare the full snapshot. On readback the ordinary
    # folder and privacy bits must survive; the web form cannot set the rest.
    if current.attr != expected.attr and current.attr & 3 == expected.attr & 3:
        diagnostics.reconcile("rename_flags")
        current = replace(current, attr=expected.attr)
        # The same archive image can be reclassified together with the flags.
        # Never excuse a missing image, another upload or a missing type.
        before = _archive_file(cover_key(expected.cover))
        if (
            current.cover_type is not None
            and expected.cover_type is not None
            and before
            and before == _archive_file(cover_key(current.cover))
        ):
            current = replace(current, cover_type=expected.cover_type)
    return _same_form(item, current, title=item.change.new_title)


async def read_rename(api, mid, item: CheckedFolder) -> Literal["applied", "lagging", "conflict"]:
    for attempt in range(2):
        current = await _detail(api, mid, item.change.source)
        if current is None:
            return "conflict"
        if current.title != item.folder.title:
            return "applied" if _rename_matches(item, current) else "conflict"
        if not _same_form(item, current, title=item.folder.title):
            return "conflict"
        if attempt == 0:
            # Only the unchanged old form suggests a lagging replica. Never repeat the edit.
            diagnostics.reconcile("rename_lag")
            await asyncio.sleep(0.2)
    return "lagging"


async def read_deletions(api, mid, items):
    raw = await api.get("folders", up_mid=mid)
    rows = raw.get("list")
    # Absence from a partial or malformed directory is not a successful deletion.
    if (
        not isinstance(rows, list)
        or not rows
        or type(raw.get("count")) is not int
        or len(rows) != raw["count"]
    ):
        raise SuiError("BAD_RESPONSE")
    ids = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not int
            or row.get("mid") != mid
            or row["id"] in ids
        ):
            raise SuiError("BAD_RESPONSE")
        ids.add(row["id"])
    return [item.change.source not in ids for item in items]
