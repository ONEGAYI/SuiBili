"""Read personal feeds on demand. Only projected rows may be reused in the same login."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .contracts import ReadingApi, SuiError
from .cover_links import cover_key, cover_url, observed
from .favorite_access import current_scope, folder_visibility
from .favorite_hints import Directory, SavedHint

if TYPE_CHECKING:
    from .explore.personal import LibraryCache

_BVID = re.compile(r"BV[A-Za-z0-9]{10}")
_HISTORY_BUSINESS = {"archive", "pgc", "cheese"}
_MAX_ID = 2**63 - 1


def count_empty_pages(previous: int, *, empty: bool) -> int:
    """For nonterminal pages, tolerate hidden entries without spinning indefinitely."""
    count = previous + 1 if empty else 0
    if count >= 8:
        raise SuiError("BAD_RESPONSE")
    return count


def _positive(value: object, maximum: int = _MAX_ID) -> bool:
    return type(value) is int and 0 < value <= maximum


def _number(value: object) -> int | None:
    return value if type(value) is int else None


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _rows(data: dict, key: str) -> list[dict]:
    if key not in data:
        raise SuiError("BAD_RESPONSE")
    rows = data[key]
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) and row for row in rows):
        raise SuiError("BAD_RESPONSE")
    return rows


def _link(bvid: object) -> tuple[str | None, str | None]:
    if not isinstance(bvid, str) or not _BVID.fullmatch(bvid):
        return None, None
    return bvid, f"https://www.bilibili.com/video/{bvid}/"


def history_item(row: dict) -> dict:
    history = row.get("history")
    if not isinstance(history, dict) or not history:
        raise SuiError("BAD_RESPONSE")
    bvid, url = _link(history.get("bvid"))
    page = history.get("page")
    cid = history.get("cid")
    duration = _number(row.get("duration"))
    progress = _number(row.get("progress"))
    if not _positive(page, 999999):
        page = None
    # A bare BV link silently opens P1. Keep the CID for later resolution instead.
    return {
        "bvid": bvid,
        "cid": cid if _positive(cid) else None,
        "page": page,
        "part_title": _text(history.get("part")),
        "url": f"{url}?p={page}" if url and page is not None else None,
        "cover_url": cover_url(row.get("cover")),
        "title": _text(row.get("title")),
        "uploader": _text(row.get("author_name")),
        "duration_sec": duration,
        "progress_sec": progress,
        "finished": (
            None
            if progress is None
            else progress == -1 or (_positive(duration) and progress >= duration)
        ),
        "view_at": _number(row.get("view_at")),
    }


def _history_cursor(value: dict, *, error: str) -> str | None:
    maximum, business, viewed = value.get("max"), value.get("business"), value.get("view_at")
    if maximum == 0 and viewed == 0 and not business:
        return None
    if (
        not _positive(maximum)
        or not _positive(viewed)
        or not isinstance(business, str)
        or business not in _HISTORY_BUSINESS
    ):
        raise SuiError(error)
    return f"history:{business}:{maximum}:{viewed}"


async def history_page(
    api: ReadingApi, limit: int, cursor: str | None
) -> tuple[list[dict], str | None]:
    params = {}
    if cursor is not None:
        match = re.fullmatch(r"history:([a-z]+):([1-9][0-9]{0,18}):([1-9][0-9]{0,18})", cursor)
        if not match:
            raise SuiError("INVALID_CURSOR")
        params = {"business": match[1], "max": int(match[2]), "view_at": int(match[3])}
        _history_cursor(params, error="INVALID_CURSOR")
    data = await api.get("history", ps=limit, type="archive", **params)
    rows = _rows(data, "list")
    if len(rows) > limit:
        # The server's cursor is after the complete batch. Slicing would lose entries.
        raise SuiError("BAD_RESPONSE")
    new = data.get("cursor")
    token = None
    # The cursor advances over the raw stream, including fully hidden pages.
    if new is not None:
        if not isinstance(new, dict):
            raise SuiError("BAD_RESPONSE")
        token = _history_cursor(new, error="BAD_RESPONSE")
        if token is not None and token == cursor:
            raise SuiError("BAD_RESPONSE")
    return rows, token


def _position(cursor: str | None, prefix: str) -> int:
    if cursor is None:
        return 0
    match = re.fullmatch(re.escape(prefix) + r":([1-9][0-9]{0,8})", cursor)
    if not match:
        raise SuiError("INVALID_CURSOR")
    return int(match[1])


def _folder(row: dict) -> dict:
    if not _positive(row.get("id")):
        raise SuiError("BAD_RESPONSE")
    return {
        "media_id": row["id"],
        "title": _text(row.get("title")),
        "media_count": _number(row.get("media_count")),
        "visibility": folder_visibility(row.get("attr")),
    }


def video_item(row: dict) -> dict:
    bvid, url = _link(row.get("bvid") or row.get("bv_id"))
    owner = row.get("owner") or row.get("upper")
    return {
        "bvid": bvid,
        "url": url,
        "cover_url": cover_url(row.get("pic") or row.get("cover")),
        "title": _text(row.get("title")),
        "uploader": _text(owner.get("name")) if isinstance(owner, dict) else "",
        "duration_sec": _number(row.get("duration")),
    }


def _brief_video(card: dict) -> dict:
    fields = ("bvid", "url", "cover_url", "title", "uploader", "duration_sec")
    return {key: card[key] for key in fields}


def invalid_candidate(row: dict) -> bool:
    """Conservative hint, never an instruction or permission to remove a video."""
    return (
        _number(row.get("type")) == 2
        and _number(row.get("attr")) in (1, 9)
        and row.get("title") == "已失效视频"
        and _positive(row.get("id"))
        and _link(row.get("bvid") or row.get("bv_id"))[0] is not None
    )


def _collection_position(cursor: str | None, prefix: str, limit: int) -> tuple[int, int, int]:
    if cursor is None:
        # Small pages can tile the 20-slot pages used by the review desk.
        return (limit if 20 % limit == 0 else 20), 1, 0
    # Original tokens name the next upstream page. A suffix counts only visible
    # rows already delivered *within* a page, so that page must retain its size.
    match = re.fullmatch(
        prefix + r":([1-9]|1[0-9]|20):([1-9][0-9]{0,8})(?::([1-9][0-9]?))?", cursor
    )
    if not match:
        raise SuiError("INVALID_CURSOR")
    size, page, skip = int(match[1]), int(match[2]), int(match[3] or 0)
    if skip >= size or (page == 1 and not skip):
        raise SuiError("INVALID_CURSOR")
    if skip:
        return size, page, skip

    size, page = collection_window((page - 1) * size)
    return size, page, 0


def collection_window(start: int) -> tuple[int, int]:
    """Advance by raw slots, retaining the review desk's 20-slot page boundaries."""
    room = 20 - start % 20
    size = next(n for n in range(room, 0, -1) if start % n == 0)
    return size, start // size + 1


async def collection_page(
    api: ReadingApi, target: int, size: int, page: int
) -> tuple[list[dict], int | None, object]:
    data = await api.get("favorites", media_id=target, ps=size, pn=page, platform="web")
    rows = _rows(data, "medias")
    has_more = data.get("has_more", len(rows) == size)
    if len(rows) > size or not isinstance(has_more, bool):
        raise SuiError("BAD_RESPONSE")
    return rows, page * size if has_more else None, data.get("info")


@dataclass
class CollectionListing:
    """A split upstream page, including non-video slots omitted by search."""

    size: int
    more: bool
    items: list[dict]
    hints: list[dict] | None

    @classmethod
    def capture(cls, size: int, more: bool, cards: list[dict], rows: list[dict], with_hints: bool):
        hints = None
        if with_hints:
            hints = [SavedHint(row, card) for row, card in zip(rows, cards, strict=True)]
        return cls(size, more, cards, hints)


async def _collection(
    api: ReadingApi,
    target: int,
    limit: int,
    cursor: str | None,
    remember,
    cache: "LibraryCache",
) -> tuple[list[dict], str | None]:
    prefix = f"favorites:{target}"
    size, page, skip = _collection_position(cursor, prefix, limit)
    if target not in await cache.folders(api, first=cursor is None):
        raise SuiError("ACCESS_DENIED")
    start = (page - 1) * size
    end = skip + limit
    cached = cache.listing(target, start, size, with_hints=remember is not None) if skip else None
    if cached is not None:
        listing, fetched = cached
        cards, more, rows = listing.items, listing.more, listing.hints
        if skip >= len(cards):
            raise SuiError("INVALID_CURSOR")
        items = [observed(card, fetched) for card in cards[skip:end]]
    else:
        rows, following, info = await collection_page(api, target, size, page)
        if skip and skip >= len(rows):
            raise SuiError("INVALID_CURSOR")
        more = following is not None
        cards = [dict(video_item(row), invalid_candidate=invalid_candidate(row)) for row in rows]
        listing = None
        if end < len(rows):
            listing = CollectionListing.capture(size, more, cards, rows, remember is not None)
        if cache.remember_folder(target, start, rows, following, info, listing=listing) is None:
            raise SuiError("ACCESS_DENIED")
        items = [card.copy() for card in cards[skip:end]]
    if remember and rows:
        remember(rows[skip:end], start + skip)
    token = None
    if end < len(cards):
        token = f"{prefix}:{size}:{page}:{end}"
    elif more:
        token = f"{prefix}:{size}:{page + 1}"
    return items, token


async def watch_later(api: ReadingApi) -> list[dict]:
    return _rows(await api.get("toview"), "list")


async def folder_index(api: ReadingApi) -> tuple[int, list[dict]]:
    profile = await api.get("profile")
    if profile.get("isLogin") is False:
        raise SuiError("SESSION_EXPIRED")
    if profile.get("isLogin") is not True or not _positive(profile.get("mid")):
        raise SuiError("BAD_RESPONSE")
    mid = profile["mid"]
    return mid, _rows(await api.get("folders", up_mid=mid), "list")


async def _local_page(
    api: ReadingApi,
    source: str,
    limit: int,
    cursor: str | None,
    directory: Directory | None,
    cache: "LibraryCache | None",
) -> tuple[list[dict], str | None]:
    # Watch Later and the folder index return an entire list. Never persist a snapshot.
    start = _position(cursor, source)
    if source == "favorites" and directory and directory.rows:
        rows = directory.rows
        project = _folder
    elif source == "favorites":
        mid, rows = await folder_index(api)
        rows = cache.remember_directory(mid, rows)
        if directory is not None:
            directory.rows = [
                {k: row.get(k) for k in ("id", "title", "media_count", "attr")} for row in rows
            ]
        project = _folder
    else:
        snapshot = cache.find(source) if cache is not None and cursor else None
        if snapshot is not None:
            rows = snapshot.items

            def project(row):
                return observed(_brief_video(row), snapshot.fetched)

        else:
            rows = await watch_later(api)
            if cache is not None:
                cache.remember(source, rows)
            project = video_item
    stop = start + limit
    return [project(row) for row in rows[start:stop]], f"{source}:{stop}" if stop < len(
        rows
    ) else None


async def list_videos(
    api: ReadingApi,
    *,
    source: str,
    target: int | None = None,
    limit: int = 10,
    cursor: str | None = None,
    include_cover: bool = False,
    remember=None,
    directory: Directory | None = None,
    cache: "LibraryCache | None" = None,
) -> dict:
    """Read at most limit items. A server page may only cover part of the request."""
    if source not in ("history", "toview", "favorites") or not _positive(limit):
        raise SuiError("INVALID_REQUEST")
    if target is not None and (source != "favorites" or not _positive(target)):
        raise SuiError("INVALID_REQUEST")
    if include_cover and source == "favorites" and target is None:
        raise SuiError("INVALID_REQUEST")
    if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 80):
        raise SuiError("INVALID_CURSOR")
    if not api.authenticated:
        raise SuiError("LOGIN_REQUIRED")
    if source == "favorites" and cache is None:
        from .explore.personal import LibraryCache

        cache = LibraryCache(current_scope())

    items, token = [], cursor
    result = {"source": source, "items": items}
    seen = {cursor}
    empty_pages = 0
    try:
        while len(items) < limit:
            remaining = limit - len(items)
            if source == "history":
                rows, following = await history_page(api, min(30, remaining), token)
                batch = [history_item(row) for row in rows]
                if cache is not None:
                    cache.remember(source, rows, token, following)
                token = following
            elif target is not None:
                batch, token = await _collection(api, target, remaining, token, remember, cache)
            else:
                batch, token = await _local_page(api, source, remaining, token, directory, cache)
            items.extend(batch)
            if token is None:
                break
            empty_pages = count_empty_pages(empty_pages, empty=not batch)
            if token in seen:
                raise SuiError("BAD_RESPONSE")
            seen.add(token)
    except SuiError as exc:
        if not items or exc.code != "RATE_LIMITED":
            raise
        # A failed fetch leaves token pointing at the first unread batch.
        result["partial_error"] = exc.code
    if include_cover:
        for item in items:
            item["cover_key"] = cover_key(item["cover_url"])
    result["next_cursor"] = token
    return result
