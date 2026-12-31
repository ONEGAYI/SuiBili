"""Synthetic personal search feeds; all observations stay inside this process."""

from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from suibili import cover_links, favorite_hints
from suibili.contracts import SuiError
from suibili.explore import personal
from suibili.explore.search_flow import SearchFlow
from suibili.explore.search_types import Query
from suibili.explore.session import SearchSession
from suibili.favorite_hints import RecentFavorites
from suibili.library import list_videos

BV = "BVab12345678"
DECOY = "https://example.invalid/private-signed-url"


def client(*responses):
    return Mock(authenticated=True, get=AsyncMock(side_effect=responses))


async def test_watch_later_shares_full_projection_without_changing_list_output():
    row = {
        "title": "摄影",
        "bvid": BV,
        "aid": 13,
        "owner": {"name": "甲", "mid": 25},
        "tid": 95,
        "tname": "数码",
        "duration": 613,
        "pubdate": 1700010000,
        "desc": "手机摄影",
        "stat": {"view": 12, "like": 0, "favorite": 2, "reply": 3, "danmaku": 4},
        "pic": DECOY,
        "redirect_url": DECOY,
    }
    api = client({"list": [row, {"title": "乙", "bvid": "BV0000000002"}]})
    cache = personal.LibraryCache()
    page = await list_videos(api, source="toview", limit=1, cache=cache)
    assert page["items"] == [
        {
            "title": "摄影",
            "bvid": BV,
            "uploader": "甲",
            "duration_sec": 613,
            "url": f"https://www.bilibili.com/video/{BV}/",
            "cover_url": None,
        }
    ]
    row["owner"]["mid"] = 777
    for keyword in ("摄影", "手机"):
        query = Query(scopes=("toview",), query=keyword)
        batch = await personal.fetch(api, query, "toview", None, cache)
        assert batch.next_position is None
        first, second = batch.items
        assert first == {
            **page["items"][0],
            "aid": 13,
            "uploader_id": 25,
            "category_id": 95,
            "category_name": "数码",
            "published_at": 1700010000,
            "views": 12,
            "likes": 0,
            "favorite_count": 2,
            "comment_count": 3,
            "danmaku": 4,
            "description": "手机摄影",
            "tags": None,
            "uploader_avatar": None,
            "flags": None,
            "match": {"scope": "toview", "match_mode": "local", "hit_fields": []},
        }
        assert second["uploader_id"] is second["likes"] is None
        assert DECOY not in str(batch)
        first["match"]["hit_fields"].append("changed")
    api.get.assert_awaited_once_with("toview")


def history(page, cid, author=25):
    return {
        "history": {"bvid": BV, "cid": cid, "page": page, "part": "课程", "oid": 51},
        "author_name": "甲",
        "author_mid": author,
        "title": "测试",
        "view_at": 125,
        "duration": 120,
        "progress": -1,
        "uri": DECOY,
        "cover": DECOY,
    }


async def test_empty_history_page_with_forward_cursor_is_not_complete_for_search_or_list():
    checkpoint = {"max": 31, "business": "archive", "view_at": 1712345000}
    end = {"max": 0, "business": "", "view_at": 0}
    empty = {"list": [], "cursor": checkpoint}
    final = {"list": [history(2, 702)], "cursor": end}
    api = client(empty, final, empty, final)
    cache = personal.LibraryCache()
    q = Query(scopes=("history",), uploader_ids=(25,))
    result = await SearchFlow().run(q, lambda s, p: personal.fetch(api, q, s, p, cache))
    assert [r["bvid"] for r in result["items"]] == [BV]
    assert result["items"][0]["matches"][0]["url"].endswith("?p=2")
    coverage = result["coverage"]["history"]
    assert coverage["scanned"] == coverage["matched"] == 1 and coverage["complete"]
    assert result["next_cursor"] is None
    listing = await list_videos(api, source="history", limit=1, cache=cache)
    assert [r["cid"] for r in listing["items"]] == [702] and listing["next_cursor"] is None
    assert api.get.await_args_list == [
        call("history", type="archive", ps=30),
        call("history", type="archive", ps=30, **checkpoint),
        call("history", type="archive", ps=1),
        call("history", type="archive", ps=1, **checkpoint),
    ]


@pytest.mark.parametrize("repeated", [True, False])
async def test_nonterminal_empty_history_streams_stop_as_errors(repeated):
    pages = [
        {
            "list": [],
            "cursor": {"max": 31 if repeated else 100 - i, "business": "archive", "view_at": 125},
        }
        for i in range(10)
    ]
    expected = 2 if repeated else 8
    api = client(*pages)
    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        await list_videos(api, source="history")
    assert api.get.await_count == expected
    api = client(*pages)
    q = Query(scopes=("history",))
    cache = personal.LibraryCache()
    result = await SearchFlow().run(q, lambda s, p: personal.fetch(api, q, s, p, cache))
    assert result["error"] == "BAD_RESPONSE" and not result["coverage"]["history"]["complete"]
    assert api.get.await_count == expected


async def test_history_follows_actual_cursor_across_cached_short_page_and_throttle():
    checkpoint = {"business": "archive", "max": 55, "view_at": 115}
    api = client(
        {"list": [history(2, 702)], "cursor": dict(checkpoint, private=DECOY)},
        SuiError("RATE_LIMITED"),
        {"list": [history(5, 705), history(None, 706, author=True)]},
    )
    cache = personal.LibraryCache()
    brief = await list_videos(api, source="history", limit=1, cache=cache)
    assert "uploader_id" not in brief["items"][0]
    q = Query(scopes=("history",), uploader_ids=(25,))
    first = await personal.fetch(api, q, "history", None, cache)
    (item,) = first.items
    assert item["bvid"] == BV and item["aid"] == 51 and item["uploader_id"] == 25
    assert item["published_at"] is None
    assert "cid" not in item and "page" not in item
    assert item["url"] == f"https://www.bilibili.com/video/{BV}/?p=2"
    assert item["match"] == {
        "scope": "history",
        "match_mode": "local",
        "hit_fields": [],
        "url": item["url"],
        "page": 2,
        "cid": 702,
        "part_title": "课程",
        "view_at": 125,
        "progress_sec": -1,
        "finished": True,
    }
    assert first.next_position is not None and DECOY not in str(first)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await personal.fetch(api, q, "history", first.next_position, cache)
    second = await personal.fetch(api, q, "history", first.next_position, cache)
    assert second.next_position is None
    p5, unknown = second.items
    assert p5["match"]["cid"] == 705 and p5["match"]["url"].endswith("?p=5")
    assert unknown["match"]["cid"] == 706
    assert unknown["match"]["page"] is unknown["url"] is unknown["uploader_id"] is None
    other_q = Query(scopes=("history",), query="课程")
    assert await personal.fetch(api, other_q, "history", None, cache) == first
    assert await personal.fetch(api, other_q, "history", first.next_position, cache) == second
    assert api.get.await_args_list == [
        call("history", type="archive", ps=1),
        call("history", type="archive", ps=30, **checkpoint),
        call("history", type="archive", ps=30, **checkpoint),
    ]


PROFILE = {"isLogin": True, "mid": 4242}
PUBLIC = {"id": 101, "mid": 4242, "title": "摄影", "attr": 8, "media_count": 2}
PRIVATE = {"id": 102, "mid": 4242, "title": "私密", "attr": 9}
UNKNOWN = {"id": 103, "mid": 4242, "title": "不可知", "attr": False}


@pytest.mark.parametrize("forbidden", [102, 103, 104, 105, 106, 999])
async def test_validate_entire_folder_selection_before_reading_even_the_public_one(forbidden):
    rows = [
        PUBLIC,
        PRIVATE,
        UNKNOWN,
        {"id": 104},
        {"id": 105, "mid": 33, "attr": 0},
        {"id": 106, "attr": 0},
        {"id": 106, "attr": 1},
    ]
    api = client(PROFILE, {"list": rows})
    q = Query(scopes=("favorites",), folder_ids=(101, forbidden))
    with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
        await personal.fetch(api, q, "favorites", None, personal.LibraryCache())
    assert api.get.await_args_list == [call("profile"), call("folders", up_mid=4242)]


def medium(number, **fields):
    return {
        "type": 2,
        "id": number,
        "bv_id": f"BV{number:010}",
        "title": f"短片{number}",
        "upper": {"mid": 16, "name": "乙"},
        "cover": DECOY,
        "intro": "手机",
        "pubtime": 123,
        "fav_time": 202,
        "cnt_info": {"play": 0, "danmaku": 3, "collect": 9},
        **fields,
    }


def folder_call(fid, page, size=20):
    return call("favorites", media_id=fid, ps=size, pn=page, platform="web")


async def test_split_favorite_pages_keep_sparse_positions_and_desk_hints_without_refetch():
    media = [medium(i) for i in range(1, 23)]
    media[4].update(type=12)
    media[5].update(title="已失效视频", attr=9)
    media[6].update(cover="//i1.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg")
    media[7].update(owner={"name": "甲"})

    def read(endpoint, *, media_id, ps, pn, platform):
        rows = [r for r in media[(pn - 1) * ps : pn * ps] if r["id"] not in (2, 16)]
        return {"medias": rows, "has_more": pn * ps < len(media)}

    api = client()
    api.get.side_effect = read
    cache = personal.LibraryCache()
    cache.remember_directory(4242, [PUBLIC])
    recent = RecentFavorites()
    args = dict(
        source="favorites", target=101, cache=cache, remember=partial(recent.remember, "a", 101)
    )
    items, token = [], None
    for limit in (3, 4, 10, 2, 1):
        page = await list_videos(api, **args, limit=limit, cursor=token, include_cover=True)
        items.extend(page["items"])
        token = page["next_cursor"]
    assert token is None
    assert [v["bvid"] for v in items] == [r["bv_id"] for r in media if r["id"] not in (2, 16)]
    assert [v["bvid"] for v in items if v["invalid_candidate"]] == ["BV0000000006"]
    assert items[5]["cover_key"] == "i1/" + "a" * 40 + ".jpg"
    assert items[6]["uploader"] == "甲"
    assert DECOY not in str(items) and all("aid" not in v for v in items)
    changes = [SimpleNamespace(source=101, bvid=v["bvid"]) for v in items]
    hints = recent.select("a", changes)
    assert "3" not in hints and len(hints) == 19  # non-video stays in the list only
    assert hints["4"][1]["attr"] == 9 and hints["6"][1]["upper"] == {"name": "乙"}
    assert [hints[str(i)][1]["page"] for i in (17, 18, 19)] == [1, 2, 2]
    assert api.get.await_args_list == [folder_call(101, 1), folder_call(101, 2)]


async def test_throttle_after_cached_tail_leaves_a_stateless_cursor_at_the_unread_page():
    api = client(
        {"medias": [medium(i) for i in range(1, 5)], "has_more": True},
        {"medias": [], "has_more": True},
        SuiError("RATE_LIMITED"),
        PROFILE,
        {"list": [PUBLIC]},
        {"medias": [medium(42)]},
    )
    cache = personal.LibraryCache()
    cache.remember_directory(4242, [PUBLIC])
    args = dict(source="favorites", target=101, limit=3)
    first = await list_videos(api, **args, cache=cache)
    middle = await list_videos(api, **args, cursor=first["next_cursor"], cache=cache)
    assert middle["partial_error"] == "RATE_LIMITED"
    assert [item["bvid"] for item in middle["items"]] == ["BV0000000004"]
    assert middle["next_cursor"] == "favorites:101:20:3"
    last = await list_videos(api, **args, cursor=middle["next_cursor"])
    assert last["items"][0]["bvid"] == "BV0000000042" and last["next_cursor"] is None
    assert api.get.await_args_list == [
        *(folder_call(101, pn) for pn in (1, 2, 3)),
        call("profile"),
        call("folders", up_mid=4242),
        folder_call(101, 3),
    ]


async def test_resume_does_not_restart_list_or_approval_freshness(monkeypatch):
    now = 1000
    monkeypatch.setattr(personal, "monotonic", lambda: now)
    monkeypatch.setattr(favorite_hints, "time", lambda: now)
    recent = RecentFavorites()
    cache = personal.LibraryCache()
    cache.remember_directory(4242, [PUBLIC])
    before = [medium(i) for i in range(1, 6)]
    api = client({"medias": before}, {"medias": [*before[:4], medium(50)]})
    args = dict(
        source="favorites", target=101, cache=cache, remember=partial(recent.remember, "a", 101)
    )
    first = await list_videos(api, **args, limit=3)
    now += 299
    middle = await list_videos(api, **args, limit=1, cursor=first["next_cursor"])
    change = SimpleNamespace(source=101, bvid=middle["items"][0]["bvid"])
    assert recent.select("a", [change])["0"][0] == 1000
    assert api.get.await_count == 1
    now += 1
    last = await list_videos(api, **args, limit=1, cursor=middle["next_cursor"])
    assert last["items"][0]["bvid"] == "BV0000000050" and api.get.await_count == 2
    now = 1000 + favorite_hints.FRESH_SECONDS
    assert recent.select("a", [change]) == {}


@pytest.mark.parametrize("source", ["favorites", "toview"])
async def test_split_page_cannot_revive_or_extend_a_cover_link(monkeypatch, source):
    now = 1000
    monkeypatch.setattr(personal, "monotonic", lambda: now)
    monkeypatch.setattr(cover_links, "monotonic", lambda: now)
    links = cover_links.CoverLinks()
    url = "https://i1.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg"
    rows = [medium(i, cover=url) for i in range(1, 6)]
    api = client({"medias": rows} if source == "favorites" else {"list": rows})
    args = dict(source=source, cache=personal.LibraryCache())
    if source == "favorites":
        args["target"] = 101
        args["cache"].remember_directory(4242, [PUBLIC])
    first = await list_videos(api, **args, limit=3)
    now += 100
    links.remember({"bvid": "BV0000000004", "cover_url": None})
    last = await list_videos(api, **args, cursor=first["next_cursor"], include_cover=True)
    links.remember(last)
    assert links.get("BV0000000004") is None and links.get("BV0000000005") == url
    now += 200
    assert links.get("BV0000000005") is None
    assert api.get.await_count == 1


@pytest.mark.parametrize("change", ["login", "permissions", "receipt", "directory", "visibility"])
async def test_split_page_never_survives_a_changed_access_or_revision(change):
    searches = SearchSession()
    grants = frozenset({"favorites"})
    cache = searches.bind("login", grants)
    cache.remember_directory(4242, [PUBLIC])
    rows = [medium(i) for i in range(1, 5)]
    refresh = [PROFILE, {"list": [PUBLIC]}] if change in ("login", "permissions", "receipt") else []
    api = client({"medias": rows}, *refresh, {"medias": [*rows[:3], medium(40)]})
    args = dict(source="favorites", target=101, limit=3)
    first = await list_videos(api, **args, cache=cache)
    if change == "login":
        searches.bind("another", grants)
    elif change == "permissions":
        searches.bind("login", grants | {"history"})
    elif change == "receipt":
        searches.observe_receipt({"results": ["applied"]})
    elif change == "directory":
        cache.remember_directory(4242, [PUBLIC, dict(PUBLIC, id=222)])
    else:
        cache.remember_directory(4242, [dict(PUBLIC, attr=1)])
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            await list_videos(api, **args, cache=searches.library, cursor=first["next_cursor"])
        assert api.get.await_count == 1
        return
    last = await list_videos(api, **args, cache=searches.library, cursor=first["next_cursor"])
    assert last["items"][0]["bvid"] == "BV0000000040" and api.get.await_count == 2 + len(refresh)


async def test_public_folders_keep_actual_locations_and_follow_hidden_pages_across_retry():
    folders = [
        PRIVATE,
        PUBLIC,
        UNKNOWN,
        {"id": 108, "attr": 0, "title": "美食"},
        {"id": 109, "title": DECOY},
        {"id": 110, "attr": "0"},
    ]
    api = client(
        PROFILE,
        {"list": folders},
        {"medias": [medium(1), medium(9, type=12)], "has_more": True},
        {"medias": [], "has_more": True},
        SuiError("RATE_LIMITED"),
        {"medias": [medium(44)], "has_more": False},
        {"medias": [medium(1, upper={"name": "乙"}, mid=4242)], "has_more": False},
    )
    q = Query(scopes=("favorites",))
    cache = personal.LibraryCache()
    first = await personal.fetch(api, q, "favorites", None, cache)
    (one,) = first.items
    assert one["match"] == {
        "scope": "favorites",
        "match_mode": "local",
        "hit_fields": [],
        "media_id": 101,
        "folder_title": "摄影",
        "favorited_at": 202,
    }
    assert "media_id" not in one and "folder_title" not in one
    assert one["published_at"] == 123 and one["description"] == "手机"
    assert one["aid"] == 1 and one["uploader_id"] == 16
    assert one["views"] == 0 and one["danmaku"] == 3 and one["favorite_count"] == 9
    assert first.next_position is not None
    hidden = await personal.fetch(api, q, "favorites", first.next_position, cache)
    assert hidden.items == [] and hidden.next_position is not None
    with pytest.raises(SuiError, match="^RATE_LIMITED$"):
        await personal.fetch(api, q, "favorites", hidden.next_position, cache)
    third = await personal.fetch(api, q, "favorites", hidden.next_position, cache)
    assert [v["aid"] for v in third.items] == [44]
    last = await personal.fetch(api, q, "favorites", third.next_position, cache)
    assert last.next_position is None
    (entry,) = last.items
    assert entry["match"]["media_id"] == 108 and entry["match"]["folder_title"] == "美食"
    assert entry["uploader_id"] is None
    assert all(
        value not in str([first, hidden, third, last]) for value in (DECOY, "私密", "不可知")
    )
    # Selecting a different subset must not reuse a previous query's next folder or title.
    subset = Query(scopes=("favorites",), query="短片", folder_ids=(108,))
    assert await personal.fetch(api, subset, "favorites", None, cache) == last
    assert api.get.await_args_list == [
        call("profile"),
        call("folders", up_mid=4242),
        folder_call(101, 1),
        folder_call(101, 2),
        folder_call(101, 3),
        folder_call(101, 3),
        folder_call(108, 1),
    ]


async def test_search_forwards_only_fresh_verified_folder_pages_to_review():
    api = client(
        PROFILE,
        {"list": [PUBLIC, PRIVATE]},
        {"medias": [medium(1, type=12), medium(2, duration=81)], "has_more": True},
        {"medias": [], "has_more": True},
        {"medias": [medium(44, title="已失效视频", attr=9)]},
    )
    cache, recent = personal.LibraryCache(), RecentFavorites()
    remember = Mock(wraps=partial(recent.remember, "a"))
    q = Query(scopes=("favorites",))
    for _ in range(2):
        token = None
        for _ in range(3):
            batch = await personal.fetch(api, q, "favorites", token, cache, remember=remember)
            token = batch.next_position
            assert all("attr" not in item and "upper" not in item for item in batch.items)
        assert token is None
    assert [(c.args[0], c.args[2]) for c in remember.call_args_list] == [(101, 0), (101, 40)]
    changes = [
        SimpleNamespace(source=fid, bvid=f"BV{i:010}")
        for fid, i in [(101, 1), (101, 2), (101, 44), (102, 2)]
    ]
    assert not recent.select("b", changes)
    hints = recent.select("a", changes)
    assert hints.keys() == {"1", "2"} and DECOY not in str(hints)
    assert hints["1"][1]["duration"] == 81 and hints["1"][1]["page"] == 1
    assert hints["2"][1]["attr"] == 9 and hints["2"][1]["page"] == 3
    assert api.get.await_count == 5


async def test_search_hints_cannot_carry_nested_data_or_change_a_resource_type():
    rows = [
        medium(1, attr={"token": DECOY}, duration={"url": DECOY}),
        medium(2, upper={"name": {"uri": DECOY}}),
        medium(3, type=2.0, title="已失效视频", attr=9),
    ]
    api = client(PROFILE, {"list": [PUBLIC]}, {"medias": rows})
    recent = RecentFavorites()
    await personal.fetch(
        api,
        Query(scopes=("favorites",)),
        "favorites",
        None,
        personal.LibraryCache(),
        remember=partial(recent.remember, "a"),
    )
    changes = [SimpleNamespace(source=101, bvid=r["bv_id"]) for r in rows]
    hints = recent.select("a", changes)
    assert DECOY not in str(hints)
    assert hints.keys() == {"0"}
    assert hints["0"][1]["duration"] is None and hints["0"][1]["attr"] is None


async def test_search_reuses_entire_small_sparse_list_pages_then_advances_by_raw_slots():
    api = client(
        PROFILE,
        {"list": [PRIVATE, dict(PUBLIC, media_count=12)]},
        {"medias": [medium(i) for i in (1, 3, 4, 5)], "has_more": True},
        {"medias": [medium(i) for i in (6, 8, 10)], "has_more": True},
        {"medias": [medium(i) for i in (11, 12)], "has_more": False},
    )
    cache = personal.LibraryCache()
    await list_videos(api, source="favorites", limit=1, cache=cache)
    shown = []
    page = await list_videos(
        api,
        source="favorites",
        target=101,
        limit=5,
        cache=cache,
        remember=lambda rows, offset: shown.extend(
            (offset + i, r["id"]) for i, r in enumerate(rows)
        ),
    )
    assert shown == [(0, 1), (1, 3), (2, 4), (3, 5), (5, 6)]
    assert all("uploader_id" not in row and "invalid_candidate" in row for row in page["items"])
    for keyword in ("摄影", "短片"):
        q = Query(scopes=("favorites",), query=keyword)
        results, token = [], None
        while True:
            batch = await personal.fetch(api, q, "favorites", token, cache)
            results.extend(v["aid"] for v in batch.items)
            token = batch.next_position
            if not token:
                break
        assert results == [1, 3, 4, 5, 6, 8, 10, 11, 12]
    assert api.get.await_args_list == [
        call("profile"),
        call("folders", up_mid=4242),
        folder_call(101, 1, 5),
        folder_call(101, 2, 5),
        folder_call(101, 2, 10),
    ]


@pytest.mark.parametrize("info", [{"id": 101, "attr": 1}, {"id": 102, "attr": 0}, {"attr": None}])
async def test_contradictory_page_metadata_cannot_leak_or_authorize_a_second_request(info):
    api = client(
        PROFILE,
        {"list": [PUBLIC]},
        {"info": dict(info, title="私密"), "medias": [medium(555)], "has_more": True},
    )
    cache = personal.LibraryCache()
    remember = Mock()
    q = Query(scopes=("favorites",), folder_ids=(101,))
    for _ in range(2):
        with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
            await personal.fetch(api, q, "favorites", None, cache, remember=remember)
    remember.assert_not_called()
    assert api.get.await_args_list == [
        call("profile"),
        call("folders", up_mid=4242),
        folder_call(101, 1),
    ]


async def test_directory_revision_evicts_only_changed_public_folders_even_on_partial_list():
    other = {"id": 111, "title": "另一个", "attr": 0}
    before = {"list": [PUBLIC, other, PRIVATE]}
    changed = {"list": [dict(PUBLIC, media_count=3), other]}
    hidden = {"list": [dict(PUBLIC, attr=1, title="私密"), other]}
    api = client(
        PROFILE,
        before,
        {"medias": [medium(1)]},
        {"medias": [medium(2)]},
        PROFILE,
        before,
        PROFILE,
        changed,
        {"medias": [medium(3)]},
        PROFILE,
        hidden,
        PROFILE,
        before,
        {"medias": [medium(4)]},
    )
    cache = personal.LibraryCache()

    async def refresh():
        await list_videos(api, source="favorites", limit=1, cache=cache)
        return cache.revision

    async def search(fid):
        q = Query(scopes=("favorites",), folder_ids=(fid,))
        batch = await personal.fetch(api, q, "favorites", None, cache)
        return [item["aid"] for item in batch.items]

    assert cache.revision == await refresh() == 0
    assert await search(101) == [1] and await search(111) == [2]
    assert await refresh() == 0  # identical directory preserves the existing traversal
    assert await search(101) == [1]
    assert await refresh() == 1
    assert await search(101) == [3] and await search(111) == [2]
    assert await refresh() == 2
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await search(101)
    assert await refresh() == 3
    assert await search(101) == [4] and await search(111) == [2]
    assert [c for c in api.get.await_args_list if c.args == ("favorites",)] == [
        folder_call(101, 1),
        folder_call(111, 1),
        folder_call(101, 1),
        folder_call(101, 1),
    ]


async def test_after_approved_change_only_favorites_are_invalidated():
    api = client(
        {"list": [history(3, 703)]},
        PROFILE,
        {"list": [PUBLIC]},
        {"medias": [medium(1)]},
        PROFILE,
        {"list": [PUBLIC]},
        {"medias": [medium(2)]},
    )
    cache = personal.LibraryCache()
    q = Query(scopes=("history", "favorites"))
    old = await personal.fetch(api, q, "history", None, cache)
    assert (await personal.fetch(api, q, "favorites", None, cache)).items[0]["aid"] == 1
    cache.invalidate_favorites()
    assert cache.revision == 1
    assert await personal.fetch(api, q, "history", None, cache) == old
    assert (await personal.fetch(api, q, "favorites", None, cache)).items[0]["aid"] == 2
    assert api.get.await_count == 7


async def test_watch_later_continuation_uses_projection_but_fresh_list_replaces_it():
    old = {
        "list": [
            {"title": "一", "bvid": BV},
            {"title": "二", "bvid": "BV0000000002", "owner": {"mid": 42}},
        ]
    }
    api = client(old, {"list": [{"title": "新", "bvid": BV}]})
    cache = personal.LibraryCache()
    params = {"source": "toview", "limit": 1, "cache": cache}
    first = await list_videos(api, **params)
    last = await list_videos(api, **params, cursor=first["next_cursor"], include_cover=True)
    assert last["items"] == [
        {
            "bvid": "BV0000000002",
            "url": "https://www.bilibili.com/video/BV0000000002/",
            "title": "二",
            "cover_url": None,
            "cover_key": None,
            "uploader": "",
            "duration_sec": None,
        }
    ]
    assert last["next_cursor"] is None
    refreshed = await list_videos(api, **params)
    assert refreshed["items"][0]["title"] == "新"
    batch = await personal.fetch(api, Query(scopes=("toview",)), "toview", None, cache)
    assert [v["title"] for v in batch.items] == ["新"]
    assert api.get.await_count == 2


async def test_metadata_is_projected_from_each_feed_without_following_untrusted_urls():
    face = "//i1.hdslb.com/bfs/face/" + "a" * 40 + ".jpg"
    entry = dict(
        history(2, 702), tag_name="科技", author_face=face, tag="算法, 软件", is_union_video=0
    )
    watch = {
        "bvid": BV,
        "owner": {"mid": 25, "face": face + "?private=1"},
        "tags": [" 文艺 ", "摄影", {"debug": DECOY}],
        "is_pay": 1,
        "is_charge_video": DECOY,
    }
    fav = medium(2, upper={"name": "丙", "mid": 25, "face": face}, owner={"mid": 4242})
    api = client(
        {"list": [entry]},
        {"list": [watch]},
        PROFILE,
        {"list": [PUBLIC]},
        {"medias": [fav]},
    )
    cache = personal.LibraryCache()
    q = Query(scopes=("history", "toview", "favorites"))
    h, w, f = [(await personal.fetch(api, q, scope, None, cache)).items[0] for scope in q.scopes]
    assert h["tags"] == ["算法", "软件"] and h["category_name"] == "科技"
    assert w["tags"] == ["文艺", "摄影"] and f["tags"] is None
    assert h["flags"] == {"is_union_video": 0} and w["flags"] == {"is_pay": 1}
    assert f["uploader_id"] == 25 and f["uploader"] == "丙"
    assert h["uploader_avatar"] == f["uploader_avatar"] == "https:" + face
    assert w["uploader_avatar"] is None and DECOY not in str((h, w, f))
    assert api.get.await_count == 5
    api.detail.assert_not_called()


async def test_broken_empty_page_stream_stops_without_claiming_completion():
    api = client(PROFILE, {"list": [PUBLIC]}, *[{"medias": [], "has_more": True}] * 10)
    q = Query(scopes=("favorites",))
    cache, token = personal.LibraryCache(), None
    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        for _ in range(10):
            batch = await personal.fetch(api, q, "favorites", token, cache)
            assert not batch.items and batch.next_position is not None
            token = batch.next_position
    assert api.get.await_count == 10  # one profile, one directory, eight empty upstream pages


async def test_no_video_cards_is_not_an_empty_upstream_page():
    mixed = [{"medias": [medium(i, type=12)], "has_more": True} for i in range(10)]
    api = client(PROFILE, {"list": [PUBLIC]}, *mixed, {"medias": [medium(11)]})
    q = Query(scopes=("favorites",))
    cache, token = personal.LibraryCache(), None
    for _ in range(10):
        batch = await personal.fetch(api, q, "favorites", token, cache)
        assert not batch.items and batch.next_position is not None
        token = batch.next_position
    final = await personal.fetch(api, q, "favorites", token, cache)
    assert final.next_position is None and [r["aid"] for r in final.items] == [11]


async def test_expired_directory_rechecks_new_search_but_not_each_page(monkeypatch):
    now = 1
    monkeypatch.setattr(personal, "monotonic", lambda: now)
    api = client(
        PROFILE,
        {"list": [PUBLIC]},
        {"medias": [medium(1)], "has_more": True},
        {"medias": [medium(2)]},
        PROFILE,
        {"list": [dict(PUBLIC, attr=1)]},
    )
    q = Query(scopes=("favorites",), folder_ids=(101,))
    cache = personal.LibraryCache()
    first = await personal.fetch(api, q, "favorites", None, cache)
    now += 61
    final = await personal.fetch(api, q, "favorites", first.next_position, cache)
    assert [r["aid"] for r in final.items] == [2]
    with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
        await personal.fetch(api, q, "favorites", None, cache)
    implicit = await personal.fetch(api, Query(scopes=("favorites",)), "favorites", None, cache)
    assert implicit.items == [] and implicit.next_position is None
    assert api.get.await_args_list == [
        call("profile"),
        call("folders", up_mid=4242),
        folder_call(101, 1),
        folder_call(101, 2),
        call("profile"),
        call("folders", up_mid=4242),
    ]


async def test_cache_hits_require_authentication_and_do_not_extend_freshness(monkeypatch):
    now = 1
    monkeypatch.setattr(personal, "monotonic", lambda: now)
    api = client({"list": [history(2, 702)]}, {"list": [history(5, 705)]})
    q = Query(scopes=("history",))
    cache = personal.LibraryCache()
    first = await personal.fetch(api, q, "history", None, cache)
    now += 299
    assert await personal.fetch(api, q, "history", None, cache) == first
    api.authenticated = False
    with pytest.raises(SuiError, match="^LOGIN_REQUIRED$"):
        await personal.fetch(api, q, "history", None, cache)
    api.authenticated = True
    now += 2
    fresh = await personal.fetch(api, q, "history", None, cache)
    assert fresh.items[0]["match"]["page"] == 5
    assert api.get.await_count == 2


async def test_list_refresh_replacing_same_size_folder_does_not_reuse_stale_tail():
    api = client(
        PROFILE,
        {"list": [dict(PUBLIC, media_count=21)]},
        {"medias": [medium(i) for i in range(1, 21)], "has_more": True},
        {"medias": [medium(21)]},
        {"medias": [medium(i) for i in range(31, 51)], "has_more": True},
        {"medias": [medium(51)]},
    )
    cache = personal.LibraryCache()
    q = Query(scopes=("favorites",))

    async def read():
        first = await personal.fetch(api, q, "favorites", None, cache)
        tail = await personal.fetch(api, q, "favorites", first.next_position, cache)
        return [r["aid"] for r in first.items + tail.items]

    assert await read() == list(range(1, 22))
    await list_videos(api, source="favorites", target=101, limit=20, cache=cache)
    assert await read() == list(range(31, 52))
    assert cache.revision == 1
