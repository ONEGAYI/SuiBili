"""Bilibili discovery projections, adapted from agy-bili (MIT)."""

import html
import re
from collections.abc import Callable

from suibili.contracts import ReadingApi, SuiError
from suibili.cover_links import cover_url

from .pages import PAGE_SIZE, Page, natural, require, rows, text
from .resume import resume


def _duration(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"\d{1,6}(?::[0-5]?\d){1,2}", value):
        seconds = 0
        for part in value.split(":"):
            seconds = seconds * 60 + int(part)
        return seconds
    return natural(value)


def plain(value: str) -> str:
    """Strip the search interface's keyword marks, not arbitrary user text."""
    return html.unescape(re.sub(r"</?em\b[^>]*>", "", value, flags=re.IGNORECASE))


def _video(item: dict, source: str) -> dict:
    bvid = item.get("bvid")
    title = text(item.get("title"), 512)
    if not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid) or not title:
        raise SuiError("BAD_RESPONSE")
    uploader, views = item.get("author"), item.get("play")
    if source == "search":
        title = plain(title)
    elif source == "popular":
        owner, stats = item.get("owner"), item.get("stat")
        uploader = owner.get("name") if isinstance(owner, dict) else ""
        views = stats.get("view") if isinstance(stats, dict) else None
    return {
        "bvid": bvid,
        "url": f"https://www.bilibili.com/video/{bvid}/",
        "cover_url": cover_url(item.get("pic") or item.get("cover")),
        "title": text(title, 256),
        "uploader": text(uploader, 80),
        "views": natural(views),
        "duration_sec": _duration(item.get("duration", item.get("length"))),
    }


async def read_page(
    api: ReadingApi,
    source: str,
    number: int,
    *,
    query: str | None = None,
    uid: int | None = None,
    order: str = "totalrank",
    **filters: int,
) -> tuple[list[dict], bool, int | None]:
    """Fetch one server page. Offsets within a page count only the requested card type."""
    # Stable endpoint page sizes; changing a caller's limit cannot skip rows.
    if source in ("search", "bili_user"):
        kind = "video" if source == "search" else "bili_user"
        size = PAGE_SIZE if kind == "video" else 10
        options = {"order": order, **filters} if kind == "video" else {}
        data = await api.get(
            "search",
            search_type=kind,
            keyword=query,
            page=number,
            page_size=size,
            **options,
        )
        total = natural(data.get("numResults"))
        entries = [] if total == 0 and "result" not in data else rows(data, "result")
        pages = natural(data.get("numPages"))
        if entries and "page" in data and natural(data["page"]) != number:
            raise SuiError("BAD_RESPONSE")
        size = natural(data.get("pagesize")) or size
        more = number < pages if pages is not None else len(entries) >= size
        # The original page size includes non-video cards (e.g. ketang).
        return [row for row in entries if row.get("type", kind) == kind], more, total
    if source == "uploads":
        data = await api.get("uploads", mid=uid, order="pubdate", pn=number, ps=PAGE_SIZE)
        listing, info = data.get("list"), data.get("page")
        if not isinstance(listing, dict):
            raise SuiError("BAD_RESPONSE")
        entries = rows(listing, "vlist")
        if not isinstance(info, dict):
            info = {}
        if entries and "pn" in info and natural(info["pn"]) != number:
            raise SuiError("BAD_RESPONSE")
        count = natural(info.get("count"))
        size = natural(info.get("ps")) or PAGE_SIZE
        more = number * size < count if count is not None else len(entries) >= size
        return entries, more, count
    require(source == "popular")
    data = await api.get("popular", pn=number, ps=PAGE_SIZE)
    entries = rows(data, "list")
    return entries, not data.get("no_more", len(entries) < PAGE_SIZE), None


def popular_progress(entries: list[dict], previous: tuple[str, ...] | None) -> tuple[str, ...]:
    """Popular doesn't echo a page number. Don't loop on an identical non-final page."""
    ids = tuple(row.get("bvid") for row in entries)
    if ids == previous:
        raise SuiError("BAD_RESPONSE")
    return ids


async def collect(
    api: ReadingApi,
    source: str,
    *,
    query: str | None,
    limit: int,
    cursor: str | None,
    project: Callable[[dict], dict],
    uid: int | None = None,
    cache: dict | None = None,
) -> dict:
    """Legacy discovery and user search; keep pagination independent of the cache."""
    require(type(limit) is int and limit > 0)
    # Legacy consumers expect a single page for small limits, even on an all-course page.
    fill = source == "bili_user" or limit > PAGE_SIZE
    page = Page.parse(cursor, source, query, uid)
    previous = None
    items = []
    with resume(cache, page, cursor) as cards:
        while True:
            if cards is not None and cards.number == page.number:
                entries, more, render = cards.entries, cards.more, cards.copy
            else:
                try:
                    entries, more, _ = await read_page(
                        api, source, page.number, query=query, uid=uid
                    )
                except SuiError as exc:
                    if not items or exc.code != "RATE_LIMITED":
                        raise
                    return {"items": items, "partial_error": exc.code, "next_cursor": cursor}
                render = project
            if source == "popular" and more:
                previous = popular_progress(entries, previous)
            remaining = limit - len(items)
            result = page.slice(entries, remaining, more=more)
            items.extend(render(entry) for entry in result["items"])
            split = page.skip + remaining < len(entries)
            if split and cards is not None and cards.number != page.number:
                cards.remember(page, entries, more, project)
            cursor = result["next_cursor"]
            if not fill or len(items) == limit or cursor is None:
                return {"items": items, "next_cursor": cursor}
            page = Page.parse(cursor, source, query, uid)


async def discover(
    api: ReadingApi,
    *,
    source: str,
    query: str | None = None,
    uid: int | None = None,
    limit: int = 10,
    cursor: str | None = None,
    cache: dict | None = None,
) -> dict:
    if source == "search":
        require(isinstance(query, str) and 0 < len(query.strip()) <= 128 and uid is None)
        query = query.strip()
    elif source == "uploads":
        require(type(uid) is int and 0 < uid < 2**63 and query is None)
    else:
        require(source == "popular" and uid is None and query is None)
    result = await collect(
        api,
        source,
        query=query,
        uid=uid,
        limit=limit,
        cursor=cursor,
        project=lambda row: _video(row, source),
        cache=cache,
    )
    return {"source": source, **result}
