"""The same synthetic login through the owner and MCP reading boundaries."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from suibili import app, diagnostics, mcp_access
from suibili.auth import storage
from suibili.contracts import SuiError
from suibili.cover_links import CoverLinks
from suibili.desktop.live import Feed
from suibili.explore.session import SearchSession
from suibili.favorite_drafts import Change, FolderChange
from suibili.favorite_hints import RecentFavorites

PUBLIC = list(range(101, 132, 3))
PRIVATE = list(range(102, 132, 3))
UNKNOWN = list(range(103, 132, 3))
SPACE = "account-" + "a" * 32
IMAGE = "https://i1.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    env = SimpleNamespace(
        grants={"favorites"},
        generation="first",
        reads=[],
        info={},
        rows=[
            {
                "mid": 42,
                "id": fid,
                "title": f"夹 {fid}",
                "attr": (2, 3, None)[(fid - 101) % 3],
                "media_count": 3,
            }
            for fid in range(101, 132)
        ],
        caches={"searches": SearchSession(), "recent": RecentFavorites()},
    )
    monkeypatch.setattr(mcp_access, "generation", lambda: env.generation, raising=False)
    monkeypatch.setattr(mcp_access, "effective", lambda: sorted(env.grants))
    monkeypatch.setattr(app.Session, "cookies", AsyncMock(return_value={"SESSDATA": "test-a"}))
    monkeypatch.setattr(app.Session, "note_space", AsyncMock(return_value=SPACE))

    async def read(route, **fields):
        env.reads.append((route, fields))
        if route == "profile":
            return {"isLogin": True, "mid": 42}
        if route == "folders":
            assert fields == {"up_mid": 42}
            return {"list": env.rows, "count": len(env.rows)}
        if route == "toview":
            return {"list": [{"bvid": "BV0000000001", "title": "稍后"}]}
        assert route == "favorites"
        fid, size, page = fields["media_id"], fields["ps"], fields["pn"]
        rows = [
            {
                "id": i,
                "bvid": f"BV{i:010}",
                "type": 2,
                "title": f"内容 {fid}-{i}",
                "cover": IMAGE,
            }
            for i in (1, 2, 3)
        ]
        return {
            "info": {"id": fid, "upper": {"mid": 42}, **env.info},
            "medias": rows[(page - 1) * size : page * size],
            "has_more": page * size < len(rows),
        }

    monkeypatch.setattr(app.Api, "get", staticmethod(read))
    return env


async def directory(studio, **options):
    items, cursor = [], None
    while True:
        page = await app.list_videos(
            source="favorites", limit=5, cursor=cursor, **options, **studio.caches
        )
        assert "error" not in page
        items.extend(item["media_id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            return items, page
        assert len(page["items"]) == 5


async def test_filter_owned_confirmed_folders_before_computing_pages(studio):
    studio.rows.extend(
        [
            {"id": 201, "mid": 99, "attr": 0},
            {"id": 202, "mid": "42", "attr": 0},
            {"id": 203, "mid": True, "attr": 0},
            {"id": 204, "attr": 0},
            {"id": 204, "attr": 1},
            {"id": 205, "upper": {"mid": 99}, "attr": 0},
        ]
    )
    with diagnostics.mcp_call():
        ids, page = await directory(studio)
        assert ids == PUBLIC and page["favorites_scope"] == "public_only"
        assert [name for name, _ in studio.reads] == ["profile", "folders"]
        studio.grants.add("favorites_private")
        ids, page = await directory(studio)
        assert ids == sorted(PUBLIC + PRIVATE)
        assert page["favorites_scope"] == "including_private"
        ids, page = await directory(studio, public_only=True)
        assert ids == PUBLIC and page["favorites_scope"] == "public_only"
    ids, page = await directory(studio)
    assert ids == sorted(PUBLIC + PRIVATE + UNKNOWN)
    assert "favorites_scope" not in page


async def test_forbidden_direct_reads_never_query_the_target_or_disclose_its_existence(studio):
    studio.rows.append({"id": 201, "mid": 99, "attr": 2})
    with diagnostics.mcp_call():
        for fid in (102, 103, 201, 901):
            result = await app.list_videos(source="favorites", target=fid, **studio.caches)
            assert result == {"error": "ACCESS_DENIED"}
        assert not any(route == "favorites" for route, _ in studio.reads)
        studio.grants.add("favorites_private")
        allowed = await app.list_videos(source="favorites", target=102, **studio.caches)
        assert allowed["items"][0]["title"] == "内容 102-1"
        assert allowed["favorites_scope"] == "including_private"
        for fid in (102, 103):
            denied = await app.list_videos(
                source="favorites", target=fid, public_only=True, **studio.caches
            )
            assert denied == {"error": "ACCESS_DENIED"}
    assert len((await app.list_videos(source="favorites", target=103))["items"]) == 3
    assert await app.list_videos(source="favorites", target=201) == {"error": "ACCESS_DENIED"}


@pytest.mark.parametrize(
    "contradiction",
    [{"id": 102}, {"mid": 99}, {"upper": {"mid": 99}}, {"attr": False}, {"attr": 1}],
)
async def test_fresh_page_contradictions_never_reach_list_search_or_hints(studio, contradiction):
    studio.grants.add("favorite_proposals")
    studio.info = contradiction
    with diagnostics.mcp_call():
        denied = await app.list_videos(source="favorites", target=101, **studio.caches)
        assert denied == {"error": "ACCESS_DENIED"}
        result = await app.discover(scopes=["favorites"], folder_ids=[101], **studio.caches)
        assert result["error"] == "ACCESS_DENIED" and not result["items"]
        change = SimpleNamespace(source=101, bvid="BV0000000001")
        assert studio.caches["recent"].select(SPACE, [change]) == {}


async def test_search_scope_and_coverage_do_not_count_unavailable_folders(studio):
    with diagnostics.mcp_call():
        empty = await app.discover(scopes=["favorites"], query="没有", **studio.caches)
        assert empty["favorites_scope"] == "public_only"
        assert not empty["items"] and not empty["next_cursor"]
        assert empty["coverage"]["favorites"]["complete"]
        assert empty["coverage"]["favorites"]["scanned"] == 3 * len(PUBLIC)
        studio.grants.update({"favorites_private", "toview"})
        result = await app.discover(scopes=["favorites"], **studio.caches)
        assert result["favorites_scope"] == "including_private"
        assert [m["media_id"] for m in result["items"][0]["matches"]] == sorted(PUBLIC + PRIVATE)
        assert result["coverage"]["favorites"]["scanned"] == 3 * len(PUBLIC + PRIVATE)
        limited = await app.discover(scopes=["favorites"], public_only=True, **studio.caches)
        assert limited["favorites_scope"] == "public_only"
        assert [m["media_id"] for m in limited["items"][0]["matches"]] == PUBLIC
        mixed = await app.discover(
            scopes=["favorites", "toview"], folder_ids=[101, 103], **studio.caches
        )
        assert mixed["partial_error"] == mixed["coverage"]["favorites"]["error"] == "ACCESS_DENIED"
        assert mixed["coverage"]["favorites"]["scanned"] == 0
        assert mixed["items"][0]["title"] == "稍后" and "夹 " not in str(mixed)
        studio.grants.remove("favorites")
        later = await app.discover(scopes=["toview"], **studio.caches)
        assert "favorites_scope" not in later
        assert await app.discover(scopes=["favorites"], **studio.caches) == {
            "error": "ACCESS_DENIED"
        }


async def test_generation_invalidates_list_directory_search_updates_hints_and_covers(studio):
    links = CoverLinks()
    studio.grants.update({"favorite_proposals", "favorites_private"})
    folder = {"source": "favorites", "limit": 1}
    content = {**folder, "target": 102}
    search = {"scopes": ["favorites"], "folder_ids": [102, 101], "limit": 1}
    change = SimpleNamespace(source=102, bvid="BV0000000001")
    recent = studio.caches["recent"]
    with diagnostics.mcp_call():
        index = await app.list_videos(**folder, **studio.caches)
        page = links.remember(await app.list_videos(**content, **studio.caches))
        results = await app.discover(**search, **studio.caches)
        assert links.get(change.bvid) == IMAGE and recent.select(SPACE, [change])
        # Revocation and restoration happened between tool calls; same ticket and grants.
        studio.generation = "restored"
        assert not recent.select(SPACE, [change])
        assert links.get(change.bvid) is None
        for trigger, options, start in (
            (app.list_videos, folder, index),
            (app.list_videos, content, page),
            (app.discover, search, results),
        ):
            assert start["next_cursor"]
            stale = await trigger(**options, cursor=start["next_cursor"], **studio.caches)
            assert stale == {"error": "INVALID_CURSOR"}
        studio.rows[1]["title"] = "重授后刷新"
        fresh = await app.discover(**search, **studio.caches)
        assert fresh["items"][0]["matches"][0]["folder_title"] == "重授后刷新"
        studio.grants.remove("favorites_private")
        studio.generation = "revoked"
        tail = await app.discover(**search, cursor=fresh["next_cursor"], **studio.caches)
        assert tail == {"error": "INVALID_CURSOR"}


async def test_narrowing_or_expanding_scope_is_not_a_continuation(studio):
    studio.grants.add("favorites_private")
    with diagnostics.mcp_call():
        for action, options in (
            (app.list_videos, {"source": "favorites"}),
            (app.discover, {"scopes": ["favorites"]}),
        ):
            for narrowed in (True, False):
                page = await action(**options, public_only=narrowed, limit=1, **studio.caches)
                wrong = await action(
                    **options, public_only=not narrowed, cursor=page["next_cursor"], **studio.caches
                )
                assert wrong == {"error": "INVALID_CURSOR"}


async def test_narrowing_clears_cached_private_links_and_review_hints(studio):
    studio.grants.update({"favorite_proposals", "favorites_private"})
    links = CoverLinks()
    recent = studio.caches["recent"]
    change = SimpleNamespace(source=102, bvid="BV0000000001")
    with diagnostics.mcp_call():
        page = await app.list_videos(source="favorites", target=102, **studio.caches)
        links.remember(page)
        links.remember_image("img", False, b"test")
        assert links.get(change.bvid) == IMAGE and recent.select(SPACE, [change])
        limited = await app.list_videos(source="favorites", public_only=True, **studio.caches)
        links.remember(limited)
        assert links.get(change.bvid) is None and links.image("img", False) is None
        assert not recent.select(SPACE, [change])


async def test_only_visible_ends_and_ordinary_folder_operations_can_be_proposed(studio):
    from suibili.favorite_access import check_changes

    studio.grants.add("favorite_proposals")
    studio.rows.extend(
        [
            {"id": 201, "mid": 99, "attr": 2},
            {"id": 202, "mid": 42, "attr": 0},
            {"id": 203, "mid": 42, "attr": 2, "is_kid_playlist": True},
        ]
    )
    move = Change(source=101, target=104, action="move", bvid="BV0000000001", reason="归类")
    rename = FolderChange(source=101, new_title="变更", action="rename_folder", reason="整理")
    with diagnostics.mcp_call():
        await check_changes([move, rename])
        for forbidden in (102, 103, 201, 999):
            for change, field in ((move, "target"), (move, "source"), (rename, "source")):
                with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
                    await check_changes([change.model_copy(update={field: forbidden})])
        for forbidden in (202, 203):
            with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
                await check_changes([rename.model_copy(update={"source": forbidden})])
        studio.grants.add("favorites_private")
        await check_changes([move.model_copy(update={"target": 102})])
        studio.grants.remove("favorites")
        with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
            await check_changes([move])
    assert {route for route, _ in studio.reads} == {"profile", "folders"}


async def test_local_desktop_preview_and_legacy_agent_use_separate_readers(studio, monkeypatch):
    # A regression to spawning a real child must fail locally, never reach a real account.
    import mcp.client.stdio

    blocked = Mock(side_effect=AssertionError("preview must not launch stdio"))
    monkeypatch.setattr(mcp.client.stdio, "stdio_client", blocked)
    feed = Feed()
    task = asyncio.create_task(feed.read())

    async def idle():
        async with asyncio.timeout(3):
            while not feed.favorites(0)["done"]:
                await asyncio.sleep(0)
        return feed.favorites(0)

    try:
        with diagnostics.mcp_call():
            ids, _ = await directory(studio)
        view = await idle()
        assert ids == PUBLIC and len(view["folders"]) == 31
        assert not view["rows"] and not any(k == "favorites" for k, _ in studio.reads)
        assert [f["visibility"] for f in view["folders"][:3]] == ["public", "private", None]
        feed.favorites(0, {"slot": 1, "serial": 1})
        view = await idle()
        assert view["rows"][0]["title"] == "内容 102-1"
        assert feed.keys["0"] == "i1/" + "a" * 40 + ".jpg"
        assert not hasattr(feed, "approve")
        blocked.assert_not_called()
    finally:
        feed.close()
        await asyncio.wait_for(task, 3)


@pytest.mark.parametrize("cookies", [{}, {"SESSDATA": "test-b"}])
async def test_desktop_stops_and_discards_old_library_on_logout_or_account_switch(studio, cookies):
    closed = Mock()
    feed = Feed()
    feed.dismiss = closed
    task = asyncio.create_task(feed.read())

    async def idle():
        async with asyncio.timeout(2):
            while not feed.favorites(0)["done"]:
                await asyncio.sleep(0)

    try:
        await idle()
        feed.favorites(0, {"slot": 0, "serial": 1})
        await idle()
        assert len(feed.rows) == 3
        app.Session.cookies.return_value = cookies
        feed.favorites(3, {"slot": 1, "serial": 2})
        await idle()
        assert feed.stopped.is_set()
        assert not feed.folders and not feed.rows and not feed.keys and not feed.cache
        assert [data["media_id"] for route, data in studio.reads if route == "favorites"] == [101]
        closed.assert_called_once_with()
    finally:
        feed.close()
        await asyncio.wait_for(task, 3)


async def test_expired_profile_is_bound_to_the_actual_ticket(studio, monkeypatch):
    expire = Mock()
    monkeypatch.setattr(app.Session, "expire_if_current", expire)
    monkeypatch.setattr(app.Api, "get", AsyncMock(return_value={"isLogin": False}))
    with diagnostics.mcp_call():
        result = await app.list_videos(source="favorites", **studio.caches)
        assert result == {"error": "SESSION_EXPIRED"}
        expire.assert_called_once_with("test-a")


async def test_incomplete_directory_refresh_cannot_leave_an_old_search_tail(studio, monkeypatch):
    with diagnostics.mcp_call():
        search = {"scopes": ["favorites"], "limit": 1}
        page = await app.discover(**search, **studio.caches)
        monkeypatch.setattr(
            app.Api, "get", AsyncMock(side_effect=[{"isLogin": True, "mid": 42}, {"list": [None]}])
        )
        bad = await app.list_videos(source="favorites", **studio.caches)
        assert bad == {"error": "BAD_RESPONSE"}
        stale = await app.discover(**search, cursor=page["next_cursor"], **studio.caches)
        assert stale == {"error": "INVALID_CURSOR"}


async def test_doctor_reports_backend_and_smart_count_uses_the_saved_default(studio, monkeypatch):
    from suibili.media import pipeline, smart

    configured = Mock(return_value=9)
    monkeypatch.setattr(storage, "backend_name", lambda home: "encrypted_file", raising=False)
    monkeypatch.setitem(sys.modules, "suibili.preferences", SimpleNamespace(smart_count=configured))
    monkeypatch.setattr(smart, "capture", AsyncMock(return_value={}))
    monkeypatch.setattr(pipeline, "capture", AsyncMock(return_value={}))
    info = await app.doctor()
    assert info["session_store"] == "encrypted_file"
    assert info["media"]["count"] == 9
    configured.assert_called_once_with(app.home())
    configured.reset_mock()
    await app.media("av42", mode="smart", count=None)
    assert smart.capture.await_args.kwargs["count"] == 9
    await app.media("av42", mode="smart", count=4)
    assert smart.capture.await_args.kwargs["count"] == 4
    await app.media("av42", mode="storyboard", count=None)
    assert pipeline.capture.await_args.kwargs["count"] == 6
    configured.assert_called_once_with(app.home())
