"""The model receives a numbered JPEG and its manifest through MCP, not a path."""

import asyncio
import base64
from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.types import CallToolResult

from suibili import app, cover_links, mcp_access, server
from suibili.contracts import ReadingApi, SuiError
from suibili.cover_links import CoverLinks
from suibili.covers import render
from suibili.network import Api, Network

BV = [f"BV{i:010}" for i in range(1, 11)]
URL = "https://i0.hdslb.com/bfs/archive/"


def url(number):
    return URL + f"{number:040d}.jpg"


def jpeg(color, size=(320, 180)):
    from PIL import Image

    data = BytesIO()
    Image.new("RGB", size, color).save(data, format="JPEG")
    return data.getvalue()


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    calls = []

    def handle(req):
        assert req.method == "GET" and not ({"cookie", "authorization"} & set(req.headers))
        calls.append(req)
        if req.url.host == "api.bilibili.com":
            assert req.url.path == "/x/web-interface/view"
            bvid = req.url.params["bvid"]
            i = BV.index(bvid) + 1
            data = dict(
                bvid=bvid,
                aid=i,
                title="示例",
                owner={"name": "作者"},
                pages=[dict(cid=1, part="P1", duration=10)],
                pic=url(i) if i != 10 else "https://outside.invalid/private-token.jpg",
            )
            return httpx.Response(200, json={"code": 0, "data": data})
        assert req.url.host == "i0.hdslb.com"
        i = int(req.url.path.split("/")[-1].split(".")[0])
        if i == 2:
            return httpx.Response(302, headers={"Location": "https://outside.invalid"})
        if i == 4:
            return httpx.Response(200, content=b"html error")
        if i == 5:
            return httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
        size = (960, 540) if "@960w" in req.url.path else (320, 180)
        return httpx.Response(200, content=jpeg("red" if i == 1 else "blue", size))

    monkeypatch.setattr(app, "Network", lambda: Network(transport=httpx.MockTransport(handle)))
    return server.make_server(), calls


async def covers(service, ids, scopes=("media",)):
    with mcp_access.override(frozenset(scopes)):
        result = await service.call_tool("bili_covers", {"bvids": ids})
    assert isinstance(result, CallToolResult)
    return result


def picture(reply):
    from PIL import Image

    assert [block.type for block in reply.content] == ["text", "image"]
    data = reply.content[1]
    assert data.mimeType == "image/jpeg"
    assert data.data[:40] not in str(reply.structuredContent)
    assert "private-token" not in str(reply.structuredContent)
    with Image.open(BytesIO(base64.b64decode(data.data))) as image:
        assert image.format == "JPEG"
        return image.convert("RGB")


async def test_single_cover_is_larger_and_uses_prior_link(service):
    mcp, calls = service
    _, video = await mcp.call_tool("bili_video", {"url": BV[0]})
    assert video["cover_url"] == url(1) and len(calls) == 1
    reply = await covers(mcp, [BV[0]])
    assert len(calls) == 2 and "@960w" in calls[-1].url.path
    assert reply.structuredContent["mode"] == "single"
    assert reply.structuredContent["items"] == [
        {"index": 1, "bvid": BV[0], "cover_url": url(1), "status": "ok"}
    ]
    assert picture(reply).size == (960, 540)


async def test_session_cache_separates_renditions_and_still_requires_media_permission(service):
    mcp, calls = service
    for _ in range(2):
        assert picture(await covers(mcp, BV[:1] * 2)).size == (670, 232)
        assert picture(await covers(mcp, BV[:1])).size == (960, 540)
    denied = await covers(mcp, BV[:1], scopes=())
    assert denied.structuredContent == {"error": "ACCESS_DENIED"}
    assert len(calls) == 3  # Anonymous detail, thumbnail, large.
    assert "@320w_180h_1c" in calls[1].url.path and "@960w" in calls[2].url.path
    await covers(server.make_server(), BV[:1])
    assert len(calls) == 5  # A different server needs its own detail and image.


async def test_updated_or_missing_link_takes_priority_over_cached_image():
    from PIL import Image

    links = CoverLinks()
    api = AsyncMock(spec=ReadingApi)
    api.cover.side_effect = [jpeg("red"), jpeg("blue")]
    for number, channel in [(1, 0), (2, 2)]:
        links.remember({"bvid": BV[0], "cover_url": url(number)})
        result = await render(api, BV[:1], links)
        with Image.open(BytesIO(result["jpeg"])) as image:
            assert image.getpixel((160, 90))[channel] > 220
    missing = {"bvid": BV[0], "cover_url": None}
    links.remember(missing)
    api.detail.return_value = missing
    result = await render(api, BV[:1], links)
    assert "jpeg" not in result and result["items"][0]["status"] == "unavailable"
    api.detail.assert_awaited_once_with(BV[0])


async def test_repeated_image_reads_do_not_renew_metadata(service, monkeypatch):
    mcp, calls = service
    for now in (0, 240, 301):
        monkeypatch.setattr("suibili.cover_links.monotonic", lambda now=now: now)
        reply = await covers(mcp, BV[:2])
        assert reply.structuredContent["items"][0]["status"] == "ok"
    # Expiry is measured from metadata, regardless of successful or failed image reads.
    assert [r.url.params["bvid"] for r in calls if r.url.host == "api.bilibili.com"] == BV[:2] * 2
    # Reuse the valid thumbnail at t=240 but retry the failed one on every call.
    assert len([r for r in calls if r.url.host == "i0.hdslb.com"]) == 5


def test_explicitly_missing_link_invalidates_cached_url():
    links = CoverLinks()
    links.remember({"bvid": BV[0], "cover_url": url(1)})
    links.remember({"items": [{"bvid": BV[0], "cover_url": None}]})
    assert links.get(BV[0]) is None


def test_cached_page_keeps_original_age_and_cannot_reinstate_replaced_or_missing_links(monkeypatch):
    now = 240
    monkeypatch.setattr(cover_links, "monotonic", lambda: now)
    links = CoverLinks()
    links.remember({"bvid": BV[0], "cover_url": url(5)})
    links.remember({"bvid": BV[1], "cover_url": None})
    page = [{"bvid": bv, "cover_url": url(1)} for bv in BV[:3]]
    result = links.remember({"items": [cover_links.observed(row, 0) for row in page]})
    assert result == {"items": page}
    assert [links.get(bv) for bv in BV[:3]] == [url(5), None, url(1)]
    now = 300
    assert [links.get(bv) for bv in BV[:3]] == [url(5), None, None]


def test_older_page_cannot_restore_a_cleared_cover_after_eviction(monkeypatch):
    monkeypatch.setattr(cover_links, "monotonic", lambda: 240)
    links = CoverLinks()
    old = cover_links.observed({"bvid": BV[0], "cover_url": url(1)}, 100)
    links.remember({"bvid": BV[0], "cover_url": None})
    links.remember({"items": [{"bvid": f"BV{i:010}", "cover_url": None} for i in range(2, 130)]})
    links.remember({"items": [old]})
    assert links.get(BV[0]) is None


def test_unrelated_missing_covers_do_not_displace_existing_links():
    links = CoverLinks()
    links.remember({"bvid": BV[0], "cover_url": url(1)})
    links.remember({"items": [{"bvid": f"BV{i:010}", "cover_url": None} for i in range(2, 130)]})
    assert links.get(BV[0]) == url(1)


def test_replayed_list_retains_newer_link_for_its_own_video_when_cache_is_full(monkeypatch):
    monkeypatch.setattr(cover_links, "monotonic", lambda: 240)
    links = CoverLinks()
    links.remember({"bvid": BV[0], "cover_url": url(2)})
    links.remember({"bvid": BV[1], "cover_url": url(3)})
    stale = cover_links.observed({"bvid": BV[0], "cover_url": url(1)}, 100)
    others = [{"bvid": f"BV{i:010}", "cover_url": url(i)} for i in range(3, 130)]
    links.remember({"items": [stale, *others]})
    assert links.get(BV[0]) == url(2)


async def test_render_only_needs_reading_api_and_fetches_duplicate_once():
    api = AsyncMock(spec=ReadingApi)
    api.detail.return_value = {"bvid": BV[0], "cover_url": url(1)}
    api.cover.return_value = jpeg("red")
    result = await render(api, [BV[0], BV[0]], CoverLinks())
    api.detail.assert_awaited_once_with(BV[0])
    api.cover.assert_awaited_once_with("i0/" + f"{1:040d}.jpg", large=False)
    assert [item["index"] for item in result["items"]] == [1, 2]
    assert all(item["status"] == "ok" for item in result["items"])


@pytest.fixture
def shared_cover_api():
    api = AsyncMock(spec=ReadingApi)

    async def detail(bv):
        await asyncio.sleep(0)
        return {"bvid": bv, "cover_url": url(1)}

    async def cover(key, *, large):
        await asyncio.sleep(0)  # Overlap readers of the same pending download.
        return jpeg("red")

    api.detail.side_effect = detail
    api.cover.side_effect = cover
    return api


async def test_one_shared_cover_for_distinct_videos_across_sheets(shared_cover_api):
    from PIL import Image

    api = shared_cover_api
    links = CoverLinks()
    links.remember({"items": [{"bvid": bv, "cover_url": url(1)} for bv in BV[:8]]})
    result = await render(api, BV, links)
    assert api.detail.await_count == 2
    assert api.cover.await_count == 1
    assert result["items"] == [
        {"index": i, "bvid": bv, "cover_url": url(1), "status": "ok"} for i, bv in enumerate(BV, 1)
    ]
    assert result["sheets"] == [{"first": 1, "last": 9}, {"first": 10, "last": 10}]
    assert len(result["jpegs"]) == 2
    for data in result["jpegs"]:
        with Image.open(BytesIO(data)) as image:
            assert image.getpixel((160, 90))[0] > 220


async def test_overlapping_calls_in_one_session_share_pending_details_and_cover(shared_cover_api):
    links = CoverLinks()
    api = shared_cover_api
    results = await asyncio.gather(render(api, BV[:1], links), render(api, BV[:1], links))
    assert [r["items"][0]["status"] for r in results] == ["ok", "ok"]
    assert (api.detail.await_count, api.cover.await_count) == (1, 1)


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (None, "unavailable"),
        (b"html", "unavailable"),
        (SuiError("NETWORK_ERROR"), "NETWORK_ERROR"),
        (SuiError("RATE_LIMITED"), "RATE_LIMITED"),
    ],
)
async def test_failed_shared_cover_retries_only_on_next_call(failure, status):
    api = AsyncMock(spec=ReadingApi)
    links = CoverLinks()
    links.remember({"items": [{"bvid": bv, "cover_url": url(1)} for bv in BV]})
    api.cover.side_effect = [failure, jpeg("blue")]
    first = await render(api, BV, links)
    assert api.cover.await_count == 1 and "jpegs" not in first
    assert [row["status"] for row in first["items"]] == [status] * len(BV)
    for _ in range(2):
        result = await render(api, BV, links)
        assert all(row["status"] == "ok" for row in result["items"])
    assert api.cover.await_count == 2 and not api.detail.await_count


async def test_static_cover_port_is_anonymous_even_for_an_authenticated_api():
    def handle(request):
        assert "cookie" not in request.headers
        assert str(request.url) == url(1) + "@960w.webp"
        return httpx.Response(200, content=b"ok")

    api = Api(Network(transport=httpx.MockTransport(handle)), {"SESSDATA": "mock"})
    assert await api.cover(url(1), large=True) is None
    assert await api.cover("i0/" + f"{1:040d}.jpg", large=True) == b"ok"


async def test_contact_sheet_preserves_failed_slots_and_mapping(service):
    mcp, calls = service
    result = await covers(mcp, BV[:9])
    rows = result.structuredContent["items"]
    assert result.structuredContent["mode"] == "grid"
    assert [r["bvid"] for r in rows] == BV[:9]
    assert [r["index"] for r in rows] == list(range(1, 10))
    assert [r["status"] == "ok" for r in rows] == [
        True,
        False,
        True,
        False,
        False,
        True,
        True,
        True,
        True,
    ]
    assert all(bv in result.content[0].text for bv in BV[:9])
    assert len(calls) == 18 and all(req.url.host != "outside.invalid" for req in calls)
    image = picture(result)
    assert 960 <= image.width <= 1100 and 540 <= image.height <= 760
    assert image.getpixel((164, 90))[0] > 220 and image.getpixel((816, 90))[2] > 220
    assert image.getpixel((485, 90))[2] < 220
    assert image.getpixel((164, 315))[0] < 200
    assert all("@320w_180h_1c" in r.url.path for r in calls if r.url.host == "i0.hdslb.com")


async def test_unusable_covers_have_no_fake_image(service):
    mcp, calls = service
    reply = await covers(mcp, [BV[9]])
    assert [b.type for b in reply.content] == ["text"]
    assert reply.structuredContent["items"][0]["status"] != "ok"
    assert len(calls) == 1 and "private-token" not in str(reply)


async def test_media_grant_and_input_bounds_before_network(service):
    mcp, calls = service
    denied = await covers(mcp, BV[:1], scopes=("favorites",))
    assert denied.structuredContent == {"error": "ACCESS_DENIED"}
    for ids in ([], ["https://example.invalid"], [BV[0], "bad"], [*BV, "bad"]):
        invalid = await covers(mcp, ids)
        assert invalid.structuredContent == {"error": "INVALID_REQUEST"}
    assert not calls


async def test_default_search_page_renders_numbered_continuation_sheets(service, monkeypatch):
    from PIL import Image, ImageDraw

    numbers = []
    original = ImageDraw.ImageDraw.text

    def draw(self, xy, text, *args, **kw):
        if str(text).isdigit():
            numbers.append(int(text))
        return original(self, xy, text, *args, **kw)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", draw)

    mcp, calls = service
    # One default search page. Position 10 repeats the first video; the
    # earlier unavailable slots must not renumber or drop that last entry.
    reply = await covers(mcp, BV[:9] + [BV[0]])
    assert [block.type for block in reply.content] == ["text", "image", "image"]
    payload = reply.structuredContent
    assert [row["index"] for row in payload["items"]] == list(range(1, 11))
    assert payload["sheets"] == [{"first": 1, "last": 9}, {"first": 10, "last": 10}]
    assert payload["items"][9]["bvid"] == BV[0]
    assert len(calls) == 18
    assert all(block.data[:40] not in str(payload) for block in reply.content[1:])
    with Image.open(BytesIO(base64.b64decode(reply.content[2].data))) as image:
        assert image.size == (340, 232)
        assert image.getpixel((160, 90))[0] > 220
    assert numbers == list(range(1, 11))


async def test_cover_page_without_any_usable_images_does_not_shift_later_numbers(service):
    mcp, calls = service
    reply = await covers(mcp, [BV[9]] * 9 + BV[:9] + [BV[2]])
    assert [b.type for b in reply.content] == ["text", "image", "image"]
    assert reply.structuredContent["sheets"] == [
        {"first": 10, "last": 18},
        {"first": 19, "last": 19},
    ]
    assert [r["status"] for r in reply.structuredContent["items"][:9]] == ["unavailable"] * 9
    assert len(calls) == 19


async def test_cover_limit_stops_network_across_sheets():
    api = AsyncMock(spec=ReadingApi)
    api.detail.side_effect = SuiError("RATE_LIMITED")
    data = await render(api, [f"BV{i:010}" for i in range(103)], CoverLinks())
    assert [r["status"] for r in data["items"]] == ["RATE_LIMITED"] * 103
    assert api.detail.await_count == 1 and not api.cover.await_count
    assert "jpeg" not in data and "jpegs" not in data


async def test_covers_for_one_large_list_never_refetch_known_metadata():
    # One response can now span multiple upstream pages. Fetching one missing
    # URL should not evict the remaining known rows as sheets are produced.
    rows = [{"bvid": f"BV{i:010}", "cover_url": url(i) if i else None} for i in range(161)]
    links = CoverLinks()
    links.remember({"items": rows})
    api = AsyncMock(spec=ReadingApi)

    async def detail(bv):
        return {"bvid": bv, "cover_url": url(int(bv[2:]))}

    api.detail.side_effect = detail
    api.cover.return_value = jpeg("blue")
    result = await render(api, [row["bvid"] for row in rows], links)
    assert len(result["jpegs"]) == 18
    assert result["sheets"][-1] == {"first": 154, "last": 161}
    assert api.detail.await_count == 1
    api.detail.assert_awaited_once_with(rows[0]["bvid"])


@pytest.mark.parametrize("known", [0, 32])
async def test_repeated_batch_preserves_fallback_and_previously_known_links(known):
    ids = [f"BV{i:010}" for i in range(161)]
    links = CoverLinks()
    if known:
        # An older list contains some of this request's BVs, plus unrelated rows.
        initial = ids[:known] + [f"BV{i:010}" for i in range(200, 296)]
        links.remember({"items": [{"bvid": bv, "cover_url": url(1)} for bv in initial]})
    api = AsyncMock(spec=ReadingApi)
    api.detail.side_effect = lambda bv: {"bvid": bv, "cover_url": url(1)}
    api.cover.return_value = jpeg("blue")
    await render(api, ids, links)
    assert api.detail.await_count == 161 - known
    api.detail.reset_mock()
    await render(api, ids, links)
    assert api.detail.await_count == 0 and api.cover.await_count == 1


async def test_cross_sheet_alias_and_repeated_batch_under_image_cache_pressure():
    # The batch is one image larger than the session cache. The last video
    # reuses the first one's thumbnail after the cached copy was evicted.
    rows = [{"bvid": f"BV{i:010}", "cover_url": url(i % 129)} for i in range(130)]
    links = CoverLinks()
    links.remember({"items": rows})
    api = AsyncMock(spec=ReadingApi)
    api.cover.return_value = jpeg("red")
    for expected_downloads in (129, 1):
        api.cover.reset_mock()
        result = await render(api, [row["bvid"] for row in rows], links)
        assert api.cover.await_count == expected_downloads
        assert result["sheets"][-1] == {"first": 127, "last": 130}
        assert all(row["status"] == "ok" for row in result["items"])
