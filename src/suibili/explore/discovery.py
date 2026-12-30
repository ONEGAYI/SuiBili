"""Bilibili discovery projections, adapted from agy-bili (MIT)."""

import html
import re

from suibili.contracts import ReadingApi, SuiError
from suibili.cover_links import cover_url

from .pages import PAGE_SIZE, Page, natural, require, rows, text


def _duration(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"\d{1,6}(?::[0-5]?\d){1,2}", value):
        seconds = 0
        for part in value.split(":"):
            seconds = seconds * 60 + int(part)
        return seconds
    return natural(value)


def _video(item: dict, source: str) -> dict:
    bvid = item.get("bvid")
    title = text(item.get("title"), 512)
    if not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid) or not title:
        raise SuiError("BAD_RESPONSE")
    uploader, views = item.get("author"), item.get("play")
    if source == "search":
        title = html.unescape(re.sub(r"</?em\b[^>]*>", "", title, flags=re.IGNORECASE))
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


async def discover(
    api: ReadingApi,
    *,
    source: str,
    query: str | None = None,
    uid: int | None = None,
    limit: int = 10,
    cursor: str | None = None,
) -> dict:
    require(type(limit) is int and 1 <= limit <= 30)
    if source == "search":
        require(isinstance(query, str) and 0 < len(query.strip()) <= 128 and uid is None)
        query = query.strip()
    elif source == "uploads":
        require(type(uid) is int and 0 < uid < 2**63 and query is None)
    else:
        require(source == "popular" and uid is None and query is None)
    page = Page.parse(cursor, source, query, uid)
    # Stable endpoint page sizes; changing a caller's limit cannot skip rows.
    if source == "search":
        data = await api.get(
            "search",
            search_type="video",
            keyword=query,
            order="totalrank",
            page=page.number,
            page_size=PAGE_SIZE,
        )
        entries = [] if natural(data.get("numResults")) == 0 else rows(data, "result")
        pages = natural(data.get("numPages"))
        more = page.number < pages if pages is not None else len(entries) >= PAGE_SIZE
    elif source == "uploads":
        data = await api.get("uploads", mid=uid, order="pubdate", pn=page.number, ps=PAGE_SIZE)
        listing, info = data.get("list"), data.get("page")
        if not isinstance(listing, dict):
            raise SuiError("BAD_RESPONSE")
        entries = rows(listing, "vlist")
        count = natural(info.get("count")) if isinstance(info, dict) else None
        more = page.number * PAGE_SIZE < count if count is not None else len(entries) >= PAGE_SIZE
    else:
        data = await api.get("popular", pn=page.number, ps=PAGE_SIZE)
        entries = rows(data, "list")
        more = not data.get("no_more", len(entries) < PAGE_SIZE)
    more = bool(entries) and more
    if source == "search":
        # A video search can mix in non-video cards (e.g. ketang). Count videos
        # within the page, but advance by the original server page even if all were cards.
        entries = [row for row in entries if row.get("type", "video") == "video"]
    result = page.slice(entries, limit, more=more)
    result["items"] = [_video(entry, source) for entry in result["items"]]
    return {"source": source, **result}
