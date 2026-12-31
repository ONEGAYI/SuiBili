"""Public contracts for cross-source video discovery (no network or local login)."""

from unittest.mock import AsyncMock

import pytest

from suibili import app, mcp_access, server
from suibili.contracts import SuiError


def test_query_preserves_scope_priority_and_converts_zoned_time():
    from suibili.explore.search_types import normalize

    q = normalize(
        scopes=["toview", "favorites", "toview"],
        query="  摄影 ",
        uploader_ids=[22, 22, 33],
        folder_ids=[18],
        include=["tags"],
        published_from="2024-01-01T00:00:00+08:00",
        published_before="2025-01-01T00:00:00+08:00",
    )
    assert q.scopes == ("toview", "favorites")
    assert q.query == "摄影"
    assert q.uploader_ids == (22, 33) and q.folder_ids == (18,)
    assert (q.published_from, q.published_before) == (1704038400, 1735660800)
    assert q.include == ("tags",)


@pytest.mark.parametrize(
    "filters",
    [
        {"scopes": []},
        {"scopes": ["site"]},
        {"scopes": ["history"], "sort": "views"},
        {"scopes": ["history"], "folder_ids": [1]},
        {"scopes": ["popular"], "uploader_ids": []},
        {"scopes": ["history"], "uploader_ids": [False]},
        {"scopes": ["history"], "query": "  "},
        {"query": "手机", "published_from": "2026-01-01"},
        {
            "query": "手机",
            "published_before": "2024-01-01T00:00:00Z",
            "published_from": "2025-01-01T00:00:00Z",
        },
        {"query": "手机", "include": ["cookie"]},
        {"query": "手机", "category_id": 0},
    ],
)
def test_bad_filters_do_not_expand_a_search(filters):
    from suibili.explore.search_types import normalize

    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        normalize(**filters)


async def test_scoped_mcp_tools_are_read_only_and_denial_is_local(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    service = server.make_server()
    tools = {t.name: t for t in await service.list_tools()}
    assert tools["bili_search_uploaders"].annotations.readOnlyHint
    assert {
        "scopes",
        "uploader_ids",
        "folder_ids",
        "category_id",
        "duration",
        "published_from",
        "published_before",
        "sort",
        "include",
    } <= tools["bili_search"].inputSchema["properties"].keys()
    access = AsyncMock()
    read = AsyncMock()
    monkeypatch.setattr(app.Session, "cookies", access)
    monkeypatch.setattr(app.Api, "get", read)
    with mcp_access.override(frozenset()):
        _, denied = await service.call_tool("bili_search", {"scopes": ["history"]})
        assert denied["error"] == "ACCESS_DENIED"
        for args in [
            {"scopes": ["site"], "source": "search", "query": "摄影"},
            {"scopes": ["history"], "uid": 7},
            {"scopes": [], "query": "test"},
            {"scopes": ["history"], "limit": 0},
        ]:
            _, bad = await service.call_tool("bili_search", args)
            assert bad["error"] == "INVALID_REQUEST"
    access.assert_not_awaited()
    read.assert_not_awaited()


def _later(number, author=18):
    return {"title": "相机", "bvid": f"BV{number:010}", "owner": {"name": "讲师", "mid": author}}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    login = AsyncMock(return_value={"SESSDATA": "fake-session-a"})
    monkeypatch.setattr(app.Session, "cookies", login)
    read = AsyncMock()
    monkeypatch.setattr(app.Api, "get", read)
    with mcp_access.override(frozenset({"history", "favorites", "toview"})):
        yield server.make_server(), login, read


async def test_list_and_search_share_pages_but_never_accounts_or_grants(studio):
    srv, login, read = studio
    read.return_value = {"list": [_later(1), _later(2), _later(3, 40)]}
    _, raw = await srv.call_tool("bili_list", {"source": "toview"})
    assert "uploader_id" not in raw["items"][0]
    args = {"scopes": ["toview"], "uploader_ids": [18], "limit": 1}
    _, page = await srv.call_tool("bili_search", args)
    assert page["items"][0]["uploader_id"] == 18 and page["next_cursor"]
    read.assert_awaited_once_with("toview")
    with mcp_access.override(frozenset({"history"})):
        _, denied = await srv.call_tool("bili_search", dict(args, cursor=page["next_cursor"]))
        assert denied["error"] == "ACCESS_DENIED"
    login.return_value = {"SESSDATA": "fake-session-b"}
    _, expired = await srv.call_tool("bili_search", dict(args, cursor=page["next_cursor"]))
    assert expired["error"] == "INVALID_CURSOR"
    read.return_value = {"list": [_later(7)]}
    _, fresh = await srv.call_tool("bili_search", args)
    assert fresh["items"][0]["bvid"] == "BV0000000007"
    assert read.await_count == 2
    assert login.await_args.kwargs["refresh"] is False


async def test_history_favorites_and_later_merge_only_verified_public_matches(studio):
    srv, _, read = studio
    bv = "BV0000000001"
    routes = []

    async def get(route, **kw):
        routes.append(route)
        if route == "history":
            return {
                "list": [
                    {
                        "title": "讲解",
                        "history": {"bvid": bv, "cid": 300, "page": 3, "part": "相机"},
                        "author_name": "讲师",
                        "author_mid": 18,
                        "progress": -1,
                        "view_at": 1700000000,
                    }
                ]
            }
        if route == "toview":
            return {"list": [_later(1), _later(3, 80)]}
        if route == "profile":
            return {"isLogin": True, "mid": 20}
        if route == "folders":
            return {
                "list": [
                    {"title": "禁读", "attr": 1, "id": 7, "media_count": 2},
                    {"title": "未知", "id": 9, "media_count": 2},
                    {"title": "公开", "attr": 0, "id": 8, "media_count": 1},
                ]
            }
        assert route == "favorites" and kw["media_id"] == 8
        return {
            "medias": [
                {
                    "id": 810,
                    "type": 2,
                    "bvid": bv,
                    "title": "相机",
                    "upper": {"name": "讲师", "mid": 18},
                }
            ],
            "has_more": False,
        }

    read.side_effect = get
    query = {"scopes": ["history", "toview", "favorites"], "uploader_ids": [18], "query": "相机"}
    _, result = await srv.call_tool("bili_search", query)
    assert len(result["items"]) == 1 and result["next_cursor"] is None
    matches = {m["scope"]: m for m in result["items"][0]["matches"]}
    assert set(matches) == set(query["scopes"])
    assert matches["history"]["url"].endswith("?p=3") and matches["history"]["finished"]
    assert matches["favorites"]["media_id"] == 8 and "禁读" not in str(result)
    assert sorted(routes) == sorted(["folders", "profile", "history", "toview", "favorites"])
    _, again = await srv.call_tool("bili_search", dict(query, query="讲师"))
    assert len(again["items"]) == 1 and len(routes) == 5
    _, bad = await srv.call_tool("bili_search", {"scopes": ["favorites"], "folder_ids": [7]})
    assert bad["error"] == "ACCESS_DENIED" and routes.count("favorites") == 1


async def test_unauthorized_one_source_cannot_erase_another(studio):
    srv, _, read = studio
    read.return_value = {"list": [_later(2)]}
    with mcp_access.override(frozenset({"toview"})):
        _, data = await srv.call_tool("bili_search", {"scopes": ["history", "toview"]})
    assert data["coverage"]["history"]["error"] == "ACCESS_DENIED"
    assert data["items"][0]["title"] == "相机"
    read.assert_awaited_once_with("toview")


@pytest.mark.parametrize("scope", ["favorites", "toview", "history"])
async def test_denied_refresh_invalidates_only_affected_source(studio, scope):
    srv, _, read = studio
    folder = dict(id=11, mid=20, title="公开", attr=2, media_count=5)
    directory = {"list": [folder, dict(folder, id=12)]}
    rows = [dict(_later(i), id=i, type=2, history={"bvid": f"BV{i:010}"}) for i in range(1, 6)]
    other = "history" if scope == "toview" else "toview"
    failures = set()

    async def serve(endpoint, **kwargs):
        if endpoint in failures:
            raise SuiError("ACCESS_DENIED")
        if endpoint == "profile":
            return {"isLogin": True, "mid": 20}
        if endpoint == "folders":
            return directory
        if endpoint == "favorites":
            return {"medias": rows, "has_more": False}
        return {"list": rows}

    read.side_effect = serve
    listing = {"source": scope, "limit": 5 if scope == "history" else 3}
    if scope == "favorites":
        listing["target"] = 11
        _, index = await srv.call_tool("bili_list", {"source": scope, "limit": 1})
    _, start = await srv.call_tool("bili_list", listing)
    assert start.get("items")
    query = {"scopes": [scope], "limit": 1}
    _, first = await srv.call_tool("bili_search", query)
    assert first.get("next_cursor")
    _, independent = await srv.call_tool("bili_search", dict(query, scopes=[other]))
    failures.update([scope, "folders"])
    _, refused = await srv.call_tool("bili_list", listing)
    assert refused.get("error") == "ACCESS_DENIED"
    _, tail = await srv.call_tool("bili_search", dict(query, cursor=first["next_cursor"]))
    assert tail.get("error") == "INVALID_CURSOR"
    if scope != "history":
        _, tail = await srv.call_tool("bili_list", dict(listing, cursor=start["next_cursor"]))
        assert tail.get("error") == "ACCESS_DENIED"
    if scope == "favorites":
        _, tail = await srv.call_tool(
            "bili_list", {"source": scope, "cursor": index["next_cursor"]}
        )
        assert tail.get("error") == "ACCESS_DENIED"
    _, tail = await srv.call_tool(
        "bili_search", dict(query, scopes=[other], cursor=independent["next_cursor"])
    )
    assert tail.get("items")


async def test_site_native_filters_and_uploader_candidates_do_not_read_login(studio):
    srv, login, read = studio
    read.return_value = {
        "result": [{"mid": 18, "uname": "讲师", "fans": 17, "videos": 2}],
        "numPages": 1,
    }
    _, users = await srv.call_tool("bili_search_uploaders", {"query": "讲师"})
    assert users["items"][0]["uploader_id"] == 18
    assert read.await_args.kwargs["search_type"] == "bili_user"
    row = {
        "type": "video",
        "bvid": "BV0000000001",
        "title": "相机",
        "mid": 18,
        "author": "讲师",
        "hit_columns": ["tag"],
        "typeid": "95",
        "duration": "10:20",
        "pubdate": 1704038500,
        "tag": "摄影,相机",
        "like": 35,
        "favorites": 12,
        "danmaku": 8,
        "review": 9,
    }
    read.return_value = {"result": [row], "numPages": 1, "numResults": 1}
    _, data = await srv.call_tool(
        "bili_search",
        {
            "query": "摄影",
            "sort": "views",
            "duration": "10_to_30m",
            "category_id": 95,
            "published_from": "2024-01-01T00:00:00+08:00",
            "published_before": "2025-01-01T00:00:00+08:00",
            "include": ["tags"],
        },
    )
    assert {
        "tids": 95,
        "duration": 2,
        "order": "click",
        "pubtime_begin_s": 1704038400,
        "pubtime_end_s": 1735660799,
    }.items() <= read.await_args.kwargs.items()
    video = data["items"][0]
    assert video["uploader_id"] == 18 and video["likes"] == 35 and video["favorite_count"] == 12
    assert video["tags"] == ["摄影", "相机"] and "description" not in video
    assert video["matches"][0]["hit_fields"] == ["tag"]
    _, old = await srv.call_tool("bili_search", {"query": "摄影"})
    assert old["source"] == "search" and "uploader_id" not in old["items"][0]
    login.assert_not_awaited()


@pytest.mark.parametrize("broken", [False, True])
async def test_newly_private_folder_cannot_escape_via_pending_search_tail(studio, broken):
    srv, _, read = studio
    directory = {"list": [{"id": 8, "title": "公开", "attr": 0, "media_count": 3}]}
    refresh = [{"id": 8, "title": "禁读", "attr": 1, "media_count": 3}]
    if broken:
        refresh.append({"title": "缺少夹号", "attr": 0})
    read.side_effect = [
        {"isLogin": True, "mid": 20},
        directory,
        {"medias": [dict(_later(i), type=2) for i in range(3)], "has_more": False},
        {"list": [_later(11), _later(12)]},
        {"isLogin": True, "mid": 20},
        {"list": refresh},
    ]
    args = {"scopes": ["favorites"], "limit": 1}
    _, first = await srv.call_tool("bili_search", args)
    assert first["next_cursor"]
    _, other = await srv.call_tool("bili_search", {"scopes": ["toview"], "limit": 1})
    _, directory = await srv.call_tool("bili_list", {"source": "favorites"})
    if broken:
        assert directory["error"] == "BAD_RESPONSE"
    else:
        assert directory["items"] == [] and directory["favorites_scope"] == "public_only"
    _, blocked = await srv.call_tool("bili_search", dict(args, cursor=first["next_cursor"]))
    assert blocked.get("error") == "INVALID_CURSOR"
    _, second = await srv.call_tool(
        "bili_search", {"scopes": ["toview"], "cursor": other["next_cursor"]}
    )
    assert second["items"][0]["bvid"] == "BV0000000012" and read.await_count == 6


@pytest.mark.parametrize("tool", ["bili_search_uploaders", "bili_search"])
async def test_anonymous_partial_search_is_logged_as_throttled(studio, tool, tmp_path):
    from suibili import diagnostics

    srv, login, read = studio
    row = {"mid": 19, "uname": "候选", "bvid": "BV0000000002", "title": "摄影"}
    read.side_effect = [{"numPages": 2, "result": [row]}, SuiError("RATE_LIMITED")]
    _, page = await srv.call_tool(tool, {"query": "隐去此词", "limit": 45})
    assert (
        len(page["items"]) == 1 and page["partial_error"] == "RATE_LIMITED" and page["next_cursor"]
    )
    log = diagnostics.recent(tmp_path)[-1]
    assert log["code"] == "RATE_LIMITED" and "隐去此词" not in str(log)
    login.assert_not_awaited()


@pytest.mark.parametrize("via", ["bili_list", "bili_search"])
async def test_session_expiry_drops_private_pages_and_old_cursors(studio, via):
    srv, login, read = studio
    feed = {"scopes": ["toview"], "limit": 1}
    mixed = {"scopes": ["history", "toview", "popular"], "limit": 1}
    read.side_effect = [
        {"list": [_later(5), _later(6)]},
        SuiError("SESSION_EXPIRED"),
        {"list": [_later(7), _later(8)], "no_more": True},
    ]
    _, warm = await srv.call_tool("bili_search", feed)
    if via == "bili_list":
        _, failed = await srv.call_tool(via, {"source": "history"})
        assert failed["error"] == "SESSION_EXPIRED"
    else:
        _, failed = await srv.call_tool(via, mixed)
        assert failed["coverage"]["toview"]["error"] == "SESSION_EXPIRED"
        assert [x["bvid"] for x in failed["items"]] == ["BV0000000007"]
        login.side_effect = SuiError("SESSION_EXPIRED")
        _, tail = await srv.call_tool(via, dict(mixed, cursor=failed["next_cursor"]))
        assert [x["bvid"] for x in tail["items"]] == ["BV0000000008"]
        login.side_effect = None
    _, old = await srv.call_tool("bili_search", dict(feed, cursor=warm["next_cursor"]))
    assert old.get("error") == "INVALID_CURSOR"
    read.side_effect = [{"list": [_later(9)]}]
    _, new = await srv.call_tool("bili_search", feed)
    assert new["items"][0]["bvid"] == "BV0000000009"
