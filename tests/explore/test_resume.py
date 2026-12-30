"""Offline contracts for splitting an upstream result page across MCP reads."""

import json
from unittest.mock import AsyncMock

import pytest

from suibili.contracts import SuiError
from suibili.cover_links import CoverLinks
from suibili.explore import comments, discover
from suibili.explore.native import uploaders
from suibili.explore.pages import Page

BV = "BV0000000001"
PIC = "//i0.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg"


def video(i):
    return {
        "bvid": f"BV{i:010}",
        "title": str(i),
        "arcurl": "https://private.invalid/?token=SECRET",
        "pic": PIC,
    }


def reply(i):
    return {"rpid": i, "member": {"mid": 122, "name": "SECRET"}, "content": {"message": str(i)}}


@pytest.fixture
def api():
    api = AsyncMock()
    api.authenticated = False
    api.detail.return_value = {"aid": 23, "cid": 77, "bvid": BV, "page": 2, "title": "SECRET"}
    return api


@pytest.mark.parametrize(
    "params",
    [{"source": "search", "query": " 甲 "}, {"source": "uploads", "uid": 3}, {"source": "popular"}],
)
async def test_discovery_splits_one_projection_without_changing_stateless_cursors(api, params):
    rows = [video(i) for i in (1, 2, 3, 4)]
    api.get.return_value = {
        "search": {"result": [rows[0], {"type": "ketang"}, *rows[1:]], "numPages": 1},
        "uploads": {"list": {"vlist": rows}, "page": {"count": 4}},
        "popular": {"list": rows, "no_more": True},
    }[params["source"]]
    cache = {}
    first = await discover(api, **params, limit=1, cache=cache)
    cursor = first["next_cursor"]
    middle = await discover(api, **params, cursor=cursor, limit=2, cache=cache)
    last = await discover(api, **params, cursor=middle["next_cursor"], cache=cache)
    assert api.get.await_count == 1 and last["next_cursor"] is None
    items = first["items"] + middle["items"] + last["items"]
    assert [item["title"] for item in items] == ["1", "2", "3", "4"]
    assert all(item["cover_url"] == "https:" + PIC for item in items)
    assert "SECRET" not in repr(cache)
    # A different process can use the original cursor, including without any cache.
    assert middle == await discover(api, **params, cursor=cursor, limit=2)
    assert last == await discover(api, **params, cursor=middle["next_cursor"], cache={})
    assert api.get.await_count == 3


async def test_uploader_tail_fills_across_empty_page_and_stops_at_rate_limit(api):
    user = {"mid": 11, "uname": "同名", "res": [{"token": "SECRET"}]}
    api.get.side_effect = [
        {"result": [user, dict(user, mid=12)], "numPages": 3},
        {"result": [], "numPages": 3},
        SuiError("RATE_LIMITED"),
        {"result": [dict(user, mid=13)], "numPages": 3},
    ]
    cache = {}
    first = await uploaders(api, query=" 同名 ", limit=1, cache=cache)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await uploaders(api, query="乙", cursor=first["next_cursor"], cache=cache)
    partial = await uploaders(api, query="同名", cursor=first["next_cursor"], cache=cache)
    assert partial["partial_error"] == "RATE_LIMITED"
    assert [row["uploader_id"] for row in partial["items"]] == [12]
    assert "SECRET" not in repr(cache)
    rest = await uploaders(api, query="同名", cursor=partial["next_cursor"], cache=cache)
    assert [row["uploader_id"] for row in rest["items"]] == [13]
    assert [call.kwargs["page"] for call in api.get.await_args_list] == [1, 2, 3, 3]


async def test_cached_popular_page_still_detects_a_stalled_next_page(api):
    api.get.return_value = {"list": [video(1), video(2)], "no_more": False}
    params = {"source": "popular", "cache": {}}
    first = await discover(api, **params, limit=1)
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await discover(api, **params, cursor=first["next_cursor"], limit=25)
    assert [call.kwargs["pn"] for call in api.get.await_args_list] == [1, 2]


async def test_bad_tail_does_not_fail_a_good_first_slice_or_hide_the_bad_row(api):
    api.get.return_value = {"result": [video(1), {"bvid": "INVALID"}]}
    params = {"source": "search", "query": "甲", "cache": {}}
    first = await discover(api, **params, limit=1)
    assert first["items"][0]["title"] == "1"
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await discover(api, **params, cursor=first["next_cursor"])


async def test_failed_refresh_invalidates_only_its_own_query(api):
    api.get.side_effect = [
        {"result": [video(1), video(2)]},
        {"result": [video(3), video(4)]},
        SuiError("RATE_LIMITED"),
        {"result": [video(1), video(5)]},
    ]
    params = {"source": "search", "limit": 1, "cache": {}}
    first = await discover(api, query="甲", **params)
    other = await discover(api, query="乙", **params)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await discover(api, query="甲", **params)
    cached = await discover(api, query="乙", cursor=other["next_cursor"], **params)
    assert cached["items"][0]["title"] == "4"
    fresh = await discover(api, query="甲", cursor=first["next_cursor"], **params)
    assert fresh["items"][0]["title"] == "5"
    assert api.get.await_count == 4


async def test_split_page_does_not_renew_covers_or_overwrite_newer_metadata(api, monkeypatch):
    now = 1000
    monkeypatch.setattr("suibili.explore.resume.monotonic", lambda: now)
    monkeypatch.setattr("suibili.cover_links.monotonic", lambda: now)
    links = CoverLinks()
    api.get.return_value = {"result": [video(i) for i in (1, 2, 3, 4)]}
    params = {"source": "search", "query": "甲", "cache": {}}
    first = links.remember(await discover(api, **params, limit=1))
    now += 299
    links.remember({"bvid": video(2)["bvid"], "cover_url": None})
    second = links.remember(await discover(api, **params, cursor=first["next_cursor"], limit=2))
    assert links.get(video(2)["bvid"]) is None and links.get(video(3)["bvid"]) == "https:" + PIC
    assert api.get.await_count == 1
    now += 1
    assert links.get(video(3)["bvid"]) is None
    await discover(api, **params, cursor=second["next_cursor"])
    assert api.get.await_count == 2


async def test_only_four_recent_splits_survive_and_returned_rows_do_not_alias_them(api):
    api.get.return_value = {"result": [video(1), video(2)]}
    params = {"source": "search", "limit": 1, "cache": {}}
    first = [await discover(api, **params, query=str(i)) for i in range(5)]
    assert len(params["cache"]) == 4
    for _ in range(2):
        tail = await discover(api, **params, query="1", cursor=first[1]["next_cursor"])
        assert tail["items"][0]["title"] == "2"
        tail["items"][0]["title"] = "changed"
    await discover(api, **params, query="0", cursor=first[0]["next_cursor"])
    assert api.get.await_count == 6


async def test_empty_or_failed_queries_do_not_displace_in_progress_splits(api):
    api.get.return_value = {"result": [video(1), video(2)]}
    params = {"source": "search", "limit": 1, "cache": {}}
    first = [await discover(api, **params, query=str(i)) for i in range(4)]
    api.get.side_effect = [{"numResults": 0}, SuiError("RATE_LIMITED")]
    await discover(api, **params, query="无结果")
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await discover(api, **params, query="限流")
    api.get.side_effect = None
    await discover(api, **params, query="0", cursor=first[0]["next_cursor"])
    assert api.get.await_count == 6


@pytest.mark.parametrize("sort", ["hot", "latest"])
async def test_comments_resume_part_aliases_and_continue_through_empty_wbi_pages(api, sort):
    api.get.side_effect = [
        {
            "cursor": {"pagination_reply": {"next_offset": "step-1"}},
            "top_replies": [reply(4)],
            "replies": [reply(i) for i in (4, 1, 1, 2, 3)],
        },
        {"cursor": {"pagination_reply": {"next_offset": "step-2"}}, "replies": []},
        {"cursor": {"is_end": True}, "replies": [reply(5)]},
    ]
    cache = {}
    first = await comments(api, f"{BV}?p=2&token=SECRET", sort=sort, limit=1, cache=cache)
    assert first["pinned"][0]["text"] == "4"
    options = dict(url="av23?p=2", cache=cache, sort=sort)
    tail = await comments(api, **options, cursor=first["next_cursor"])
    assert [r["text"] for r in tail["items"]] == ["2", "3"] and tail["pinned"] == []
    assert set(tail) == {"bvid", "cid", "page", "sort", "items", "pinned", "next_cursor"}
    assert "SECRET" not in repr(cache) and "rpid" not in repr(cache)
    empty = await comments(api, **options, cursor=tail["next_cursor"])
    assert empty["items"] == [] and empty["next_cursor"]
    last = await comments(api, **options, cursor=empty["next_cursor"])
    assert last["items"][0]["text"] == "5" and last["next_cursor"] is None
    assert api.detail.await_count == 1
    offsets = [
        json.loads(call.kwargs["pagination_str"])["offset"] for call in api.get.await_args_list
    ]
    assert offsets == ["", "step-1", "step-2"]


async def test_legacy_comments_with_and_without_cache_preserve_endpoint_and_pagination(api):
    page = {"page": {"count": 21}, "replies": [reply(i) for i in (1, 2, 3)]}
    api.get.side_effect = [
        SuiError("BAD_RESPONSE"),
        page,
        page,
        {"page": {"count": 21}, "replies": [reply(4)]},
    ]
    url = f"{BV}?p=2"
    old = await comments(api, url, limit=1)
    cache = {}
    for i in (2, 3, 4):
        old = await comments(api, url, cursor=old["next_cursor"], limit=1, cache=cache)
        assert old["items"][0]["text"] == str(i)
    assert old["next_cursor"] is None
    assert api.detail.await_count == 2
    assert [call.kwargs.get("pn") for call in api.get.await_args_list] == [None, 1, 1, 2]


async def test_comment_cache_does_not_cross_parts_sort_or_access_context(api):
    api.get.side_effect = [
        {"replies": [reply(1), reply(2)]},
        {"replies": [reply(3), reply(4)]},
    ]
    cache = {}
    first = await comments(api, f"{BV}?p=2", limit=1, cache=cache)
    params = {"cursor": first["next_cursor"], "cache": cache}
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await comments(api, f"{BV}?p=2", sort="latest", **params)
    detail = api.detail.return_value
    api.detail.return_value = dict(detail, page=1, cid=78)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await comments(api, BV, **params)
    api.detail.return_value = detail
    api.authenticated = True
    private = await comments(api, f"{BV}?p=2", **params)
    assert private["items"][0]["text"] == "4"
    api.authenticated = False
    public = await comments(api, f"{BV}?p=2", **params)
    assert public["items"][0]["text"] == "2" and api.get.await_count == 2


async def test_comment_refresh_drops_prior_snapshot_even_when_rate_limited(api):
    api.get.side_effect = [
        {"replies": [reply(1), reply(2)]},
        SuiError("RATE_LIMITED"),
        {"replies": [reply(1), reply(3)]},
    ]
    params = {"url": f"{BV}?p=2", "cache": {}, "limit": 1}
    first = await comments(api, **params)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await comments(api, **params)
    rest = await comments(api, cursor=first["next_cursor"], **params)
    assert rest["items"][0]["text"] == "3" and api.detail.await_count == 3


async def test_old_comment_cursor_resumes_but_new_cursor_checks_part_even_if_cid_repeated(api):
    old = Page.parse(None, "comments", 23, 77, "hot").slice([{}, {}], 1)["next_cursor"]
    api.get.return_value = {"replies": [reply(i) for i in (1, 2, 3)]}
    second = await comments(api, f"{BV}?p=2", cursor=old, cache={}, limit=1)
    assert second["items"][0]["text"] == "2"
    api.detail.return_value["page"] = 3
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await comments(api, f"{BV}?p=3", cursor=second["next_cursor"])
    assert api.get.await_count == 1


@pytest.mark.parametrize("code", ["ACCESS_DENIED", "SESSION_EXPIRED"])
async def test_denied_continuation_drops_old_comments(api, code):
    api.authenticated = True
    api.get.side_effect = [
        {"replies": [reply(1), reply(2)], "cursor": {"pagination_reply": {"next_offset": "A"}}},
        SuiError(code),
        SuiError(code),
    ]
    params = {"url": f"{BV}?p=2", "cache": {}, "limit": 1}
    first = await comments(api, **params)
    tail = await comments(api, cursor=first["next_cursor"], **params)
    for cursor in (tail["next_cursor"], first["next_cursor"]):
        with pytest.raises(SuiError, match=code):
            await comments(api, cursor=cursor, **params)
    assert api.get.await_count == 3
