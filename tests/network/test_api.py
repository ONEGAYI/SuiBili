"""离线验收：真实多 P、账号权限、匿名 WBI 取键以及字幕/弹幕隔离。"""

import logging
import zlib

import httpx
import pytest

from suibili.contracts import SuiError
from suibili.network import Api, Network

pytestmark = pytest.mark.asyncio
TICKET = {"SESSDATA": "test-session", "bili_jct": "not-sent"}
BV = "BV1EygA6KExn"
HOST = "api.bilibili.com"
NAV = "/x/web-interface/nav"
WBI = {
    "code": -101,
    "data": {
        "wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        }
    },
}


def api_for(handler, cookies=TICKET):
    return Api(Network(transport=httpx.MockTransport(handler)), cookies=cookies)


def offline(_):
    pytest.fail("unexpected request")


async def test_favorite_ids_requires_explicit_data_even_for_empty_folder():
    replies = iter([{"code": 0, "data": None}, {"code": 0}])
    api = api_for(lambda req: httpx.Response(200, json=next(replies)))
    assert await api.get("favorite_ids", media_id=10, platform="web") == {"medias": None}
    with pytest.raises(SuiError) as exc:
        await api.get("favorite_ids", media_id=10, platform="web")
    assert exc.value.code == "BAD_RESPONSE"


async def test_internal_detail_keeps_part_identifiers_but_video_does_not():
    calls = []

    def handle(req):
        calls.append(req)
        if req.url.host == "b23.tv":
            return httpx.Response(
                302, headers={"location": f"https://www.bilibili.com/video/{BV}?p=2"}
            )
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "bvid": BV,
                    "aid": 100,
                    "title": "课程",
                    "owner": {"name": "老师", "mid": 77},
                    "pages": [
                        {"cid": 12, "page": 1, "duration": 32, "part": "第一讲"},
                        {"cid": 38, "page": 2, "duration": 45, "part": "第二讲"},
                    ],
                },
            },
        )

    net = Network(transport=httpx.MockTransport(handle))
    api = Api(net, TICKET)
    result = await api.detail("https://b23.tv/clip")
    public = await net.video(BV + "?p=2")
    assert result == {**public, "mid": 77, "aid": 100}
    assert result["cid"] == 38 and result["page"] == 2
    assert "mid" not in public and "aid" not in public
    assert [r.headers.get("cookie") for r in calls] == [None, "SESSDATA=test-session", None]


_PRIVATE = [
    ("profile", NAV, {}),
    (
        "history",
        "/x/web-interface/history/cursor",
        {"ps": 30, "type": "archive", "max": 73, "business": "archive", "view_at": 41999},
    ),
    ("toview", "/x/v2/history/toview/web", {}),
    ("folders", "/x/v3/fav/folder/created/list-all", {"up_mid": 100}),
    (
        "favorites",
        "/x/v3/fav/resource/list",
        {"media_id": 10, "ps": 20, "pn": 1, "platform": "web"},
    ),
]


@pytest.mark.parametrize("endpoint,path,params", _PRIVATE)
async def test_private_routes_require_session_and_send_only_ticket(endpoint, path, params):
    def handle(req):
        assert req.url.host == HOST and req.url.path == path
        assert dict(req.url.params) == {k: str(v) for k, v in params.items()}
        assert req.headers.get("cookie") == "SESSDATA=test-session"
        return httpx.Response(200, json={"code": 0, "data": {"list": []}})

    api = api_for(offline, {"bili_jct": "not-a-ticket"})
    assert not api.authenticated
    with pytest.raises(SuiError, match="^LOGIN_REQUIRED$"):
        await api.get(endpoint, **params)

    authenticated = api_for(handle)
    assert authenticated.authenticated
    assert await authenticated.get(endpoint, **params) == {"list": []}


@pytest.mark.parametrize(
    "endpoint,path,params,session",
    [
        ("player", "/x/player/wbi/v2", {"bvid": BV, "cid": 38, "aid": 100}, True),
        (
            "summary",
            "/x/web-interface/view/conclusion/get",
            {"bvid": BV, "cid": 38, "up_mid": 77},
            True,
        ),
        (
            "search",
            "/x/web-interface/wbi/search/type",
            {
                "search_type": "video",
                "keyword": "课 件!",
                "order": "totalrank",
                "page": 1,
                "page_size": 20,
            },
            False,
        ),
        (
            "uploads",
            "/x/space/wbi/arc/search",
            {"mid": 77, "ps": 20, "pn": 1, "order": "pubdate"},
            False,
        ),
        (
            "comments",
            "/x/v2/reply/wbi/main",
            {
                "oid": 100,
                "type": 1,
                "mode": 2,
                "pagination_str": '{"offset":""}',
                "plat": 1,
                "seek_rpid": "",
                "web_location": "1315875",
            },
            True,
        ),
    ],
)
async def test_wbi_requests_sign_exact_query_and_reuse_only_public_keys(
    endpoint, path, params, session
):
    calls = []

    def handle(req):
        calls.append(req)
        assert req.url.host == HOST and req.url.scheme == "https"
        if req.url.path == NAV:
            assert "cookie" not in req.headers
            return httpx.Response(200, json=WBI)
        assert req.url.path == path
        assert req.headers.get("cookie") == ("SESSDATA=test-session" if session else None)
        fields = dict(req.url.params)
        assert fields.pop("wts").isdigit()
        assert len(fields.pop("w_rid")) == 32
        assert fields == {k: str(v).rstrip("!") for k, v in params.items()}
        if endpoint == "search":
            assert b"%20" in req.url.query
        return httpx.Response(200, json={"code": 0, "data": {"count": 3}})

    api = api_for(handle)
    for _ in range(2):
        assert await api.get(endpoint, **params) == {"count": 3}
    assert [req.url.path for req in calls] == [NAV, path, path]


@pytest.mark.parametrize(
    "endpoint,path,params,session",
    [
        ("popular", "/x/web-interface/popular", {"ps": 20, "pn": 1}, False),
        ("replies", "/x/v2/reply", {"type": 1, "oid": 100, "sort": 0, "ps": 20, "pn": 1}, True),
    ],
)
async def test_unsigned_reads(endpoint, path, params, session):
    def handle(req):
        assert req.url.host == HOST and req.url.path == path
        assert req.headers.get("cookie") == ("SESSDATA=test-session" if session else None)
        assert dict(req.url.params) == {k: str(v) for k, v in params.items()}
        return httpx.Response(200, json={"code": 0})

    assert await api_for(handle).get(endpoint, **params) == {}


@pytest.mark.parametrize(
    "endpoint,params",
    [
        ("https://example.org/", {}),
        ("refresh", {}),
        ("history", {"url": "bad"}),
        ("search", {"keyword": "demo", "w_rid": "ignored"}),
        ("comments", {"oid": []}),
    ],
)
async def test_not_a_general_http_client(endpoint, params):
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await api_for(offline).get(endpoint, **params)


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"code": -101}, "SESSION_EXPIRED"),
        ({"code": -403}, "ACCESS_DENIED"),
        ({"code": -352}, "RATE_LIMITED"),
        ({"code": 100, "message": "private"}, "BAD_RESPONSE"),
        ({"code": False}, "BAD_RESPONSE"),
        ({"code": 0, "data": [42]}, "BAD_RESPONSE"),
    ],
)
async def test_auth_and_shape_errors_do_not_collapse_to_empty_success(body, expected):
    api = api_for(lambda req: httpx.Response(200, json=body))
    with pytest.raises(SuiError, match=f"^{expected}$"):
        await api.get("toview")


async def test_signing_requires_valid_key_material():
    def handle(req):
        assert req.url.path == NAV
        return httpx.Response(200, json={"code": -101, "data": {"wbi_img": {}}})

    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        await api_for(handle).get("player", bvid=BV, cid=38, aid=100)


async def test_wbi_player_matches_fixed_protocol_vector(monkeypatch):
    # Public upstream example keys with a fixed timestamp and synthetic player parameters.
    monkeypatch.setattr("suibili.network.wbi.time.time", lambda: 1702204169)

    def handle(req):
        if req.url.path == NAV:
            return httpx.Response(200, json=WBI)
        assert req.url.query == (
            b"aid=100&bvid=BV1EygA6KExn&cid=38&wts=1702204169"
            b"&w_rid=20544a1e8750dcfca960a102e0ee4133"
        )
        return httpx.Response(200, json={"code": 0})

    assert await api_for(handle).get("player", bvid=BV, cid=38, aid=100) == {}


@pytest.mark.parametrize(
    "url",
    [
        "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/test.json?auth_key=fake-key",
        "https://i0.hdslb.com/bfs/subtitle/abc.json?token=fake-key",
    ],
)
async def test_subtitle_anonymous_and_preserves_signed_query(url, caplog):
    def handle(req):
        assert req.url.scheme == "https" and "cookie" not in req.headers
        assert "fake-key" in str(req.url)
        return httpx.Response(200, json={"body": [{"from": 1}]})

    with caplog.at_level(logging.DEBUG):
        assert await api_for(handle).subtitle(url) == {"body": [{"from": 1}]}
    assert "fake-key" not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "http://aisubtitle.hdslb.com/bfs/ai_subtitle/a.json",
        "https://example.org/bfs/subtitle/a.json",
        "https://i0.hdslb.com:8080/bfs/subtitle/a.json",
        "https://name@i0.hdslb.com/bfs/subtitle/a.json",
        "https://i0.hdslb.com/bfs/subtitle/../other",
        "https://i0.hdslb.com/bfs/subtitle/%2e%2e/other",
        "https://i0.hdslb.com/not-a-subtitle/a.json",
        "https://i0.hdslb.com/bfs/subtitle/a.json#fragment",
    ],
)
async def test_subtitle_rejects_unapproved_urls_locally(url):
    with pytest.raises(SuiError, match="^SUBTITLE_UNAVAILABLE$"):
        await api_for(offline).subtitle(url)


async def test_subtitle_never_follows_redirect():
    def handle(req):
        assert req.url.host == "i0.hdslb.com"
        return httpx.Response(302, headers={"location": "https://example.org/"})

    with pytest.raises(SuiError, match="^HTTP_ERROR$"):
        await api_for(handle).subtitle("https://i0.hdslb.com/bfs/subtitle/a.json")


@pytest.mark.parametrize("wbits", [15, -15])
async def test_danmaku_decodes_deflate_without_credentials(wbits):
    xml = b"<i><d>sample</d></i>"

    def handle(req):
        assert str(req.url) == "https://comment.bilibili.com/38.xml"
        assert "cookie" not in req.headers
        raw = zlib.compress(xml, wbits=wbits)
        return httpx.Response(
            200, headers={"content-encoding": "deflate"}, stream=httpx.ByteStream(raw)
        )

    assert await api_for(handle).danmaku(38) == xml


@pytest.mark.parametrize("cid", [0, -1, True, "42"])
async def test_danmaku_requires_positive_integer(cid):
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await api_for(offline).danmaku(cid)
