"""The model receives a numbered JPEG and its manifest through MCP, not a path."""

import base64
from io import BytesIO

import httpx
import pytest
from mcp.types import CallToolResult

from suibili import app, mcp_access, server
from suibili.network import Network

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
    for ids in ([], BV, ["https://example.invalid"], [BV[0], "bad"]):
        invalid = await covers(mcp, ids)
        assert invalid.structuredContent == {"error": "INVALID_REQUEST"}
    assert not calls
