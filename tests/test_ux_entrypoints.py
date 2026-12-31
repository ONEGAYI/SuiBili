"""CLI and MCP contracts at the eight workflow changes' shared boundaries."""

import sys
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from suibili import app, cli, diagnostics, explore, mcp_access, reading, server
from suibili.network import Network
from suibili.notes import index, service


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(app, "Network", Mock())
    return tmp_path


def test_cli_new_version_and_note_cursor(home, monkeypatch):
    for name, args, expected in (
        ("note", ["av123", "--new-version"], {"new_version": True}),
        (
            "find",
            ["课件", "--cursor", "resume", "--limit", "137"],
            {"cursor": "resume", "limit": 137},
        ),
    ):
        handler = AsyncMock(return_value={})
        monkeypatch.setattr(app, name, handler)
        monkeypatch.setattr(sys, "argv", ["suibili", name, *args])
        assert cli.main() == 0
        assert expected.items() <= handler.await_args.kwargs.items()


async def test_note_rejects_nonboolean_version_before_opening_the_account(home, monkeypatch):
    access = AsyncMock()
    monkeypatch.setattr(app, "_access", access)
    assert await app.note("av123", account=True, new_version="false") == {
        "error": "INVALID_REQUEST"
    }
    access.assert_not_awaited()


async def test_mcp_note_version_and_find_cursor_reach_library(home, monkeypatch):
    export = AsyncMock(return_value={"created": True})
    find = Mock(return_value={"items": [], "has_more": False, "next_cursor": None})
    monkeypatch.setattr(service, "export", export)
    monkeypatch.setattr(index, "search_page", find, raising=False)
    mcp = server.make_server()
    schema = {t.name: t.inputSchema["properties"] for t in await mcp.list_tools()}
    assert "new_version" in schema["bili_note"] and "cursor" in schema["bili_find"]
    with mcp_access.override(frozenset({"notes"})):
        _, data = await mcp.call_tool("bili_note", {"url": "av123", "new_version": True})
        assert data["created"] and export.await_args.kwargs["new_version"] is True
        _, data = await mcp.call_tool(
            "bili_find", {"query": "课件", "cursor": "resume", "limit": 130}
        )
        assert data == find.return_value
        find.assert_called_once_with(home / "notes" / "public", "课件", limit=130, cursor="resume")


async def test_mcp_separates_timeline_caches_by_login_source_and_service(home, monkeypatch):
    cookies = AsyncMock(return_value={"SESSDATA": "first-test"})
    monkeypatch.setattr(app.Session, "cookies", cookies)

    async def read(api, url, *, cache, **kwargs):
        assert "SESSDATA" not in str(cache)
        cache["example"] = cache.get("example", 0) + 1
        return {"hits": cache["example"]}

    monkeypatch.setattr(reading, "extract", read)
    monkeypatch.setattr(explore, "danmaku", read)
    mcp = server.make_server()

    async def hits(s, account=False, tool="bili_extract"):
        opts = {"url": "av123"}
        if account:
            opts["account"] = True
        _, data = await s.call_tool(tool, opts)
        return data

    assert await hits(mcp) == {"hits": 1}
    assert await hits(mcp) == {"hits": 2}
    assert await hits(mcp, tool="bili_danmaku") == {"hits": 1}
    assert await hits(server.make_server()) == {"hits": 1}
    with mcp_access.override(frozenset({"content"})):
        assert await hits(mcp, True) == {"hits": 1}
        assert await hits(mcp, True) == {"hits": 2}
        cookies.return_value = {"SESSDATA": "second-test"}
        assert await hits(mcp, True) == {"hits": 1}
        cookies.return_value = {}
        assert await hits(mcp, True) == {"error": "LOGIN_REQUIRED"}
    with mcp_access.override(frozenset()):
        assert await hits(mcp, True) == {"error": "ACCESS_DENIED"}
    assert await hits(mcp) == {"hits": 3}


async def test_partial_list_keeps_sealed_cursor_and_reports_throttle_in_logs(home, monkeypatch):
    cookies = AsyncMock(return_value={"SESSDATA": "session-only"})
    monkeypatch.setattr(app.Session, "cookies", cookies)

    starts = []

    def throttled(req):
        if req.url.path == "/x/web-interface/nav":
            return httpx.Response(200, json={"code": 0, "data": {"mid": 42, "isLogin": True}})
        if req.url.path == "/x/v3/fav/folder/created/list-all":
            folder = {"id": 11, "mid": 42, "attr": 2}
            return httpx.Response(200, json={"code": 0, "data": {"list": [folder]}})
        assert req.method == "GET" and req.url.path == "/x/v3/fav/resource/list"
        p = req.url.params
        size = int(p["ps"])
        start = (int(p["pn"]) - 1) * size
        starts.append(start)
        if len(starts) == 2:
            return httpx.Response(412)
        rows = [
            {"title": f"示例 {i}", "bvid": f"BV{i:010}"}
            for i in range(start, min(start + size, 24))
        ]
        return httpx.Response(
            200, json={"code": 0, "data": {"medias": rows, "has_more": start + size < 24}}
        )

    class Transport(httpx.MockTransport):
        opened = 0

        async def __aenter__(self):
            self.opened += 1
            return await super().__aenter__()

    transport = Transport(throttled)
    monkeypatch.setattr(app, "Network", lambda: Network(transport=transport))
    mcp = server.make_server()
    args = {"source": "favorites", "target": 11, "limit": 115}
    with mcp_access.override(frozenset({"favorites"})):
        _, page = await mcp.call_tool("bili_list", args)
        assert len(page["items"]) == 20 and page["partial_error"] == "RATE_LIMITED"
        assert page["next_cursor"] and "favorites:11:" not in str(page)
        assert starts == [0, 20]
        assert transport.opened == 1
        row = diagnostics.recent(home)[-1]
        assert (
            row["code"] == "RATE_LIMITED"
            and row["stage"] == "favorites"
            and row["http_status"] == 412
        )
        assert page["next_cursor"] not in str(row) and "session-only" not in str(row)
        _, tail = await mcp.call_tool("bili_list", dict(args, cursor=page["next_cursor"], limit=4))
        assert [r["title"] for r in page["items"] + tail["items"]] == [
            f"示例 {i}" for i in range(24)
        ]
        assert starts == [0, 20, 20] and tail["next_cursor"] is None
