"""Anonymous search pages. Filtering local matches belongs to the merge flow."""

import re
from typing import NamedTuple

from suibili.contracts import ReadingApi, SuiError

from .discovery import _video, collect, plain, popular_progress, read_page
from .pages import natural, require, text
from .search_types import Batch, Query

_ORDER = {
    "relevance": "totalrank",
    "views": "click",
    "published_at": "pubdate",
    "danmaku": "dm",
    "favorite_count": "stow",
}
_DURATION = {"under_10m": 1, "10_to_30m": 2, "30_to_60m": 3, "over_60m": 4}
_FACE = re.compile(
    r"(?:https?:)?(//i[012]\.hdslb\.com/bfs/face/(?:[a-fA-F0-9]{32,64}\.(?:jpe?g|png|webp)|member/noface\.jpg))"
)


def _filters(q: Query) -> dict[str, int]:
    fields = {}
    if q.duration is not None:
        fields["duration"] = _DURATION[q.duration]
    if q.category_id is not None:
        fields["tids"] = q.category_id
    # Only paired endpoints were verified upstream. The flow checks single bounds locally.
    if q.published_from is not None and q.published_before is not None:
        fields["pubtime_begin_s"] = q.published_from
        fields["pubtime_end_s"] = q.published_before - 1
    return fields


def avatar(value: object) -> str | None:
    """Canonical static uploader image, shared with personal feed projections."""
    if isinstance(value, str) and (match := _FACE.fullmatch(value)):
        return "https:" + match[1]
    return None


def _upload_uid(row: dict, route_uid: int) -> int | None:
    """Use the route only when no publisher field was supplied."""
    owner = row.get("owner")
    if isinstance(owner, dict) and "mid" in owner:
        explicit = natural(owner["mid"])
        if "mid" in row and natural(row["mid"]) != explicit:
            return None
        return explicit
    return natural(row.get("mid", route_uid))


def _project(row: dict, source: str, uid: int | None = None) -> dict:
    card = _video(row, source)
    tags = text(row.get("tag"), 2048)
    popular = source == "popular"
    scope = "popular" if popular else "site"
    desc = text(row.get("desc" if popular else "description"), 4096)
    match = {"scope": scope, "match_mode": "local", "hit_fields": []}
    if source == "search":
        match["match_mode"] = "native"
        columns = row.get("hit_columns")
        if isinstance(columns, list):
            match["hit_fields"] = [
                f for f in columns if isinstance(f, str) and re.fullmatch("[a-z_]{1,64}", f)
            ]
        card["uploader"] = text(plain(card["uploader"]), 80)
        tags, desc = plain(tags), text(plain(desc), 4096)
    if popular:
        owner = row["owner"] if isinstance(row.get("owner"), dict) else {}
        stats = row["stat"] if isinstance(row.get("stat"), dict) else {}
        comments = stats.get("reply")
    else:
        owner = stats = row
        comments = row.get("comment" if source == "uploads" else "review")
    publisher = _upload_uid(row, uid) if uid is not None else natural(owner.get("mid"))
    danmaku = natural(stats.get("danmaku"))
    if danmaku is None:
        danmaku = natural(stats.get("video_review"))
    flags = {
        key: value
        for key in ("is_pay", "is_charge_video", "is_union_video")
        if (value := natural(row.get(key))) is not None
    }
    return {
        **card,
        "aid": natural(row.get("aid")) or None,
        "uploader_id": publisher or None,
        "published_at": natural(row.get("created" if source == "uploads" else "pubdate")),
        "category_id": natural(row.get("tid" if popular else "typeid")) or None,
        "category_name": text(row.get("tname" if popular else "typename"), 80) or None,
        "likes": natural(stats.get("like")),
        "favorite_count": natural(stats.get("favorite" if popular else "favorites")),
        "comment_count": natural(comments),
        "danmaku": danmaku,
        "tags": [tag.strip() for tag in tags.split(",") if tag.strip()] or None,
        "description": desc or None,
        "flags": flags or None,
        "uploader_avatar": avatar(owner.get("face" if popular else "upic")),
        "match": match,
    }


class _Position(NamedTuple):
    author: int = 0
    number: int = 1
    previous_popular: tuple[str, ...] | None = None


async def fetch(api: ReadingApi, q: Query, scope: str, position: _Position | None) -> Batch:
    """Consume one upstream page per turn, walking one publisher at a time."""
    require(scope in q.scopes and scope in ("site", "popular"))
    index, number, previous = position or _Position()
    uid = None
    if scope == "popular":
        source = "popular"
        entries, more, total = await read_page(api, source, number)
        if more:
            previous = popular_progress(entries, previous)
    elif q.uploader_ids:
        source = "uploads"
        uid = q.uploader_ids[index]
        entries, more, total = await read_page(api, source, number, uid=uid)
        if len(q.uploader_ids) > 1:
            total = None
    else:
        require(q.query)
        source = "search"
        entries, more, total = await read_page(
            api, source, number, query=q.query, order=_ORDER[q.sort or "relevance"], **_filters(q)
        )
    next_position = _Position(index, number + 1, previous) if more else None
    if source == "uploads" and not more and index + 1 < len(q.uploader_ids):
        next_position = _Position(index + 1)
    return Batch([_project(row, source, uid) for row in entries], next_position, total)


def _uploader(row: dict) -> dict:
    uid = natural(row.get("mid"))
    name = text(plain(text(row.get("uname"), 512)), 80)
    if not uid or not name:
        raise SuiError("BAD_RESPONSE")
    verification = row.get("official_verify")
    if not isinstance(verification, dict):
        verification = {}
    kind = verification.get("type")
    verified = kind >= 0 if type(kind) is int and kind in (-1, 0, 1) else None
    return {
        "uploader_id": uid,
        "uploader": name,
        "fans": natural(row.get("fans")),
        "video_count": natural(row.get("videos")),
        "verified": verified,
        "verification_desc": text(verification.get("desc"), 256) or None,
    }


async def uploaders(
    api: ReadingApi,
    *,
    query: str,
    limit: int = 10,
    cursor: str | None = None,
    cache: dict | None = None,
) -> dict:
    """Return candidates in upstream order; no automatic resolution of homonyms."""
    require(isinstance(query, str) and bool(query.strip()))
    return await collect(
        api,
        "bili_user",
        query=query.strip(),
        limit=limit,
        cursor=cursor,
        project=_uploader,
        cache=cache,
    )
