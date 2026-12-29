"""Offline library frames. No session data, image CDN or user profile."""

from types import SimpleNamespace

import httpx
import pytest

from suibili.contracts import SuiError
from suibili.desktop.live import Feed, thumbnail
from suibili.network import Network


async def test_scoped_paging_and_distinct_occurrences(monkeypatch):
    calls = []
    row = {
        "bvid": "BV0123456789",
        "duration_sec": 3601,
        "title": "视频",
        "uploader": "UP",
        "cover_key": None,
    }
    pages = [
        (
            [
                {"media_id": 8, "title": "夹", "media_count": 2},
                {"media_id": 9, "title": "夹", "media_count": 1},
            ],
            None,
        ),
        ([row], "opaque:2"),
        ([row | {"bvid": None}], None),
        ([row], None),
    ]

    async def call(tool, params):
        calls.append((tool, params))
        items, nxt = pages.pop(0)
        return SimpleNamespace(
            isError=False, structuredContent={"items": items, "next_cursor": nxt}
        )

    feed = Feed()
    await feed.collect(call, pause=0)
    assert all(t == "bili_list" and p["source"] == "favorites" for t, p in calls)
    assert calls[2][1]["cursor"] == "opaque:2"
    assert calls[3][1].get("cursor") is None
    assert calls[1][1]["include_cover"] is True
    view = feed.favorites(0)
    assert len(view["folders"]) == 2
    assert len({r["id"] for r in view["rows"]}) == 3
    assert view["rows"][0]["time"] == "1:00:01"
    assert view["rows"][1]["available"] is False
    assert len(feed.favorites(2)["rows"]) == 1
    assert "media_id" not in str(view) and "cover_key" not in str(view)


async def test_no_further_requests_after_throttle():
    called = []

    async def call(tool, params):
        called.append(1)
        return SimpleNamespace(isError=False, structuredContent={"error": "RATE_LIMITED"})

    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await Feed().collect(call, pause=0)
    assert called == [1]


async def test_image_scope_and_size():
    calls = []

    def send(req):
        assert req.method == "GET" and req.url.host == "i2.hdslb.com" and req.url.scheme == "https"
        assert "cookie" not in req.headers and "authorization" not in req.headers
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(302, headers={"location": "https://example.invalid"})
        return httpx.Response(200, content=b"x" * 400000, headers={"content-type": "image/webp"})

    net = Network(transport=httpx.MockTransport(send))
    key = "i2/" + ("b" * 40) + ".jpg"
    for invalid in ["https://evil.invalid", key + "?ticket", "i0/../../" + key, None]:
        assert await thumbnail(net, invalid) is None
    assert not calls
    for _ in range(2):
        assert await thumbnail(net, key) is None
    assert len(calls) == 2


def test_preview_has_no_approval_api():
    feed = Feed()
    assert not any(
        hasattr(feed, name) for name in ("prepare", "submit", "approve", "undo", "write")
    )
    assert feed.covers(["not-a-real-id"]) == {}
