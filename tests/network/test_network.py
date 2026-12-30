"""Offline boundary tests. No Bilibili account or external requests."""

import logging
from urllib.parse import parse_qs

import httpx
import pytest

from suibili.contracts import SuiError
from suibili.network import Network

pytestmark = pytest.mark.asyncio

BV = "BV1EygA6KExn"
VIEW = "https://api.bilibili.com/x/web-interface/view"
PASSPORT = "https://passport.bilibili.com/x/passport-login/web"
COOKIES = {"SESSDATA": "session%2Bx", "bili_jct": "csrf", "other": "unrelated"}
PATH = "ab" * 128
REFRESH = {"csrf": "csrf", "refresh_csrf": "next", "source": "main_web", "refresh_token": "token"}


def metadata():
    return {
        "code": 0,
        "data": {
            "bvid": BV,
            "aid": 42,
            "title": "课程",
            "pic": "//i1.hdslb.com/bfs/archive/" + "b" * 40 + ".jpg",
            "owner": {"name": "老师", "mid": 100},
            "duration": 200,
            "pages": [
                {"page": 1, "cid": 7, "part": "开始", "duration": 60},
                {"page": 2, "cid": 8, "part": "后续", "duration": 140},
            ],
            "secret": "not for MCP",
        },
    }


@pytest.mark.parametrize(
    "endpoint, url, params, data, cookie_names",
    [
        ("qr_start", PASSPORT + "/qrcode/generate", None, None, set()),
        ("qr_poll", PASSPORT + "/qrcode/poll", {"qrcode_key": "poll-secret"}, None, set()),
        ("fingerprint", "https://api.bilibili.com/x/frontend/finger/spi", None, None, set()),
        ("profile", "https://api.bilibili.com/x/web-interface/nav", None, None, {"SESSDATA"}),
        (
            "cookie_info",
            PASSPORT + "/cookie/info",
            {"csrf": "csrf"},
            None,
            {"SESSDATA", "bili_jct"},
        ),
        (
            "correspond:" + PATH,
            "https://www.bilibili.com/correspond/1/" + PATH,
            None,
            None,
            {"SESSDATA", "bili_jct"},
        ),
        ("refresh", PASSPORT + "/cookie/refresh", None, REFRESH, {"SESSDATA", "bili_jct"}),
        (
            "confirm",
            PASSPORT + "/confirm/refresh",
            None,
            {"csrf": "csrf", "refresh_token": "old"},
            {"SESSDATA", "bili_jct"},
        ),
    ],
)
async def test_auth_routes_are_fixed_and_isolated(
    endpoint, url, params, data, cookie_names, caplog
):
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(200, headers={"set-cookie": "sample=fake; Path=/"}, json={})

    net = Network(transport=httpx.MockTransport(handle))
    method = "POST" if data else "GET"
    with caplog.at_level(logging.INFO):
        result = await net.request(method, endpoint, params=params, data=data, cookies=COOKIES)
    assert result.cookies["sample"] == "fake"
    assert len(seen) == 1
    req = seen[0]
    assert req.method == method and str(req.url).split("?")[0] == url
    assert dict(req.url.params) == (params or {})
    assert parse_qs(req.content.decode()) == {k: [v] for k, v in (data or {}).items()}
    assert set(filter(None, req.headers.get("cookie", "").split("; "))) == {
        f"{key}={COOKIES[key]}" for key in cookie_names
    }
    assert all(value and value > 0 for value in req.extensions["timeout"].values())
    assert "poll-secret" not in caplog.text and "session%2Bx" not in caplog.text


@pytest.mark.parametrize(
    "method, endpoint, kwargs",
    [
        ("POST", "profile", {}),
        ("GET", "refresh", {}),
        ("GET", "https://example.org/api", {}),
        ("GET", "correspond:not-hex", {}),
        ("GET", "profile", {"params": {"csrf": "csrf"}}),
        ("POST", "confirm", {"data": REFRESH}),
        ("GET", "qr_poll", {}),
        ("GET", "profile", {"cookies": {"SESSDATA": "fake; other=unexpected"}}),
    ],
)
async def test_unknown_routes_and_unsafe_inputs_never_sent(method, endpoint, kwargs):
    net = Network(
        transport=httpx.MockTransport(lambda _: pytest.fail("invalid request dispatched"))
    )
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await net.request(method, endpoint, **kwargs)


async def test_authenticated_redirect_is_not_followed():
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(302, headers={"location": "https://example.org/"})

    net = Network(transport=httpx.MockTransport(handle))
    with pytest.raises(SuiError, match="^HTTP_ERROR$"):
        await net.request("GET", "profile", cookies=COOKIES)
    assert len(seen) == 1


@pytest.mark.parametrize(
    "url, query, page",
    [
        (BV, {"bvid": BV}, 1),
        ("av42", {"aid": "42"}, 1),
        ("https://www.bilibili.com/video/av42/?p=2&share_source=demo", {"aid": "42"}, 2),
        (f"https://m.bilibili.com/video/{BV}?p=2&t=123", {"bvid": BV}, 2),
        (f"{BV}?p=2", {"bvid": BV}, 2),
    ],
)
async def test_direct_video_returns_only_selected_part(url, query, page):
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(200, json=metadata())

    net = Network(transport=httpx.MockTransport(handle))
    video = await net.video(url)
    assert len(seen) == 1
    assert str(seen[0].url).split("?")[0] == VIEW and dict(seen[0].url.params) == query
    assert "cookie" not in seen[0].headers
    assert video == {
        "bvid": BV,
        "title": "课程",
        "cover_url": "https://i1.hdslb.com/bfs/archive/" + "b" * 40 + ".jpg",
        "uploader": "老师",
        "page": page,
        "part_title": "开始" if page == 1 else "后续",
        "duration_sec": 60 if page == 1 else 140,
        "cid": 7 if page == 1 else 8,
    }


async def test_short_link_uses_anonymous_hops_and_drops_tracking():
    seen = []

    def handle(req):
        seen.append(req)
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "/second", "set-cookie": "sample=fake"})
        if len(seen) == 2:
            return httpx.Response(
                301, headers={"location": f"https://www.bilibili.com/video/{BV}/?p=2"}
            )
        return httpx.Response(200, json=metadata())

    net = Network(transport=httpx.MockTransport(handle))
    assert (await net.video("https://b23.tv/first?share=demo", cookies=COOKIES))["cid"] == 8
    assert [str(req.url) for req in seen] == [
        "https://b23.tv/first",
        "https://b23.tv/second",
        f"{VIEW}?bvid={BV}",
    ]
    assert [req.headers.get("cookie") for req in seen] == [None, None, "SESSDATA=session%2Bx"]


@pytest.mark.parametrize("target", ["https://example.org/", "http://b23.tv/item", "/first", None])
async def test_unapproved_or_repeated_redirect_stops_before_next_fetch(target):
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(302, headers={"location": target} if target else {})

    net = Network(transport=httpx.MockTransport(handle))
    with pytest.raises(SuiError):
        await net.video("https://b23.tv/first", cookies=COOKIES)
    assert len(seen) == 1 and "cookie" not in seen[0].headers


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/video/" + BV,
        "https://b23.tv.example.org/short",
        "https://user@b23.tv/item",
        "https://b23.tv:8043/short",
        "file:///test",
        f"{BV}?p=0",
        f"{BV}?p=2&p=1",
        "av-12345",
        "",
    ],
)
async def test_invalid_urls_stay_offline(url):
    net = Network(transport=httpx.MockTransport(lambda _: pytest.fail("bad input reached network")))
    with pytest.raises(SuiError):
        await net.video(url, cookies=COOKIES)


@pytest.mark.parametrize(
    "cookies, expected",
    [
        (COOKIES, "SESSION_EXPIRED"),
        (None, "VIDEO_UNAVAILABLE"),
        ({"bili_jct": "csrf"}, "VIDEO_UNAVAILABLE"),
    ],
)
async def test_session_error_requires_a_sent_ticket(cookies, expected):
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(200, json={"code": -101, "message": "not for MCP"})

    net = Network(transport=httpx.MockTransport(handle))
    with pytest.raises(SuiError) as exc:
        await net.video(BV, cookies=cookies)
    assert len(seen) == 1
    assert ("cookie" in seen[0].headers) == (expected == "SESSION_EXPIRED")
    assert str(exc.value) == expected


@pytest.mark.parametrize(
    "payload, page, code",
    [
        (metadata(), 3, "INVALID_PAGE"),
        ({"code": 0, "data": {}}, 1, "BAD_RESPONSE"),
        ({"code": -404, "message": "private"}, 1, "VIDEO_UNAVAILABLE"),
        ({"code": -403, "message": "private"}, 1, "ACCESS_DENIED"),
        ({"code": 403, "message": "private"}, 1, "ACCESS_DENIED"),
        ({"code": -352, "message": "private"}, 1, "RATE_LIMITED"),
        (None, 1, "BAD_RESPONSE"),
    ],
)
async def test_no_silent_page_fallback_or_response_echo(payload, page, code):
    net = Network(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
    with pytest.raises(SuiError) as exc:
        await net.video(f"{BV}?p={page}", cookies=COOKIES)
    assert str(exc.value) == code


@pytest.mark.parametrize(
    "error, code", [(httpx.ReadTimeout, "NETWORK_TIMEOUT"), (httpx.ConnectError, "NETWORK_ERROR")]
)
async def test_transport_errors_are_sanitized(error, code):
    def handle(req):
        raise error("sensitive response", request=req)

    net = Network(transport=httpx.MockTransport(handle))
    with pytest.raises(SuiError) as exc:
        await net.video(BV, cookies=COOKIES)
    assert str(exc.value) == code and exc.value.__cause__ is None
