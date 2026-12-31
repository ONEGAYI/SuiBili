"""Operation-scoped, read-only API for library, reading and discovery."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from suibili import diagnostics
from suibili.contracts import SuiError
from suibili.cover_links import cover_address

from . import wbi

if TYPE_CHECKING:
    from . import Network


@dataclass(frozen=True)
class _Read:
    path: str
    fields: tuple[str, ...] = ()
    private: bool = False
    session: bool = False
    signed: bool = False


_HOST = "https://api.bilibili.com"
_ROUTES = {
    "profile": _Read("/x/web-interface/nav", private=True),
    "history": _Read(
        "/x/web-interface/history/cursor",
        ("ps", "type", "max", "business", "view_at"),
        private=True,
    ),
    "toview": _Read("/x/v2/history/toview/web", private=True),
    "folders": _Read("/x/v3/fav/folder/created/list-all", ("up_mid",), private=True),
    "folder_info": _Read("/x/v3/fav/folder/info", ("media_id",), private=True),
    "favorite_membership": _Read(
        "/x/v3/fav/folder/created/list-all", ("up_mid", "rid", "type"), private=True
    ),
    "favorites": _Read(
        "/x/v3/fav/resource/list", ("media_id", "ps", "pn", "platform"), private=True
    ),
    "favorite_ids": _Read("/x/v3/fav/resource/ids", ("media_id", "platform"), private=True),
    "player": _Read("/x/player/wbi/v2", ("bvid", "cid", "aid"), session=True, signed=True),
    "playurl": _Read(
        "/x/player/wbi/playurl", ("bvid", "cid", "qn", "fnval", "fourk"), session=True, signed=True
    ),
    "summary": _Read(
        "/x/web-interface/view/conclusion/get", ("bvid", "cid", "up_mid"), session=True, signed=True
    ),
    "search": _Read(
        "/x/web-interface/wbi/search/type",
        (
            "search_type",
            "keyword",
            "order",
            "page",
            "page_size",
            "duration",
            "tids",
            "pubtime_begin_s",
            "pubtime_end_s",
        ),
        signed=True,
    ),
    "uploads": _Read("/x/space/wbi/arc/search", ("mid", "ps", "pn", "order"), signed=True),
    "popular": _Read("/x/web-interface/popular", ("ps", "pn")),
    "comments": _Read(
        "/x/v2/reply/wbi/main",
        ("oid", "type", "mode", "pagination_str", "plat", "seek_rpid", "web_location"),
        session=True,
        signed=True,
    ),
    "replies": _Read("/x/v2/reply", ("type", "oid", "sort", "ps", "pn"), session=True),
}
_SUBTITLE_HOSTS = {
    "aisubtitle.hdslb.com",
    "subtitle.bilibili.com",
    "i0.hdslb.com",
    "i1.hdslb.com",
    "i2.hdslb.com",
}


def _object(content: bytes) -> dict:
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        raise SuiError("BAD_RESPONSE") from None
    if not isinstance(body, dict):
        raise SuiError("BAD_RESPONSE")
    return body


def _envelope(content: bytes, *, sent_ticket: bool = False, key_lookup: bool = False) -> dict:
    """Validate the API status independently of each endpoint's payload type."""
    body = _object(content)
    code = body.get("code")
    if type(code) is not int:
        raise SuiError("BAD_RESPONSE")
    diagnostics.api_code(code)
    if code in {-352, -412, -509}:
        raise SuiError("RATE_LIMITED")
    if code in {-403, 403}:
        raise SuiError("ACCESS_DENIED")
    # The anonymous nav response can contain the public WBI image keys under -101.
    # Never treat that as successful login, or apply this exception to a user query.
    if code == -101:
        if not key_lookup:
            raise SuiError("SESSION_EXPIRED" if sent_ticket else "LOGIN_REQUIRED")
    elif code != 0:
        raise SuiError("BAD_RESPONSE")
    return body


def _data(
    content: bytes, *, sent_ticket: bool = False, key_lookup: bool = False, media_list: bool = False
) -> dict:
    body = _envelope(content, sent_ticket=sent_ticket, key_lookup=key_lookup)
    data = body.get("data")
    if media_list:
        # An explicit null can represent an empty folder. A missing payload cannot.
        if "data" not in body or (data is not None and not isinstance(data, list)):
            raise SuiError("BAD_RESPONSE")
        return {"medias": data}
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SuiError("BAD_RESPONSE")
    return data


def _subtitle_url(url: str) -> str:
    if not isinstance(url, str) or not url.isascii() or not url.isprintable() or len(url) > 8192:
        raise SuiError("SUBTITLE_UNAVAILABLE")
    if url.startswith("//"):
        url = "https:" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        raise SuiError("SUBTITLE_UNAVAILABLE") from None
    if (
        parts.scheme != "https"
        or parts.netloc.lower() not in _SUBTITLE_HOSTS
        or parts.fragment
        or " " in url
        or "\\" in url
        or not re.fullmatch(
            r"/bfs/(?:ai_subtitle|subtitle)/(?:[\w~-]+/)*[\w~-]+(?:\.[\w~-]+)*", parts.path
        )
    ):
        raise SuiError("SUBTITLE_UNAVAILABLE")
    return url


@contextmanager
def track_expiry(
    cookies: Mapping[str, str] | None, on_expired: Callable[[str], None] | None
) -> Iterator[None]:
    """Bind a server rejection to the ticket actually sent, before optional reads catch it."""
    try:
        yield
    except SuiError as exc:
        if exc.code == "SESSION_EXPIRED" and cookies and on_expired:
            on_expired(cookies["SESSDATA"])
        raise


class Api:
    """An instance lasts only for one operation. No disk cache or cookie jar."""

    def __init__(
        self,
        network: Network,
        cookies: Mapping[str, str] | None = None,
        *,
        on_expired: Callable[[str], None] | None = None,
    ):
        self._network = network
        self._on_expired = on_expired
        self._cookies = (
            {"SESSDATA": cookies["SESSDATA"]} if cookies and cookies.get("SESSDATA") else {}
        )
        self._key: str | None = None

    @property
    def authenticated(self) -> bool:
        return bool(self._cookies)

    def pool(self):
        return self._network.pool()

    async def detail(self, url: str, *, include_cover: bool = False) -> dict:
        with diagnostics.endpoint("video_view"), track_expiry(self._cookies, self._on_expired):
            if include_cover:
                return await self._network._view(
                    url, cookies=self._cookies, include_ids=True, include_cover=True
                )
            return await self._network._view(url, cookies=self._cookies, include_ids=True)

    async def get(self, endpoint: str, **params: str | int) -> dict:
        route = _ROUTES.get(endpoint)
        if (
            route is None
            or not params.keys() <= set(route.fields)
            or any(type(v) not in (str, int) for v in params.values())
        ):
            raise SuiError("INVALID_REQUEST")
        if route.private and not self.authenticated:
            raise SuiError("LOGIN_REQUIRED")
        cookies = self._cookies if route.private or route.session else None
        url = _HOST + route.path
        fields = {k: str(v) for k, v in params.items()}
        if route.signed:
            if self._key is None:
                diagnostics.stage("wbi")
                nav = await self._network._read(_HOST + _ROUTES["profile"].path)
                self._key = wbi.mixin(_data(nav, key_lookup=True))
            url += "?" + wbi.sign(fields, self._key)
        diagnostics.stage(endpoint)
        with diagnostics.endpoint(endpoint), track_expiry(cookies, self._on_expired):
            content = await self._network._read(
                url, params=None if route.signed else fields, cookies=cookies
            )
            data = _data(content, sent_ticket=bool(cookies), media_list=endpoint == "favorite_ids")
            # Like -101, an explicit negative nav result invalidates the
            # credentials used by this reader. Malformed flags are not proof.
            if endpoint == "profile" and self._on_expired and data.get("isLogin") is False:
                raise SuiError("SESSION_EXPIRED")
            return data

    async def cover(self, key: str, *, large: bool = False) -> bytes | None:
        """Fetch only anonymous archive images, never follow a CDN redirect."""
        address = cover_address(key)
        if not address:
            return None
        suffix = "@960w.webp" if large else "@320w_180h_1c.webp"
        limit = 1024 * 1024 if large else 256 * 1024
        with diagnostics.endpoint("covers"):
            return await self._cover_bytes(address + suffix, limit)

    async def _cover_bytes(self, url: str, limit: int) -> bytes | None:
        async with self._network._open("GET", url, timeout=7) as response:
            if response.status_code != 200:
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16384):
                body.extend(chunk)
                if len(body) > limit:
                    return None
            return bytes(body)

    async def subtitle(self, url: str) -> dict:
        diagnostics.stage("subtitle")
        return _object(await self._network._read(_subtitle_url(url)))

    async def danmaku(self, cid: int) -> bytes:
        diagnostics.stage("danmaku")
        if type(cid) is not int or not 0 < cid < 2**63:
            raise SuiError("INVALID_REQUEST")
        return await self._network._read(f"https://comment.bilibili.com/{cid}.xml")
