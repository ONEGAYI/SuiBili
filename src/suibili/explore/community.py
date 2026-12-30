"""Part-aware community queries. Only project text and public comparison fields."""

import json
import re
from xml.etree import ElementTree as ET

from suibili.contracts import ReadingApi, SuiError
from suibili.reading.continuation import Continuation

from .pages import PAGE_SIZE, Page, natural, reply_offset, require, rows, text


def _video(detail: dict) -> dict:
    return {key: detail[key] for key in ("bvid", "page", "cid")}


def _comments(entries: list[dict], seen: set[int]) -> list[dict]:
    out = []
    for item in entries:
        rid = natural(item.get("rpid"))
        content = item.get("content")
        if not rid or rid in seen or not isinstance(content, dict):
            continue
        message = text(content.get("message"), 1200)
        if not message:
            continue
        seen.add(rid)
        out.append(
            {
                "text": message,
                "likes": natural(item.get("like")),
                "created_at": natural(item.get("ctime")),
                "reply_count": natural(item.get("rcount")),
            }
        )
    return out


async def _load(api: ReadingApi, aid: int, sort: str, page: Page) -> tuple[dict, bool, str | None]:
    if page.offset is not None:
        try:
            data = await api.get(
                "comments",
                oid=aid,
                type=1,
                mode=3 if sort == "hot" else 2,
                pagination_str=json.dumps({"offset": page.offset}, separators=(",", ":")),
                plat=1,
                seek_rpid="",
                web_location="1315875",
            )
        except SuiError as exc:
            # Never retry over a rate limit, a login error or a denied video.
            if exc.code != "BAD_RESPONSE" or page.number != 1 or page.skip:
                raise
        else:
            offset = reply_offset(data, page.offset)
            return data, bool(offset), offset
    data = await api.get(
        "replies", type=1, oid=aid, sort=2 if sort == "hot" else 0, ps=PAGE_SIZE, pn=page.number
    )
    info = data.get("page")
    count = natural(info.get("count")) if isinstance(info, dict) else None
    more = (
        page.number * PAGE_SIZE < count
        if count is not None
        else len(rows(data, "replies")) >= PAGE_SIZE
    )
    return data, more, None


def _project_replies(data: dict) -> tuple[list[dict], list[dict]]:
    pinned = list(rows(data, "top_replies")) if "top_replies" in data else []
    for key, nested in (("upper", "top"), ("top", "upper")):
        group = data.get(key)
        if isinstance(group, dict) and isinstance(group.get(nested), dict):
            pinned.append(group[nested])
    seen: set[int] = set()
    top = _comments(pinned, seen)
    return top[:3], _comments(rows(data, "replies"), seen)


async def comments(
    api: ReadingApi,
    url: str,
    *,
    sort: str = "hot",
    limit: int = 10,
    cursor: str | None = None,
    cache: dict | None = None,
) -> dict:
    require(sort in ("hot", "latest") and type(limit) is int and 1 <= limit <= 30)
    try:
        with Continuation(cache, api, url, cursor, "comments", sort) as chain:
            if chain.snapshot is None:
                detail = await api.detail(url)
                chain.bind(detail)
                header, memo = _video(detail), {"aid": detail["aid"]}
            else:
                # One projected reply page per video/part/sort, not a growing timeline.
                header, (memo,) = chain.snapshot
            legacy = ("comments", memo["aid"], header["cid"], sort)
            page = Page.parse(cursor, *legacy, header["bvid"], header["page"], legacy=legacy)
            top = []
            if memo.get("position") != (page.number, page.offset):
                data, more, offset = await _load(api, memo["aid"], sort, page)
                top, entries = _project_replies(data)
                # Even a split fallback page must continue via v2/reply, not WBI.
                if offset is None:
                    page = Page(page.scope, page.number, page.skip, None)
                memo.update(
                    position=(page.number, page.offset), entries=entries, more=more, offset=offset
                )
            result = page.slice(memo["entries"], limit, more=memo["more"], offset=memo["offset"])
            result.update(sort=sort, pinned=top if cursor is None else [])
            return chain.page(header, [memo], result)
    except SuiError as exc:
        # This dictionary belongs to a single reader. Do not replay a prior
        # page (or the same comments under another sort) after losing access.
        if cache is not None and exc.code in {"ACCESS_DENIED", "SESSION_EXPIRED"}:
            cache.clear()
        raise


class _PlainTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise SuiError("BAD_RESPONSE")


def parse_timeline(xml: bytes, at_ms: int | None, window_ms: int) -> list[dict]:
    if not xml or len(xml) > 8 * 1024 * 1024 or b"\0" in xml:
        raise SuiError("BAD_RESPONSE")
    try:
        root = ET.fromstring(xml.decode("utf-8"), parser=ET.XMLParser(target=_PlainTree()))
    except (UnicodeError, ET.ParseError, ValueError):
        raise SuiError("BAD_RESPONSE") from None
    if root.tag != "i":
        raise SuiError("BAD_RESPONSE")
    items = []
    for node in root.iterfind("d"):
        stamp = node.get("p", "").partition(",")[0]
        if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,12})?", stamp):
            continue
        whole, _, fraction = stamp.partition(".")
        milliseconds = int(whole) * 1000 + int(fraction[:3].ljust(3, "0"))
        if at_ms is not None and abs(milliseconds - at_ms) > window_ms:
            continue
        message = text(node.text, 256)
        if message:
            items.append({"at_ms": milliseconds, "text": message})
    return sorted(items, key=lambda item: item["at_ms"])


async def danmaku(
    api: ReadingApi,
    url: str,
    *,
    at_ms: int | None = None,
    window_ms: int = 30000,
    limit: int = 30,
    cursor: str | None = None,
    cache: dict | None = None,
) -> dict:
    require(type(limit) is int and 1 <= limit <= 100)
    require(at_ms is None or (type(at_ms) is int and 0 <= at_ms < 2**63))
    require(type(window_ms) is int and 0 <= window_ms < 2**63)
    with Continuation(cache, api, url, cursor, "danmaku", at_ms, window_ms) as chain:
        if chain.snapshot is not None:
            header, items = chain.snapshot
        else:
            detail = await api.detail(url)
            chain.bind(detail)
            header = _video(detail)
        cid = header["cid"]
        legacy = ("danmaku", cid, at_ms, window_ms)
        page = Page.parse(cursor, *legacy, header["bvid"], header["page"], legacy=legacy)
        if chain.snapshot is None:
            items = parse_timeline(await api.danmaku(cid), at_ms, window_ms)
        if cursor is not None and (page.number != 1 or not 0 < page.skip < len(items)):
            raise SuiError("INVALID_CURSOR")
        return chain.page(header, items, {"total": len(items), **page.slice(items, limit)})
