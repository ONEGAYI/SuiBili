"""Read personal Bilibili feeds on demand, without caching identities or responses."""

import re

from .contracts import ReadingApi, SuiError

_BVID = re.compile(r"BV[A-Za-z0-9]{10}")
_HISTORY_BUSINESS = {"archive", "pgc", "cheese"}
_MAX_ID = 2**63 - 1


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


def _history_item(row: dict) -> dict:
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


async def _history(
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
    if rows and new is not None:
        if not isinstance(new, dict):
            raise SuiError("BAD_RESPONSE")
        token = _history_cursor(new, error="BAD_RESPONSE")
        if cursor is not None and cursor == token:
            raise SuiError("BAD_RESPONSE")
    return [_history_item(row) for row in rows], token


def _position(cursor: str | None, prefix: str, initial: int) -> int:
    if cursor is None:
        return initial
    match = re.fullmatch(re.escape(prefix) + r":([1-9][0-9]{0,8})", cursor)
    if not match or int(match[1]) <= initial:
        raise SuiError("INVALID_CURSOR")
    return int(match[1])


def _folder(row: dict) -> dict:
    if not _positive(row.get("id")):
        raise SuiError("BAD_RESPONSE")
    return {
        "media_id": row["id"],
        "title": _text(row.get("title")),
        "media_count": _number(row.get("media_count")),
    }


def _video(row: dict) -> dict:
    bvid, url = _link(row.get("bvid") or row.get("bv_id"))
    owner = row.get("owner") or row.get("upper")
    return {
        "bvid": bvid,
        "url": url,
        "title": _text(row.get("title")),
        "uploader": _text(owner.get("name")) if isinstance(owner, dict) else "",
        "duration_sec": _number(row.get("duration")),
    }


async def _collection(
    api: ReadingApi, target: int, limit: int, cursor: str | None
) -> tuple[list[dict], str | None]:
    # Unlike history, the folder endpoint uses page numbers. Bind size to prevent gaps.
    size = min(20, limit)
    prefix = f"favorites:{target}:{size}"
    page = _position(cursor, prefix, 1)
    data = await api.get("favorites", media_id=target, ps=size, pn=page, platform="web")
    rows = _rows(data, "medias")
    has_more = data.get("has_more", len(rows) == size)
    if len(rows) > size or not isinstance(has_more, bool):
        raise SuiError("BAD_RESPONSE")
    return [_video(row) for row in rows], f"{prefix}:{page + 1}" if rows and has_more else None


async def _local_page(
    api: ReadingApi, source: str, limit: int, cursor: str | None
) -> tuple[list[dict], str | None]:
    # Watch Later and the folder index return an entire list. Never persist a snapshot.
    start = _position(cursor, source, 0)
    if source == "favorites":
        profile = await api.get("profile")
        if profile.get("isLogin") is False:
            raise SuiError("SESSION_EXPIRED")
        if profile.get("isLogin") is not True or not _positive(profile.get("mid")):
            raise SuiError("BAD_RESPONSE")
        data = await api.get("folders", up_mid=profile["mid"])
        project = _folder
    else:
        data = await api.get("toview")
        project = _video
    rows = _rows(data, "list")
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
) -> dict:
    """Return one page only. Use the returned cursor unchanged with the same source."""
    if source not in ("history", "toview", "favorites") or not _positive(limit, 30):
        raise SuiError("INVALID_REQUEST")
    if target is not None and (source != "favorites" or not _positive(target)):
        raise SuiError("INVALID_REQUEST")
    if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 80):
        raise SuiError("INVALID_CURSOR")
    if not api.authenticated:
        raise SuiError("LOGIN_REQUIRED")

    if source == "history":
        items, token = await _history(api, limit, cursor)
    elif target is not None:
        items, token = await _collection(api, target, limit, cursor)
    else:
        items, token = await _local_page(api, source, limit, cursor)
    return {"source": source, "items": items, "next_cursor": token}
