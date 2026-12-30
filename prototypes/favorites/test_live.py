"""Offline library frames. No session data, image CDN or user profile."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from suibili.contracts import SuiError
from suibili.desktop.live import Feed, thumbnail
from suibili.network import Network


async def test_opening_preview_reads_only_directory_even_across_pages():
    calls = []
    pages = [
        (
            [
                {"media_id": 8, "title": "夹", "media_count": 20, "visibility": "public"},
                {"media_id": 9, "title": "夹", "media_count": 6, "visibility": "private"},
            ],
            "opaque:directory",
        ),
        ([{"media_id": 10, "title": "未标注", "media_count": None}], None),
    ]

    async def call(tool, params):
        calls.append((tool, params))
        items, nxt = pages.pop(0) if pages else ([], None)
        return SimpleNamespace(
            isError=False, structuredContent={"items": items, "next_cursor": nxt}
        )

    feed = Feed()
    await feed.collect(call, pause=0)
    view = feed.favorites(0)
    assert len(calls) == 2
    assert calls[1][1]["cursor"] == "opaque:directory"
    assert all(
        tool == "bili_list" and args["source"] == "favorites" and "target" not in args
        for tool, args in calls
    )
    assert view["rows"] == [] and view["done"] and not view["error"]
    assert [f["visibility"] for f in view["folders"]] == ["public", "private", None]
    assert [f["count"] for f in view["folders"]] == [20, 6, None]
    assert "media_id" not in str(view) and "opaque:" not in str(view)


async def idle(feed):
    async with asyncio.timeout(2):
        while not feed.favorites(0)["done"]:
            await asyncio.sleep(0)
    return feed.favorites(0)


@asynccontextmanager
async def preview(call):
    feed = Feed()
    task = asyncio.create_task(feed.serve(call, pause=0))
    try:
        await idle(feed)
        yield feed
    finally:
        feed.close()
        await asyncio.wait_for(task, 2)


async def test_scoped_paging_and_distinct_occurrences():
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
                {"media_id": 8, "title": "夹", "media_count": 1, "visibility": "private"},
                {"media_id": 9, "title": "夹", "media_count": 2, "visibility": "public"},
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

    async with preview(call) as feed:
        assert len(calls) == 1
        feed.favorites(0, {"slot": 1, "serial": 1})
        view = await idle(feed)
        assert len(calls) == 3
        assert [r["folder"] for r in view["rows"]] == [1, 1]
        assert view["folders"][1]["state"] == "complete"
        feed.favorites(2, {"slot": 0, "serial": 2})
        view = await idle(feed)
        assert len(feed.favorites(2)["rows"]) == 1
        assert len(calls) == 4
        assert feed.favorites(3, {"slot": 1, "serial": 3})["done"]
        assert len(calls) == 4
        for bad in [-1, 2, True, "8", 9]:
            with pytest.raises(ValueError):
                feed.favorites(0, {"slot": bad, "serial": 4})
    assert all(t == "bili_list" and p["source"] == "favorites" for t, p in calls)
    assert [p["target"] for t, p in calls[1:]] == [9, 9, 8]
    assert all(p["limit"] == 20 for _, p in calls[1:])
    assert calls[2][1]["cursor"] == "opaque:2"
    assert calls[3][1].get("cursor") is None
    assert calls[1][1]["include_cover"] is True
    assert len(view["folders"]) == 2
    assert len({r["id"] for r in view["rows"]}) == 3
    assert view["rows"][0]["time"] == "1:00:01"
    assert view["rows"][1]["available"] is False
    assert "media_id" not in str(view) and "cover_key" not in str(view)


def page(items, cursor=None, **extra):
    return SimpleNamespace(
        isError=False, structuredContent=dict(items=items, next_cursor=cursor, **extra)
    )


def video(title):
    return dict(bvid="BV0123456789", title=title, duration_sec=3, uploader="UP")


def directory():
    return page(
        [
            dict(media_id=35, title="公开", media_count=2, visibility="public"),
            dict(media_id=36, title="私密", media_count=1, visibility="private"),
        ]
    )


async def test_switch_and_pause_stop_pagination_and_ignore_late_bridge_calls():
    calls = []
    waiting, release = asyncio.Event(), asyncio.Event()

    async def call(tool, params):
        if "target" not in params:
            return directory()
        calls.append((params["target"], params.get("cursor")))
        if params["target"] == 36:
            return page([video("另一个夹")])
        if "cursor" not in params:
            return page([video("首页")], "next")
        if len(calls) == 2:
            waiting.set()
            await release.wait()
            return page([video("迟到的响应")], "unwanted")
        return page([video("续读")])

    async with preview(call) as feed:
        feed.favorites(0, {"slot": 0, "serial": 1})
        await asyncio.wait_for(waiting.wait(), 1)
        try:
            view = feed.favorites(0, {"slot": None, "serial": 3})
            assert view["done"] and view["folders"][0]["state"] == "paused"
            assert [r["title"] for r in view["rows"]] == ["首页"]
            assert feed.favorites(1, {"slot": 0, "serial": 2})["done"]
            feed.favorites(1, {"slot": 1, "serial": 4})
        finally:
            release.set()
        view = await idle(feed)
        assert [r["title"] for r in view["rows"]] == ["首页", "另一个夹"]
        feed.favorites(2, {"slot": 0, "serial": 5})
        view = await idle(feed)
        assert [r["title"] for r in view["rows"]] == ["首页", "另一个夹", "续读"]
    assert calls == [(35, None), (35, "next"), (36, None), (35, "next")]


async def test_no_further_requests_after_throttle():
    called = []

    async def call(tool, params):
        called.append(1)
        return SimpleNamespace(isError=False, structuredContent={"error": "RATE_LIMITED"})

    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await Feed().collect(call, pause=0)
    assert called == [1]


async def test_partial_throttle_preserves_page_and_only_explicit_retry_resumes():
    calls = []

    async def call(tool, params):
        if "target" not in params:
            return directory()
        calls.append((params["target"], params.get("cursor")))
        if len(calls) == 1:
            return page(
                [video("已失效视频") | {"invalid_candidate": True}],
                "next",
                partial_error="RATE_LIMITED",
            )
        return page([video("补齐")])

    async with preview(call) as feed:
        feed.favorites(0, {"slot": 0, "serial": 1})
        view = await idle(feed)
        assert calls == [(35, None)]
        assert view["error"] == "RATE_LIMITED" and feed.rate_limited
        assert view["rows"][0]["invalid"] and "next" not in str(view)
        assert feed.favorites(1, {"slot": 1, "serial": 2})["done"]
        assert feed.favorites(1, {"slot": 0, "serial": 3})["done"]
        feed.favorites(1, {"slot": 0, "serial": 4, "retry": True})
        view = await idle(feed)
        assert not feed.rate_limited and not view["error"]
        assert view["folders"][0]["state"] == "complete"
        assert [r["title"] for r in view["rows"]] == ["已失效视频", "补齐"]
        assert calls == [(35, None), (35, "next")]


@pytest.mark.parametrize("code", ["NETWORK_TIMEOUT", "RATE_LIMITED", "NETWORK_ERROR"])
async def test_read_error_is_visible_and_retry_does_not_duplicate_previous_pages(code):
    calls = []

    async def call(tool, params):
        if "target" not in params:
            return directory()
        calls.append(params.get("cursor"))
        if len(calls) == 1:
            return page([video("首页")], "opaque")
        if len(calls) == 2:
            if code == "NETWORK_ERROR":
                raise OSError("private diagnostic")
            return SimpleNamespace(isError=False, structuredContent={"error": code})
        return page([video("续页")])

    async with preview(call) as feed:
        feed.favorites(0, {"slot": 0, "serial": 1})
        view = await idle(feed)
        assert view["folders"][0]["error"] == code
        assert "private diagnostic" not in str(view)
        assert [r["title"] for r in view["rows"]] == ["首页"]
        assert feed.favorites(1, {"slot": 0, "serial": 2})["done"]
        feed.favorites(1, {"slot": 0, "serial": 3, "retry": True})
        view = await idle(feed)
        assert [r["title"] for r in view["rows"]] == ["首页", "续页"]
        assert not view["error"] and not view["folders"][0]["error"]
    assert calls == [None, "opaque", "opaque"]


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
