"""Bilibili transports. Login, short links and content never share a cookie jar."""

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from suibili import diagnostics
from suibili.contracts import SuiError

from .api import Api as Api
from .video import metadata, parse_reference

_PASSPORT = "https://passport.bilibili.com/x/passport-login/web"
_API = "https://api.bilibili.com/x/web-interface"
_WEB = "https://www.bilibili.com"
_SESSION = ("SESSDATA",)
_REFRESH = ("SESSDATA", "bili_jct")
_SHORT_HOPS = 3


@dataclass(frozen=True)
class _Endpoint:
    url: str
    method: str = "GET"
    fields: tuple[str, ...] = ()
    cookies: tuple[str, ...] = ()


_ENDPOINTS = {
    "qr_start": _Endpoint(f"{_PASSPORT}/qrcode/generate"),
    "qr_poll": _Endpoint(f"{_PASSPORT}/qrcode/poll", fields=("qrcode_key",)),
    "fingerprint": _Endpoint("https://api.bilibili.com/x/frontend/finger/spi"),
    "profile": _Endpoint(f"{_API}/nav", cookies=_SESSION),
    "cookie_info": _Endpoint(f"{_PASSPORT}/cookie/info", fields=("csrf",), cookies=_REFRESH),
    "refresh": _Endpoint(
        f"{_PASSPORT}/cookie/refresh",
        "POST",
        ("csrf", "refresh_csrf", "source", "refresh_token"),
        _REFRESH,
    ),
    "confirm": _Endpoint(
        f"{_PASSPORT}/confirm/refresh", "POST", ("csrf", "refresh_token"), _REFRESH
    ),
}


def _cookie_header(allowed: tuple[str, ...], cookies: Mapping[str, str] | None) -> dict:
    pairs = []
    for name in allowed:
        if cookies and name in cookies:
            value = cookies[name]
            # Only cookie-octets; no whitespace, separators or control characters.
            if not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]+", value):
                raise SuiError("INVALID_REQUEST")
            pairs.append(f"{name}={value}")
    return {"Cookie": "; ".join(pairs)} if pairs else {}


class Network:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport
        self._pool = None

    @asynccontextmanager
    async def pool(self):
        """Reuse connections within one operation and event loop, never a cookie jar."""
        async with self._transport or httpx.AsyncHTTPTransport(trust_env=False) as transport:
            self._pool = transport
            try:
                yield
            finally:
                self._pool = None

    async def request(
        self,
        method: str,
        endpoint: str,
        *,
        cookies: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Internal authentication port, not an arbitrary URL or HTTP method gateway."""
        diagnostics.stage(endpoint.partition(":")[0])
        route = _ENDPOINTS.get(endpoint)
        if re.fullmatch(r"correspond:[0-9a-fA-F]{256}", endpoint):
            route = _Endpoint(f"{_WEB}/correspond/1/{endpoint.split(':')[1]}", cookies=_REFRESH)
        if route is None or method != route.method:
            raise SuiError("INVALID_REQUEST")
        fields, extra = (params, data) if method == "GET" else (data, params)
        if extra or set(fields or {}) != set(route.fields):
            raise SuiError("INVALID_REQUEST")
        return await self._send(
            method,
            route.url,
            params=params,
            data=data,
            headers=_cookie_header(route.cookies, cookies),
        )

    async def video(self, url: str, *, cookies: Mapping[str, str] | None = None) -> dict:
        return await self._view(url, cookies=cookies, include_ids=False)

    async def _view(
        self,
        url: str,
        *,
        cookies: Mapping[str, str] | None,
        include_ids: bool,
        include_cover: bool = False,
    ) -> dict:
        target, page = parse_reference(url)
        visited = set()
        while target.startswith("https://"):
            if target in visited or len(visited) >= _SHORT_HOPS:
                raise SuiError("SHORT_LINK_ERROR")
            visited.add(target)
            diagnostics.stage("short_link")
            result = await self._send("GET", target, short_link=True)
            location = result.headers.get("location")
            if not location or not result.is_redirect:
                raise SuiError("SHORT_LINK_ERROR")
            try:
                target, redirected_page = parse_reference(urljoin(target, location))
            except ValueError:
                raise SuiError("SHORT_LINK_ERROR") from None
            page = page or redirected_page

        diagnostics.stage("video_view")
        params = {"bvid": target} if target.startswith("BV") else {"aid": target[2:]}
        session_headers = _cookie_header(_SESSION, cookies)
        result = await self._send("GET", f"{_API}/view", params=params, headers=session_headers)
        return metadata(
            result.content,
            target,
            page or 1,
            session_sent=bool(session_headers),
            include_ids=include_ids,
            include_cover=include_cover,
        )

    async def _read(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
    ) -> bytes:
        """Internal read transport. Callers validate targets, never send CSRF credentials."""
        response = await self._send(
            "GET", url, params=params, headers=_cookie_header(_SESSION, cookies)
        )
        return response.content

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: dict | None = None,
        short_link: bool = False,
    ) -> httpx.Response:
        async with self._open(method, url, params=params, data=data, headers=headers) as response:
            if short_link and response.is_redirect:
                return response
            if not response.is_success:
                raise SuiError("HTTP_ERROR")
            await response.aread()
            return response

    @asynccontextmanager
    async def _open(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: dict | None = None,
        timeout: float = 20,
    ) -> AsyncIterator[httpx.Response]:
        # Transport directly: no environment proxy, redirect, cookie jar or client URL logging.
        request = httpx.Request(
            method,
            url,
            params=params,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
                "Referer": _WEB + "/",
                "Origin": _WEB,
                **(headers or {}),
            },
            extensions={"timeout": httpx.Timeout(15).as_dict()},
        )
        try:
            async with asyncio.timeout(timeout):
                scope = (
                    nullcontext(self._pool)
                    if self._pool is not None
                    else (self._transport or httpx.AsyncHTTPTransport(trust_env=False))
                )
                async with scope as transport:
                    diagnostics.sending()
                    response = await transport.handle_async_request(request)
                    response.request = request
                    diagnostics.http_status(
                        response.status_code, response.headers.get("retry-after")
                    )
                    try:
                        if response.status_code in {412, 429}:
                            raise SuiError("RATE_LIMITED")
                        if response.status_code == 403:
                            raise SuiError("ACCESS_DENIED")
                        yield response
                    finally:
                        await response.aclose()
        except (httpx.TimeoutException, TimeoutError):
            raise SuiError("NETWORK_TIMEOUT") from None
        except (httpx.HTTPError, OSError):
            raise SuiError("NETWORK_ERROR") from None
