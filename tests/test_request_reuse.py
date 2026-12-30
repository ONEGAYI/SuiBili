"""MCP integration tests for request reuse across calls. No login, network or disk data."""

from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from suibili import app, cover_links, mcp_access, server
from suibili.explore.search_flow import SearchFlow
from suibili.explore.search_types import Batch, Query
from suibili.favorite_drafts import Inbox

BV = "BV0000000001"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(app.Session, "cookies", AsyncMock(return_value={"SESSDATA": "sample-a"}))
    read = AsyncMock()
    monkeypatch.setattr(app.Api, "get", read)
    with mcp_access.override(frozenset({"content", "favorites", "favorite_proposals"})):
        service = server.make_server()

        async def call(name, **args):
            _, reply = await service.call_tool(name, args)
            assert "error" not in reply, reply.get("error")
            return reply

        yield call, read


@pytest.mark.parametrize("tool", ["bili_search", "bili_search_uploaders"])
async def test_mcp_resume_public_results_without_another_request(client, tool):
    call, read = client
    read.return_value = {
        "result": [
            {"mid": i, "uname": "名字", "bvid": f"BV{i:010}", "title": "作品"} for i in (1, 2, 3)
        ],
        "numPages": 1,
    }
    first = await call(tool, query="摄影", limit=1)
    rest = await call(tool, query="摄影", limit=5, cursor=first["next_cursor"])
    assert len(rest["items"]) == 2 and not rest["next_cursor"]
    assert read.await_count == 1
    await call(tool, query="摄影", limit=1)
    assert read.await_count == 2  # no cursor: explicit refresh


async def test_comments_share_only_the_current_reader_and_login(client, monkeypatch):
    call, read = client
    detail = AsyncMock(return_value={"bvid": BV, "cid": 55, "page": 1, "aid": 77})
    monkeypatch.setattr(app.Api, "detail", detail)
    read.return_value = {
        "cursor": {"is_end": True},
        "replies": [{"rpid": i, "content": {"message": str(i)}} for i in (1, 2, 3)],
    }
    anon = await call("bili_comments", url=BV, limit=1)
    private = await call("bili_comments", url=BV, limit=1, account=True)
    for account, first in ((False, anon), (True, private)):
        tail = await call(
            "bili_comments", url=BV, cursor=first["next_cursor"], limit=1, account=account
        )
        assert tail["items"][0]["text"] == "2"
    assert (detail.await_count, read.await_count) == (2, 2)
    app.Session.cookies.return_value = {"SESSDATA": "sample-b"}
    await call("bili_comments", url=BV, cursor=private["next_cursor"], account=True)
    assert (detail.await_count, read.await_count) == (3, 3)


async def test_search_collects_trusted_desk_hints_only_with_proposal_grant(client, monkeypatch):
    call, read = client

    async def serve(endpoint, **kwargs):
        return {
            "profile": {"mid": 42, "isLogin": True},
            "folders": {"list": [{"id": 21, "attr": 2, "title": "公开", "media_count": 1}]},
            "favorites": {
                "medias": [
                    {
                        "id": 22,
                        "type": 2,
                        "attr": 0,
                        "bvid": BV,
                        "title": "拍摄",
                        "upper": {"name": "讲师"},
                    }
                ],
                "has_more": False,
            },
        }[endpoint]

    read.side_effect = serve
    space = AsyncMock(return_value="account-" + "1" * 32)
    monkeypatch.setattr(app.Session, "note_space", space)
    seen = []
    remember = server.RecentFavorites.remember

    def watch(self, *args):
        remember(self, *args)
        seen.append(self.select(space.return_value, [SimpleNamespace(source=21, bvid=BV)]))

    monkeypatch.setattr(server.RecentFavorites, "remember", watch)
    with mcp_access.override(frozenset({"favorites"})):
        await call("bili_search", scopes=["favorites"], query="拍摄")
        assert not seen
        space.assert_not_awaited()
    result = await call("bili_search", scopes=["favorites"], query="拍摄")
    assert result["items"][0]["bvid"] == BV and "account-" not in str(result)
    assert seen and seen[-1]["0"][1]["page"] == 1
    assert seen[-1]["0"][1]["title"] == "拍摄"
    space.assert_awaited_once_with(expected_ticket="sample-a")


async def test_buffered_scope_does_not_erase_newer_cover_and_trigger_detail(monkeypatch):
    links = cover_links.CoverLinks()
    flow = SearchFlow()
    q = Query(scopes=("favorites",))
    page = Batch(
        [
            {"bvid": bv, "cover_url": None, "match": {"scope": "favorites", "media_id": 21}}
            for bv in ("BV0000000002", BV)
        ]
    )
    read = AsyncMock(return_value=page)
    first = await flow.run(q, read, limit=1)
    later = monotonic() + 1
    monkeypatch.setattr(cover_links, "monotonic", lambda: later)
    url = "https://i0.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg"
    links.remember({"bvid": BV, "cover_url": url})
    rest = links.remember(await flow.run(q, read, cursor=first["next_cursor"]))
    assert rest["items"][0]["bvid"] == BV and read.await_count == 1
    assert links.get(BV) == url


async def test_receipt_refreshes_old_directory_once_not_on_every_status_poll(client, monkeypatch):
    call, read = client
    pid = "d" * 32
    monkeypatch.setattr(app.Session, "note_space", AsyncMock(return_value="account-" + "a" * 32))
    receipt = dict(status="applied", results=["applied"])
    monkeypatch.setattr(Inbox, "status", lambda self, key: dict(id=key, **receipt))
    titles = ["一", "二", "三"]

    async def serve(endpoint, **kwargs):
        if endpoint == "profile":
            return {"mid": 42, "isLogin": True}
        if endpoint == "favorites":
            return {"medias": [], "has_more": False}
        assert endpoint == "folders"
        return {
            "list": [dict(id=i, title=t, attr=2, media_count=0) for i, t in enumerate(titles, 11)]
        }

    read.side_effect = serve
    first = await call("bili_list", source="favorites", limit=1)
    titles[1] = "二改名"
    await call("bili_fav_status", plan_id=pid)
    second = await call("bili_list", source="favorites", limit=1, cursor=first["next_cursor"])
    assert second["items"][0]["title"] == titles[1]
    await call("bili_fav_status", plan_id=pid)
    await call("bili_list", source="favorites", limit=1, cursor=second["next_cursor"])
    await call("bili_search", scopes=["favorites"], query="无", folder_ids=[11])
    assert [c.args[0] for c in read.await_args_list] == [
        "profile",
        "folders",
        "profile",
        "folders",
        "favorites",
    ]
