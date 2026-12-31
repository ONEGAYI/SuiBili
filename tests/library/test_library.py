"""Synthetic personal feeds; no credentials, stores or network."""

from unittest.mock import AsyncMock, Mock, call

import pytest

from suibili.contracts import SuiError
from suibili.explore.personal import LibraryCache
from suibili.library import list_videos

BV = "BVab12345678"
DECOY = "https://example.invalid/private-signed-url"


def client(*responses):
    return Mock(authenticated=True, get=AsyncMock(side_effect=responses))


def collection_cache(fid=812):
    """The directory has already been verified in tests of raw media pagination."""
    cache = LibraryCache()
    cache.remember_directory(9911, [{"id": fid, "mid": 9911, "attr": 2}])
    return cache


def history(page=8, cid=7008, progress=45):
    return {
        "title": "测试课程",
        "history": {"bvid": BV, "cid": cid, "page": page, "part": "分节", "oid": 99},
        "author_name": "讲师",
        "author_mid": 9911,
        "duration": 600,
        "progress": progress,
        "view_at": 1700001111,
        "cover": DECOY,
        "uri": DECOY,
    }


@pytest.mark.parametrize("source", ["history", "toview", "favorites"])
async def test_personal_data_requires_session(source):
    api = client()
    api.authenticated = False
    with pytest.raises(SuiError, match="^LOGIN_REQUIRED$"):
        await list_videos(api, source=source)
    api.get.assert_not_awaited()


async def test_history_preserves_part_and_uses_real_server_cursor():
    cursor = {"max": 77, "business": "archive", "view_at": 1700001110}
    api = client(
        {"list": [history()], "cursor": {**cursor, "ps": 1, "url": DECOY}},
        {"list": [history(4, 7004, -1)], "cursor": {"max": 0, "view_at": 0, "business": ""}},
    )
    first = await list_videos(api, source="history", limit=1)
    assert first["items"] == [
        {
            "title": "测试课程",
            "uploader": "讲师",
            "bvid": BV,
            "cid": 7008,
            "cover_url": None,
            "page": 8,
            "part_title": "分节",
            "progress_sec": 45,
            "duration_sec": 600,
            "finished": False,
            "view_at": 1700001111,
            "url": f"https://www.bilibili.com/video/{BV}/?p=8",
        }
    ]
    assert isinstance(first["next_cursor"], str)
    assert DECOY not in str(first)
    second = await list_videos(api, source="history", limit=1, cursor=first["next_cursor"])
    api.get.assert_has_awaits(
        [
            call("history", type="archive", ps=1),
            call("history", type="archive", ps=1, **cursor),
        ]
    )
    item = second["items"][0]
    assert item["page"] == 4 and item["cid"] == 7004
    assert item["progress_sec"] == -1 and item["finished"] is True
    assert second["next_cursor"] is None


@pytest.mark.parametrize("page", [None, 0, -1, True, "oops"])
async def test_unresolved_part_is_not_page_one(page):
    api = client({"list": [history(page, progress=None)]})
    row = (await list_videos(api, source="history"))["items"][0]
    assert row["page"] is None and row["url"] is None and row["cid"] == 7008
    assert row["progress_sec"] is None and row["finished"] is None


async def test_repeated_nonempty_server_cursor_is_not_replayed():
    page = {"list": [history()], "cursor": {"max": 7, "business": "archive", "view_at": 111}}
    api = client(page, page)
    first = await list_videos(api, source="history", limit=1)
    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        await list_videos(api, source="history", limit=1, cursor=first["next_cursor"])


async def test_history_limit_is_a_total_and_follows_the_server_even_after_a_short_page():
    first = {"max": 72, "business": "archive", "view_at": 100}
    second = {"max": 49, "business": "archive", "view_at": 90}
    api = client(
        {"list": [history(i, 7000 + i) for i in range(1, 31)], "cursor": first},
        {"list": [history(31, 7031)], "cursor": second},
        {"list": [history(32, 7032)]},
    )
    page = await list_videos(api, source="history", limit=32)
    assert [item["cid"] for item in page["items"]] == list(range(7001, 7033))
    assert page["next_cursor"] is None and "partial_error" not in page
    assert api.get.await_args_list == [
        call("history", type="archive", ps=30),
        call("history", type="archive", ps=2, **first),
        call("history", type="archive", ps=1, **second),
    ]


async def test_history_does_not_follow_a_server_cursor_cycle():
    first = {"list": [history(1)], "cursor": {"max": 7, "business": "archive", "view_at": 111}}
    second = {"list": [history(2)], "cursor": {"max": 8, "business": "archive", "view_at": 108}}
    api = client(first, second, first)
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await list_videos(api, source="history", limit=3)
    assert api.get.await_count == 3


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"source": "bad"}, "INVALID_REQUEST"),
        ({"source": "history", "target": 18}, "INVALID_REQUEST"),
        ({"source": "favorites", "target": True}, "INVALID_REQUEST"),
        ({"source": "favorites", "target": -1}, "INVALID_REQUEST"),
        ({"source": "history", "limit": 0}, "INVALID_REQUEST"),
        ({"source": "history", "limit": True}, "INVALID_REQUEST"),
        ({"source": "history", "limit": 31.0}, "INVALID_REQUEST"),
        ({"source": "history", "cursor": 8}, "INVALID_CURSOR"),
        ({"source": "history", "cursor": "history:archive:0:0"}, "INVALID_CURSOR"),
        ({"source": "history", "cursor": "0" * 5000}, "INVALID_CURSOR"),
        ({"source": "history", "cursor": "toview:11"}, "INVALID_CURSOR"),
        ({"source": "favorites", "cursor": "history:archive:11:10"}, "INVALID_CURSOR"),
        ({"source": "favorites", "target": 5, "cursor": "favorites:5:21:2"}, "INVALID_CURSOR"),
        ({"source": "favorites", "target": 5, "cursor": "favorites:5:7:1"}, "INVALID_CURSOR"),
        ({"source": "favorites", "target": 5, "cursor": "favorites:6:7:2"}, "INVALID_CURSOR"),
        ({"source": "favorites", "target": 5, "cursor": "favorites:5:20:2:0"}, "INVALID_CURSOR"),
        ({"source": "favorites", "target": 5, "cursor": "favorites:5:7:2:7"}, "INVALID_CURSOR"),
    ],
)
async def test_bad_request_stops_before_network(kwargs, expected):
    api = client()
    with pytest.raises(SuiError, match=expected):
        await list_videos(api, **kwargs)
    api.get.assert_not_awaited()


@pytest.mark.parametrize("payload", [{}, {"list": 1}, {"list": [None]}, {"list": [{}]}])
async def test_invalid_history_is_not_empty(payload):
    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        await list_videos(client(payload), source="history")


async def test_empty_history_and_errors_are_distinct():
    api = client({"list": []}, SuiError("RATE_LIMITED"), SuiError("SESSION_EXPIRED"))
    result = await list_videos(api, source="history")
    assert result["items"] == [] and result["next_cursor"] is None
    for code in ("RATE_LIMITED", "SESSION_EXPIRED"):
        with pytest.raises(SuiError, match=code):
            await list_videos(api, source="history")


@pytest.mark.parametrize("source,requested", [("history", 30), ("favorites", 20)])
async def test_rate_limit_returns_only_completed_rows_and_an_exact_resume_point(source, requested):
    args = dict(source=source, include_cover=True)
    checkpoint = {"max": 71, "business": "archive", "view_at": 121}
    if source == "history":
        first = {"list": [history(i) for i in range(1, 31)], "cursor": checkpoint}
        last = {"list": [dict(history(31), title="下一条")]}
    else:
        args["target"] = 812
        args["cache"] = collection_cache()
        first = {"medias": [{"title": str(i)} for i in range(20)], "has_more": True}
        last = {"medias": [{"title": "下一条"}], "has_more": False}
    api = client(first, SuiError("RATE_LIMITED"), last)
    page = await list_videos(api, **args, limit=63)
    assert page["partial_error"] == "RATE_LIMITED" and page["next_cursor"]
    assert len(page["items"]) == requested and api.get.await_count == 2
    assert all("cover_key" in item for item in page["items"])
    resumed = await list_videos(api, **args, cursor=page["next_cursor"], limit=1)
    assert [v["title"] for v in resumed["items"]] == ["下一条"]
    assert resumed["next_cursor"] is None and "partial_error" not in resumed
    retry = api.get.await_args.kwargs
    if source == "history":
        assert retry == {"ps": 1, "type": "archive", **checkpoint}
    else:
        assert (retry["pn"] - 1) * retry["ps"] == 20
    for responses, code in [
        ([SuiError("RATE_LIMITED")], "RATE_LIMITED"),
        ([first, SuiError("SESSION_EXPIRED")], "SESSION_EXPIRED"),
    ]:
        with pytest.raises(SuiError, match=code):
            await list_videos(client(*responses), **args, limit=63)


async def test_watch_later_paginates_projected_data():
    first = {"title": "一", "owner": {"name": "甲", "mid": 9911}, "bvid": BV, "pic": DECOY}
    second = {"title": "二", "owner": {"name": "乙"}, "bvid": DECOY}
    data = {"list": [first, second]}
    api = client(data, data)
    a = await list_videos(api, source="toview", limit=1)
    b = await list_videos(api, source="toview", limit=1, cursor=a["next_cursor"])
    assert a["items"][0]["uploader"] == "甲" and a["items"][0]["bvid"] == BV
    assert b["items"][0]["title"] == "二" and b["items"][0]["url"] is None
    assert DECOY not in str([a, b]) and "9911" not in str(a)
    assert b["next_cursor"] is None
    api.get.assert_has_awaits([call("toview"), call("toview")])


async def test_watch_later_is_sliced_locally_at_the_requested_total():
    data = {"list": [{"title": str(i)} for i in range(50)]}
    api = client(data, data)
    first = await list_videos(api, source="toview", limit=31)
    assert len(first["items"]) == 31
    last = await list_videos(api, source="toview", limit=20, cursor=first["next_cursor"])
    assert [v["title"] for v in first["items"] + last["items"]] == [str(i) for i in range(50)]
    assert last["next_cursor"] is None and api.get.await_count == 2


async def test_folders_use_internal_mid_and_do_not_publish_it():
    api = client(
        {"isLogin": True, "mid": 9911, "uname": "private"},
        {"list": [{"title": "合集", "id": 812, "media_count": 2, "mid": 9911, "cover": DECOY}]},
    )
    result = await list_videos(api, source="favorites")
    api.get.assert_has_awaits([call("profile"), call("folders", up_mid=9911)])
    assert result["items"] == [
        {"media_id": 812, "title": "合集", "media_count": 2, "visibility": None}
    ]
    assert "9911" not in str(result) and DECOY not in str(result)


@pytest.mark.parametrize("attr", [None, True, False, -1, "1", 1.0])
async def test_unknown_visibility_is_not_assumed_public(attr):
    api = client({"isLogin": True, "mid": 7}, {"list": [{"id": 8, "attr": attr}]})
    result = await list_videos(api, source="favorites")
    assert result["items"][0]["visibility"] is None


async def test_mcp_legacy_favorites_only_pages_over_confirmed_public_folders(tmp_path, monkeypatch):
    from suibili import app, mcp_access, server

    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    profile = {"isLogin": True, "mid": 9911}
    folders = {
        "list": [
            {"id": 811 + i, "title": "样例", "media_count": i, "attr": attr, "mid": 9911}
            for i, attr in enumerate((0, 1, 8, 9))
        ]
    }
    changed = {"list": [dict(row, title="新标题") for row in folders["list"]]}
    read = AsyncMock(side_effect=[profile, folders, profile, changed])
    monkeypatch.setattr(app.Api, "get", read)
    access = AsyncMock(return_value={"SESSDATA": "unit-test"})
    monkeypatch.setattr(app.Session, "cookies", access)
    service = server.make_server()
    args = {"source": "favorites", "limit": 1}
    with mcp_access.override(frozenset()):
        _, denied = await service.call_tool("bili_list", args)
        assert denied["error"] == "ACCESS_DENIED"
        access.assert_not_awaited()
    with mcp_access.override(frozenset({"favorites"})):
        _, first = await service.call_tool("bili_list", args)
        assert first["next_cursor"]
        _, last = await service.call_tool(
            "bili_list", {**args, "cursor": first["next_cursor"], "limit": 31}
        )
        assert read.await_args_list == [call("profile"), call("folders", up_mid=9911)]
        _, refreshed = await service.call_tool("bili_list", args)
        assert refreshed["items"][0]["title"] == "新标题"
        access.return_value = {"SESSDATA": "second"}
        _, invalid = await service.call_tool(
            "bili_list", {**args, "cursor": refreshed["next_cursor"]}
        )
        assert invalid["error"] == "INVALID_CURSOR"
    assert last["next_cursor"] is None
    assert first["items"] + last["items"] == [
        {"media_id": 811 + i, "title": "样例", "media_count": i, "visibility": value}
        for i, value in ((0, "public"), (2, "public"))
    ]
    assert read.await_args_list == [call("profile"), call("folders", up_mid=9911)] * 2


async def test_expired_profile_never_queries_folders():
    api = client({"isLogin": False, "mid": 9911})
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await list_videos(api, source="favorites")
    api.get.assert_awaited_once_with("profile")


async def test_folder_content_bound_to_folder_and_keeps_small_page_requests():
    medium = {"title": "课程", "bv_id": BV, "upper": {"name": "讲师"}, "link": DECOY, "attr": 1}
    api = client({"medias": [medium], "has_more": True}, {"medias": None, "has_more": False})
    first = await list_videos(
        api, source="favorites", target=812, limit=1, cache=collection_cache()
    )
    cursor = first["next_cursor"]
    assert first["items"][0]["bvid"] == BV and DECOY not in str(first)
    assert "visibility" not in first["items"][0]
    for target in (999, None):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await list_videos(api, source="favorites", target=target, cursor=cursor, limit=1)
    last = await list_videos(
        api, source="favorites", target=812, cursor=cursor, limit=1, cache=collection_cache()
    )
    assert not last["items"] and last["next_cursor"] is None
    assert api.get.await_args_list == [
        call("favorites", media_id=812, ps=1, pn=1, platform="web"),
        call("favorites", media_id=812, ps=1, pn=2, platform="web"),
    ]


@pytest.mark.parametrize("cursor,start", [(None, 0), ("favorites:812:7:4", 21)])
async def test_folder_totals_resume_at_the_exact_row_even_with_old_cursor(cursor, start):
    media = [{"title": str(i), "bvid": f"BV{i:010}"} for i in range(79)]
    displayed = []

    def fetch(endpoint, *, media_id, ps, pn, platform):
        assert (endpoint, media_id, platform) == ("favorites", 812, "web")
        assert 1 <= ps <= 20 and pn >= 1
        return {"medias": media[(pn - 1) * ps : pn * ps], "has_more": pn * ps < len(media)}

    def remember(rows, offset):
        displayed.extend((offset + i, row["title"]) for i, row in enumerate(rows))

    api = client()
    api.get.side_effect = fetch
    for count in (30, 7, 55):
        page = await list_videos(
            api,
            source="favorites",
            target=812,
            cursor=cursor,
            limit=count,
            remember=remember,
            cache=collection_cache(),
        )
        end = min(start + count, 79)
        assert [row["title"] for row in page["items"]] == [str(i) for i in range(start, end)]
        assert displayed == [(i, str(i)) for i in range(start, end)]
        displayed.clear()
        start = end
        cursor = page["next_cursor"]
        assert bool(cursor) == (end < 79)
    assert api.get.await_count <= 7


@pytest.mark.parametrize(
    "count,hidden,limits,cursor,begin",
    [
        (48, {0}, [7, 20, 100], None, 0),
        (29, {20}, [21, 20], None, 0),
        (48, set(range(20, 40)), [50], None, 0),
        (68, {3, 15, 19, 21, 37, 40, 55}, [3, 14, 1, 9, 80], "favorites:812:7:3", 14),
    ],
)
async def test_sparse_folder_resumes_by_visible_position_within_the_same_server_page(
    count, hidden, limits, cursor, begin
):
    # The platform paginates raw slots before omitting inaccessible entries.
    def fetch(endpoint, *, media_id, ps, pn, platform):
        return {
            "medias": [
                {"title": str(i)}
                for i in range((pn - 1) * ps, min(pn * ps, count))
                if i not in hidden
            ],
            "has_more": pn * ps < count,
        }

    def remember(rows, offset):
        for i, row in enumerate(rows):
            assert (offset + i) // 20 == int(row["title"]) // 20

    api = client()
    api.get.side_effect = fetch
    expected = [i for i in range(begin, count) if i not in hidden]
    for limit in limits:
        page = await list_videos(
            api,
            source="favorites",
            target=812,
            cursor=cursor,
            limit=limit,
            remember=remember,
            cache=collection_cache(),
        )
        assert [int(row["title"]) for row in page["items"]] == expected[:limit]
        expected = expected[limit:]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert not expected and cursor is None


async def test_unbounded_empty_folder_pages_are_not_reported_as_complete():
    api = client(*[{"medias": [], "has_more": True}] * 10)
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await list_videos(api, source="favorites", target=812, limit=20, cache=collection_cache())
    assert 1 < api.get.await_count <= 10


async def test_throttle_after_a_hidden_page_resumes_at_the_unread_page():
    api = client(
        {"medias": [{"title": "first"}], "has_more": True},
        {"medias": [], "has_more": True},
        SuiError("RATE_LIMITED"),
        {"medias": [{"title": "last"}], "has_more": False},
    )
    opts = dict(source="favorites", target=812, cache=collection_cache())
    first = await list_videos(api, **opts, limit=20)
    assert first["partial_error"] == "RATE_LIMITED"
    assert [item["title"] for item in first["items"]] == ["first"]
    last = await list_videos(api, **opts, limit=1, cursor=first["next_cursor"])
    assert [item["title"] for item in last["items"]] == ["last"]
    assert last["next_cursor"] is None
    assert api.get.await_args_list == [
        call("favorites", media_id=812, ps=20, pn=pn, platform="web") for pn in (1, 2, 3, 3)
    ]


async def test_cover_projection_is_opt_in_and_drops_arbitrary_addresses():
    image = "a" * 40 + ".jpg"
    url = f"i1.hdslb.com/bfs/archive/{image}"
    values = [
        "http://" + url,
        "//" + url,
        "https://" + url,
        "https://" + url + "?secret=x",
        "https://evil.invalid/" + url,
        DECOY,
        None,
        "https://i1.hdslb.com/bfs/archive/../x.jpg",
    ]
    data = {"medias": [{"cover": v, "bv_id": BV} for v in values]}
    args = dict(source="favorites", target=123, limit=20, cache=collection_cache(123))
    basic = await list_videos(client(data), **args)
    assert all("cover_key" not in row for row in basic["items"])
    assert [row["cover_url"] for row in basic["items"]] == ["https://" + url] * 3 + [None] * 5
    result = await list_videos(client(data), include_cover=True, **args)
    assert [row["cover_key"] for row in result["items"]] == ["i1/" + image] * 3 + [None] * 5
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await list_videos(client(), source="favorites", include_cover=True)


@pytest.mark.parametrize("source", ["history", "toview"])
async def test_personal_video_rows_have_cover_url_and_optional_key(source):
    key = "b" * 40 + ".png"
    row = history() if source == "history" else {"bvid": BV, "title": "样例"}
    row["cover" if source == "history" else "pic"] = "//i2.hdslb.com/bfs/archive/" + key
    data = {"list": [row], "cursor": {"max": 0, "business": "", "view_at": 0}}
    video = (await list_videos(client(data), source=source))["items"][0]
    assert video["cover_url"] == "https://i2.hdslb.com/bfs/archive/" + key
    assert "cover_key" not in video
    with_key = (await list_videos(client(data), source=source, include_cover=True))["items"][0]
    assert with_key == {**video, "cover_key": "i2/" + key}


async def test_cover_option_still_obeys_favorites_grant(tmp_path, monkeypatch):
    from suibili import app, mcp_access, server

    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    read = AsyncMock(
        side_effect=[
            {"isLogin": True, "mid": 9911},
            {"list": [{"id": 812, "mid": 9911, "attr": 2}]},
            {"medias": [{"title": "课程", "bv_id": BV}]},
        ]
    )
    monkeypatch.setattr(app.Api, "get", read)
    access = AsyncMock(return_value={"SESSDATA": "unit-test"})
    monkeypatch.setattr(app.Session, "cookies", access)
    service = server.make_server()
    args = {"source": "favorites", "target": 812, "include_cover": True}
    with mcp_access.override(frozenset()):
        _, reply = await service.call_tool("bili_list", args)
        assert reply["error"] == "ACCESS_DENIED"
        access.assert_not_awaited()
    with mcp_access.override(frozenset({"favorites"})):
        _, reply = await service.call_tool("bili_list", args)
        assert reply["items"][0]["cover_key"] is None
        access.assert_awaited_once_with(refresh=False)


async def test_invalid_cleanup_needs_exact_video_type_identity_and_platform_evidence():
    row = dict(id=1123, type=2, bvid=BV, title="已失效视频", attr=9)
    variants = [
        row,
        row | {"attr": 1},
        row | {"title": "正常视频"},
        row | {"attr": 0},
        row | {"attr": True},
        row | {"id": None},
        row | {"type": 12},
        row | {"bvid": None},
        row | {"attr": 99},
    ]
    page = await list_videos(
        client({"medias": variants}),
        source="favorites",
        target=8,
        limit=20,
        cache=collection_cache(8),
    )
    assert [v["invalid_candidate"] for v in page["items"]] == [True, True] + [False] * 7
