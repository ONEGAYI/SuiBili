"""Per-login, in-memory projections for searches of personal feeds."""

from collections import OrderedDict
from collections.abc import Container
from copy import deepcopy
from dataclasses import dataclass, field
from time import monotonic

from suibili import library
from suibili.contracts import ReadingApi, SuiError

from .native import avatar
from .pages import natural, text
from .search_types import Batch, Query


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _tags(row: dict) -> list[str] | None:
    raw = row.get("tags")
    values = raw if isinstance(raw, list) else text(row.get("tag"), 2048).split(",")
    return [tag for value in values if (tag := text(value, 128))] or None


def _video(scope: str, row: dict) -> dict:
    match = {"scope": scope, "match_mode": "local", "hit_fields": []}
    stats = _mapping(row.get("stat"))
    published = row.get("pubdate")
    description = row.get("desc", row.get("description"))
    category = row.get("tname")
    if scope == "history":
        card = library.history_item(row)
        for name in ("cid", "page", "part_title", "view_at", "progress_sec", "finished"):
            match[name] = card.pop(name)
        match["url"] = card["url"]
        aid = row["history"].get("oid")
        author = row.get("author_mid")
        face = row.get("author_face")
        category = category or row.get("tag_name")
    elif scope == "favorites":
        card = library.video_item(row)
        owner = _mapping(row.get("upper"))
        card["uploader"] = text(owner.get("name"), 80)
        aid = row.get("id")
        author = owner.get("mid")
        face = owner.get("face")
        published = row.get("pubtime")
        match["favorited_at"] = natural(row.get("fav_time")) or None
        description = row.get("intro")
        stats = _mapping(row.get("cnt_info"))
    else:
        card = library.video_item(row)
        aid = row.get("aid")
        owner = _mapping(row.get("owner"))
        author = owner.get("mid")
        face = owner.get("face")
    flags = {
        key: value
        for key in ("is_pay", "is_charge_video", "is_union_video")
        if (value := natural(row.get(key))) is not None
    }
    return {
        **card,
        "aid": natural(aid) or None,
        "uploader_id": natural(author) or None,
        "published_at": natural(published) or None,
        "category_id": natural(row.get("tid")) or None,
        "category_name": text(category, 80) or None,
        "views": natural(stats.get("view", stats.get("play"))),
        "likes": natural(stats.get("like")),
        "favorite_count": natural(stats.get("favorite", stats.get("collect"))),
        "comment_count": natural(stats.get("reply")),
        "danmaku": natural(stats.get("danmaku")),
        "description": text(description, 4096) or None,
        "tags": _tags(row),
        "uploader_avatar": avatar(face),
        "flags": flags or None,
        "match": match,
    }


@dataclass(frozen=True)
class _HistoryPosition:
    cursor: str | None = None
    # Cycle detection must still see the same upstream cursor as the same position.
    empty_pages: int = field(default=0, compare=False)


@dataclass(frozen=True)
class _Folder:
    title: str
    count: int | None


@dataclass
class _CachedPage:
    batch: Batch
    listing: library.CollectionListing | None = None
    revision: int = 0


def _membership_changed(old: Batch, new: Batch) -> bool:
    # List and search may read different window sizes at the same raw offset.
    # Compare their common prefix, not live stats or other presentation data.
    for left, right in zip(old.items, new.items, strict=False):
        if (left["bvid"], left["aid"]) != (right["bvid"], right["aid"]):
            return True
    if len(old.items) == len(new.items):
        return False
    shorter = old if len(old.items) < len(new.items) else new
    return shorter.next_position is None or old.next_position == new.next_position


class LibraryCache:
    """Owned by one authenticated account in one MCP session."""

    def __init__(self):
        self._pages: OrderedDict[tuple, _CachedPage] = OrderedDict()
        self._public: dict[int, _Folder] | None = None
        self._directory_time = 0.0
        self.revision = 0

    def _prune_favorites(self, keep: Container[int]) -> None:
        for scope, key in list(self._pages):
            if scope == "favorites" and key[0] not in keep:
                del self._pages[scope, key]

    def invalidate_favorites(self) -> None:
        """Drop both the directory and its pages after an approved library change."""
        self._prune_favorites(())
        self._public = None
        self.revision += 1

    def discard(self, scope: str) -> None:
        if scope == "favorites":
            self.invalidate_favorites()
        else:
            for key in list(self._pages):
                if key[0] == scope:
                    del self._pages[key]

    def remember_directory(self, mid: int, rows: list[dict]) -> None:
        # Missing flags, a different owner or duplicate IDs cannot prove visibility.
        public = {}
        seen = set()
        for row in rows:
            key = row.get("id")
            if type(key) is not int or not 0 < key < 2**63:
                continue
            if key in seen:
                public.pop(key, None)
                continue
            seen.add(key)
            owner = row.get("mid", mid)
            if type(owner) is not int or owner != mid:
                continue
            if library.folder_visibility(row.get("attr")) == "public":
                public[key] = _Folder(text(row.get("title"), 256), natural(row.get("media_count")))
        old = self._public
        if old is not None and list(public.items()) != list(old.items()):
            self.revision += 1
        self._prune_favorites({k for k in public if old is None or public[k] == old.get(k)})
        self._public = public
        self._directory_time = monotonic()

    async def folders(self, api: ReadingApi, *, first: bool) -> dict[int, _Folder]:
        # A traversal uses one directory. A new search can reuse a recent list read.
        if self._public is None or (first and monotonic() - self._directory_time >= 60):
            self.remember_directory(*await library.folder_index(api))
        return self._public

    def remember_folder(
        self,
        target: int,
        start: int,
        rows: list[dict],
        following: int | None,
        info: object,
        *,
        listing: library.CollectionListing | None = None,
    ) -> Batch | None:
        # A page may contradict a previously public directory (e.g. visibility changed).
        if info is not None and (
            not isinstance(info, dict)
            or type(info.get("id", target)) is not int
            or info.get("id", target) != target
            or ("attr" in info and library.folder_visibility(info["attr"]) != "public")
        ):
            if self._public is not None and target in self._public:
                del self._public[target]
                self.revision += 1
            self._prune_favorites(self._public or ())
            return None
        if self._public is not None and target not in self._public:
            return None
        videos = [r for r in rows if r.get("type", 2) == 2]
        # Only a truly empty raw page counts toward the broken has_more guard.
        next_slot = (following, not rows) if following is not None else None
        previous = self.find("favorites", (target, start))
        page = self.remember("favorites", videos, (target, start), next_slot)
        if previous is not None and _membership_changed(previous, page):
            self.revision += 1
            for scope, key in list(self._pages):
                if scope == "favorites" and key[0] == target and key[1] > start:
                    del self._pages[scope, key]
        if listing is not None:
            stored = self._pages["favorites", (target, start)]
            stored.listing = listing
            stored.revision = self.revision
        return page

    def remember(self, scope: str, rows: list[dict], position=None, following=None) -> Batch:
        batch = Batch([_video(scope, row) for row in rows], following)
        batch.fetched = monotonic()
        key = scope, position
        self._pages[key] = _CachedPage(batch)
        self._pages.move_to_end(key)
        if len(self._pages) > 256:
            self._pages.popitem(last=False)
        return batch

    def _get(self, scope: str, position) -> _CachedPage | None:
        key = scope, position
        entry = self._pages.get(key)
        if entry is not None and monotonic() - entry.batch.fetched < 300:
            self._pages.move_to_end(key)
            return entry
        return None

    def find(self, scope: str, position=None) -> Batch | None:
        entry = self._get(scope, position)
        return entry.batch if entry else None

    def listing(
        self, target: int, start: int, size: int, *, with_hints: bool
    ) -> tuple[library.CollectionListing, float] | None:
        entry = self._get("favorites", (target, start))
        if entry is None or entry.revision != self.revision or entry.listing is None:
            return None
        listing = entry.listing
        if listing.size == size and (listing.hints is not None) == with_hints:
            return listing, entry.batch.fetched
        return None


async def _favorites(api: ReadingApi, q: Query, position, cache: LibraryCache, remember) -> Batch:
    public = await cache.folders(api, first=position is None)
    if any(fid not in public for fid in q.folder_ids):
        raise SuiError("ACCESS_DENIED")
    folders = q.folder_ids or tuple(public)
    if not folders:
        return Batch([])
    target, start, empty_pages = position or (folders[0], 0, 0)
    if target not in folders:
        raise SuiError("ACCESS_DENIED")
    key = target, start
    page = cache.find("favorites", key)
    if page is None:
        size, number = library.collection_window(start)
        rows, following, info = await library.collection_page(api, target, size, number)
        page = cache.remember_folder(target, start, rows, following, info)
        if page is None:
            raise SuiError("ACCESS_DENIED")
        # Only a verified, newly read upstream page can refresh display hints.
        # Its raw offset, not the number of matching videos, determines the desk page.
        if remember is not None and rows:
            remember(target, rows, start)

    # The page cache belongs to one folder, not to one query's folder ordering.
    result = deepcopy(page)
    for item in result.items:
        item["match"].update(media_id=target, folder_title=public[target].title)
    if result.next_position is not None:
        following, empty = result.next_position
        empty_pages = library.count_empty_pages(empty_pages, empty=empty)
        result.next_position = target, following, empty_pages
    else:
        index = folders.index(target)
        if index + 1 < len(folders):
            result.next_position = folders[index + 1], 0, 0
    return result


async def fetch(
    api: ReadingApi, q: Query, scope: str, position, cache: LibraryCache, *, remember=None
) -> Batch:
    if not api.authenticated:
        raise SuiError("LOGIN_REQUIRED")
    if scope == "history":
        current = position or _HistoryPosition()
        page = cache.find(scope, current.cursor)
        if page is None:
            rows, following = await library.history_page(api, 30, current.cursor)
            page = cache.remember(scope, rows, current.cursor, following)
        result = deepcopy(page)
        if result.next_position is not None:
            count = library.count_empty_pages(current.empty_pages, empty=not result.items)
            result.next_position = _HistoryPosition(result.next_position, count)
        return result
    if scope == "toview":
        page = cache.find(scope)
        if page is None:
            page = cache.remember(scope, await library.watch_later(api))
        return deepcopy(page)
    if scope == "favorites":
        return await _favorites(api, q, position, cache, remember)
    raise SuiError("INVALID_REQUEST")
