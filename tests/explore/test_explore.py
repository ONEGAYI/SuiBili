"""Public data fixtures; no authentication, files or network access."""

import json
from unittest.mock import AsyncMock

import pytest

from suibili.contracts import SuiError
from suibili.explore import comments, danmaku, discover

BV = "BV1234567890"
SECOND = "BVabcdefghij"
DETAIL = {"bvid": BV, "page": 2, "cid": 77, "aid": 123, "mid": 9876, "title": "课程"}
ITEM = {
    "bvid": BV,
    "title": "<em class='keyword'>程序</em> &amp; 架构",
    "mid": 9876,
    "arcurl": "https://private.invalid/?token=secret",
    "author": "阿甲",
    "duration": "01:02:03",
    "play": 50,
}


@pytest.fixture
def api():
    mock = AsyncMock()
    mock.authenticated = False
    mock.detail.return_value = DETAIL
    return mock


async def test_search_pages_keep_rows_when_server_ignores_page_size(api):
    api.get.return_value = {"numPages": 2, "result": [ITEM, {**ITEM, "bvid": SECOND}]}
    first = await discover(api, source="search", query="  程序  ", limit=1)
    assert len(first["items"]) == 1
    row = first["items"][0]
    assert row["title"] == "程序 & 架构" and row["duration_sec"] == 3723
    assert row["url"] == f"https://www.bilibili.com/video/{BV}/"
    assert "private.invalid" not in str(first) and "mid" not in row
    assert api.get.await_args.kwargs["keyword"] == "程序"
    second = await discover(
        api, source="search", query="程序", limit=1, cursor=first["next_cursor"]
    )
    assert second["items"][0]["bvid"] == SECOND
    assert api.get.await_args.kwargs["page"] == 1
    api.get.return_value = {"numPages": 2, "result": [ITEM]}
    last = await discover(api, source="search", query="程序", cursor=second["next_cursor"])
    assert api.get.await_args.kwargs["page"] == 2 and last["next_cursor"] is None
    for other in (dict(source="search", query="不同"), dict(source="popular")):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await discover(api, **other, cursor=first["next_cursor"])
    assert api.get.await_count == 3


async def test_search_counts_only_videos_and_can_advance_past_course_pages(api):
    card = {"type": "ketang", "bvid": "", "title": "课堂"}
    api.get.return_value = {
        "numPages": 3,
        "result": [card, dict(ITEM, type="video"), card, dict(ITEM, bvid=SECOND)],
    }
    params = dict(source="search", query="星图")
    first = await discover(api, **params, limit=1)
    second = await discover(api, **params, cursor=first["next_cursor"])
    assert [r["bvid"] for r in first["items"] + second["items"]] == [BV, SECOND]
    api.get.return_value = {"numPages": 3, "result": [card]}
    empty = await discover(api, **params, cursor=second["next_cursor"])
    assert api.get.await_args.kwargs["page"] == 2
    assert not empty["items"] and empty["next_cursor"]
    api.get.return_value = {"numPages": 3, "result": [ITEM]}
    last = await discover(api, **params, cursor=empty["next_cursor"])
    assert api.get.await_args.kwargs["page"] == 3 and last["next_cursor"] is None
    api.get.return_value = {"result": [dict(card, type="video")]}
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await discover(api, **params)


async def test_legacy_large_search_fills_from_an_old_cursor_across_course_pages(api):
    # 0.8.0 search "摄影", two videos already consumed on page 1.
    old = "WyI5Zjg4MTIyMDRjMmU5MTRlYzA5YjU3ZTQiLDEsMiwiIl0="
    videos = [dict(ITEM, bvid=f"BV{index:010d}") for index in range(40)]
    card = {"type": "ketang"}
    pages = [videos[:20], [card] * 20, [card, *videos[20:39]], videos[39:]]

    async def search(endpoint, *, page, page_size, **kwargs):
        assert endpoint == "search" and page_size == 20
        return {"result": pages[page - 1], "numPages": 4}

    api.get.side_effect = search
    params = dict(source="search", query="摄影")
    page = await discover(api, **params, cursor=old, limit=33)
    assert set(page) == {"source", "items", "next_cursor"} and page["source"] == "search"
    assert [v["bvid"] for v in page["items"]] == [v["bvid"] for v in videos[2:35]]
    assert set(page["items"][0]) == {
        "bvid",
        "title",
        "url",
        "cover_url",
        "uploader",
        "views",
        "duration_sec",
    }
    assert [c.kwargs["page"] for c in api.get.await_args_list] == [1, 2, 3]
    rest = await discover(api, **params, cursor=page["next_cursor"], limit=200)
    assert [v["bvid"] for v in rest["items"]] == [v["bvid"] for v in videos[35:]]
    assert rest["next_cursor"] is None
    api.detail.assert_not_awaited()


@pytest.mark.parametrize("source", ["popular", "uploads"])
async def test_large_legacy_read_stops_on_rate_limit_and_resumes_failed_page(api, source):
    params = {"source": source, "limit": 35}
    if source == "popular":
        first = {"list": [ITEM], "no_more": False}
        last = {"list": [dict(ITEM, bvid=SECOND)], "no_more": True}
    else:
        params["uid"] = 9876
        first = {"list": {"vlist": [ITEM]}, "page": {"count": 21}}
        last = {"list": {"vlist": [dict(ITEM, bvid=SECOND)]}, "page": {"count": 21}}
    api.get.side_effect = [first, SuiError("RATE_LIMITED"), last]
    partial = await discover(api, **params)
    assert partial["partial_error"] == "RATE_LIMITED"
    assert partial["next_cursor"] and api.get.await_count == 2
    rest = await discover(api, **params, cursor=partial["next_cursor"])
    assert rest["next_cursor"] is None
    assert [r["bvid"] for r in partial["items"] + rest["items"]] == [BV, SECOND]
    assert [c.kwargs["pn"] for c in api.get.await_args_list] == [1, 2, 2]


async def test_large_popular_read_does_not_repeat_a_stalled_page_to_fill_limit(api):
    api.get.return_value = {"list": [ITEM], "no_more": False}
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await discover(api, source="popular", limit=50)
    assert api.get.await_count == 2


async def test_popular_and_uploads_use_their_own_shapes(api):
    api.get.return_value = {
        "list": [
            {
                "bvid": BV,
                "title": "今天",
                "duration": 25,
                "owner": {"name": "小明", "mid": 555},
                "stat": {"view": 17},
            }
        ],
        "no_more": False,
    }
    first = await discover(api, source="popular")
    assert first["items"][0]["uploader"] == "小明"
    assert first["items"][0]["views"] == 17
    assert api.get.await_args.args == ("popular",)
    api.get.return_value = {"list": [], "no_more": True}
    assert (await discover(api, source="popular", cursor=first["next_cursor"]))["items"] == []
    assert api.get.await_args.kwargs["pn"] == 2

    upload = {"bvid": BV, "author": "乙", "title": "新课", "length": "03:00"}
    api.get.return_value = {"list": {"vlist": [upload]}, "page": {"count": 1}}
    page = await discover(api, source="uploads", uid=34)
    assert page["items"][0]["duration_sec"] == 180 and page["next_cursor"] is None
    assert api.get.await_args.kwargs["mid"] == 34
    assert api.get.await_args.args == ("uploads",)


@pytest.mark.parametrize("source", ["search", "popular", "uploads"])
async def test_discovery_includes_static_cover_only_without_fetching_images(api, source):
    photo = "i0.hdslb.com/bfs/archive/" + "c" * 40 + ".jpg"
    rows = [
        dict(ITEM, pic="//" + photo),
        dict(ITEM, bvid=SECOND, pic="https://" + photo + "?token=secret"),
    ]
    api.get.return_value = {
        "search": {"result": rows},
        "popular": {"list": rows},
        "uploads": {"list": {"vlist": rows}},
    }[source]
    params = {"search": {"query": "课程"}, "popular": {}, "uploads": {"uid": 34}}[source]
    result = await discover(api, source=source, **params)
    assert [r["cover_url"] for r in result["items"]] == ["https://" + photo, None]
    assert "secret" not in str(result)
    assert api.get.await_count == 1


@pytest.mark.parametrize(
    "params",
    [
        {"source": "search", "query": "  "},
        {"source": "unknown"},
        {"source": "uploads", "uid": -1},
        {"source": "uploads", "uid": True},
        {"source": "popular", "limit": 0},
        {"source": "popular", "limit": True},
        {"source": "popular", "cursor": "bad"},
        {"source": "popular", "cursor": "a" * 5000},
    ],
)
async def test_wrong_discovery_params_go_nowhere(api, params):
    with pytest.raises(SuiError, match="INVALID_CURSOR|INVALID_REQUEST"):
        await discover(api, **params)
    api.get.assert_not_called()


async def test_real_empty_vs_invalid_response(api):
    api.get.return_value = {"result": None, "numResults": 0}
    assert (await discover(api, source="search", query="没有"))["items"] == []
    for bad in ({}, {"result": "oops"}, {"result": [{"bvid": "http://bad"}]}):
        api.get.return_value = bad
        with pytest.raises(SuiError, match="BAD_RESPONSE"):
            await discover(api, source="search", query="测试")


def reply(index):
    return {
        "rpid": index,
        "member": {"mid": index, "avatar": "PRIVATE"},
        "content": {"message": f"评论{index}"},
        "like": index,
        "ctime": 1700000000,
    }


@pytest.mark.parametrize("sort,mode", [("hot", 3), ("latest", 2)])
async def test_comments_keep_pinned_separate_and_continue_server_cursor(api, sort, mode):
    api.get.return_value = {
        "cursor": {"is_end": False, "pagination_reply": {"next_offset": "offset-A"}},
        "upper": {"top": reply(3)},
        "replies": [reply(3), reply(1), reply(1), reply(2)],
    }
    first = await comments(api, BV, sort=sort, limit=1)
    assert first["page"] == 2 and first["cid"] == 77
    assert first["pinned"][0]["text"] == "评论3"
    assert first["items"][0]["text"] == "评论1"
    assert "PRIVATE" not in str(first) and "mid" not in first["items"][0]
    assert api.get.await_args.kwargs["mode"] == mode and api.get.await_args.kwargs["oid"] == 123
    page = await comments(api, BV, sort=sort, cursor=first["next_cursor"], limit=1)
    assert not page["pinned"] and page["items"][0]["text"] == "评论2"
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await comments(
            api, BV, sort="hot" if sort == "latest" else "latest", cursor=page["next_cursor"]
        )
    api.get.return_value = {"replies": [reply(4)], "cursor": {"is_end": True}}
    final = await comments(api, BV, sort=sort, cursor=page["next_cursor"])
    assert json.loads(api.get.await_args.kwargs["pagination_str"]) == {"offset": "offset-A"}
    assert final["items"][0]["text"] == "评论4" and final["next_cursor"] is None


@pytest.mark.parametrize(
    "pagination",
    [None, {}, {"next_offset": ""}, {"next_offset": "   "}, {"next_offset": "offset-A"}],
)
async def test_comment_must_advance_when_server_says_not_end(api, pagination):
    api.get.return_value = {
        "cursor": {"is_end": False, "pagination_reply": {"next_offset": "offset-A"}},
        "replies": [reply(1)],
    }
    first = await comments(api, BV)
    cursor = {"is_end": False}
    if pagination is not None:
        cursor["pagination_reply"] = pagination
    api.get.return_value = {"cursor": cursor, "replies": [reply(2)]}
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await comments(api, BV, cursor=first["next_cursor"])
    assert api.get.await_count == 2


async def test_comment_end_ignores_stale_offset(api):
    api.get.return_value = {
        "cursor": {"is_end": True, "pagination_reply": {"next_offset": "offset-A"}},
        "replies": [reply(1)],
    }
    assert (await comments(api, BV))["next_cursor"] is None


async def test_comment_fallback_does_not_bypass_permissions_or_limits(api):
    api.get.side_effect = [SuiError("BAD_RESPONSE"), {"replies": None, "top_replies": [reply(1)]}]
    result = await comments(api, BV, sort="latest")
    assert result["pinned"][0]["text"] == "评论1" and not result["items"]
    assert api.get.await_args.args == ("replies",) and api.get.await_args.kwargs["sort"] == 0
    api.get.reset_mock()
    api.get.side_effect = SuiError("RATE_LIMITED")
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await comments(api, BV)
    assert api.get.await_count == 1


async def test_danmaku_sorted_in_window_by_part(api):
    api.danmaku.return_value = (
        '<i><d p="4.4,1">四</d><d p="2.125,1">三 &amp; 二</d><d p="bad">错</d>'
        '<d p="nan,0">坏</d><d p="2,1">一</d><d p="-1,2">坏</d></i>'
    ).encode()
    options = dict(limit=1, at_ms=2100, window_ms=100)
    first = await danmaku(api, BV, **options)
    assert first["page"] == 2 and first["cid"] == 77
    assert first["items"] == [{"at_ms": 2000, "text": "一"}]
    api.danmaku.assert_awaited_once_with(77)
    page = await danmaku(api, BV, **options, cursor=first["next_cursor"])
    assert page["items"] == [{"at_ms": 2125, "text": "三 & 二"}]
    assert page["next_cursor"] is None
    api.detail.return_value = {**DETAIL, "cid": 78}
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await danmaku(api, BV, **options, cursor=first["next_cursor"])


async def test_danmaku_continuation_reuses_sorted_filtered_rows_and_refreshes_on_first_page(api):
    api.danmaku.return_value = (
        '<i><d p="3">三</d><d p="1">一</d><d p="2">二</d><d p="4">四</d></i>'
    ).encode()
    options = dict(cache={}, at_ms=2000, window_ms=1000)
    url = f"{BV}?p=2"
    first = await danmaku(api, url, limit=1, **options)
    assert first["total"] == 3 and first["items"] == [{"at_ms": 1000, "text": "一"}]
    api.danmaku.return_value = '<i><d p="1">新</d></i>'.encode()
    second = await danmaku(api, url, limit=2, cursor=first["next_cursor"], **options)
    assert [item["text"] for item in second["items"]] == ["二", "三"]
    assert second["total"] == 3 and second["next_cursor"] is None
    api.detail.assert_awaited_once_with(url)
    api.danmaku.assert_awaited_once_with(77)
    fresh = await danmaku(api, url, **options)
    assert fresh["items"] == [{"at_ms": 1000, "text": "新"}]
    assert api.detail.await_count == api.danmaku.await_count == 2


async def test_danmaku_cursor_checks_video_part_and_window_even_with_the_same_cid(api):
    api.danmaku.return_value = b'<i><d p="1">a</d><d p="2">b</d></i>'
    options = dict(cache={}, limit=1)
    first = await danmaku(api, f"{BV}?p=2", **options)
    cursor = first["next_cursor"]
    for url, changed, window in (
        (f"{BV}?p=2", {}, {"at_ms": 1500}),
        (f"{BV}?p=3", {"page": 3}, {}),
        (f"{SECOND}?p=2", {"bvid": SECOND}, {}),
    ):
        api.detail.return_value = DETAIL | changed
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await danmaku(api, url, cursor=cursor, **options, **window)
    api.danmaku.assert_awaited_once_with(77)


async def test_legacy_cid_only_cursor_advances_to_a_video_bound_cursor(api):
    # Previous release: CID 77, no center, window 30000, one item already read.
    old = "WyJiZGJkZGU2ZWM1ZDcwZWJhMzU0ZTRmNjUiLDEsMSwiIl0="
    api.danmaku.return_value = b'<i><d p="1">a</d><d p="2">b</d><d p="3">c</d></i>'
    page = await danmaku(api, f"{BV}?p=2", cursor=old, limit=1, cache={})
    assert page["items"] == [{"at_ms": 2000, "text": "b"}]
    api.detail.return_value = dict(DETAIL, page=3)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await danmaku(api, f"{BV}?p=3", cursor=page["next_cursor"])


async def test_failed_danmaku_refresh_drops_old_rows_and_stale_offset_is_not_an_empty_page(api):
    api.danmaku.side_effect = [
        b'<i><d p="1">a</d><d p="2">b</d></i>',
        SuiError("RATE_LIMITED"),
        b'<i><d p="1">new</d></i>',
    ]
    options = dict(cache={}, limit=1)
    first = await danmaku(api, BV, **options)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await danmaku(api, BV, **options)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await danmaku(api, BV, cursor=first["next_cursor"], **options)
    assert api.danmaku.await_count == 3


@pytest.mark.parametrize(
    "xml",
    [
        b'<!DOCTYPE i [<!ENTITY data "oops">]><i><d p="1">&data;</d></i>',
        "<!DOCTYPE i><i/>".encode("utf-16"),
        b"<html></html>",
        b"<i>",
        b"",
        b"not XML",
    ],
)
async def test_danmaku_rejects_invalid_input(api, xml):
    api.danmaku.return_value = xml
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await danmaku(api, BV)


async def test_bad_options_rejected_before_detail_lookup(api):
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await comments(api, BV, sort="unknown")
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await danmaku(api, BV, at_ms=-1)
    api.detail.assert_not_called()


async def test_pinned_alternate_shape_and_duplicate_sources_are_read_only(api):
    payload = {
        "top": {"upper": reply(1)},
        "upper": {"top": reply(2)},
        "top_replies": [reply(2)],
        "replies": [reply(1), reply(2), reply(3)],
    }
    api.get.return_value = payload
    result = await comments(api, BV)
    assert len(payload["top_replies"]) == 1
    assert {r["text"] for r in result["pinned"]} == {"评论1", "评论2"}
    assert [r["text"] for r in result["items"]] == ["评论3"]


async def test_comment_fallback_pagination_sticks_to_legacy_endpoint(api):
    first = {"replies": [reply(1), reply(2)], "page": {"count": 21}}
    api.get.side_effect = [
        SuiError("BAD_RESPONSE"),
        first,
        first,
        {"page": {"count": 21}, "replies": [reply(3)]},
    ]
    page = await comments(api, BV, limit=1)
    page = await comments(api, BV, limit=1, cursor=page["next_cursor"])
    assert page["items"][0]["text"] == "评论2"
    page = await comments(api, BV, limit=1, cursor=page["next_cursor"])
    assert page["items"][0]["text"] == "评论3" and page["next_cursor"] is None
    assert [call.args[0] for call in api.get.await_args_list] == [
        "comments",
        "replies",
        "replies",
        "replies",
    ]
    assert [call.kwargs["pn"] for call in api.get.await_args_list[1:]] == [1, 1, 2]


@pytest.mark.parametrize("offset", ["https://private.invalid/?session=test", "码" * 1024, 12])
async def test_invalid_reply_offset_is_not_returned_or_replayed(api, offset):
    api.get.return_value = {
        "replies": [reply(1)],
        "cursor": {"pagination_reply": {"next_offset": offset}},
    }
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await comments(api, BV)


async def test_reject_malformed_discovery_counters_instead_of_empty_result(api):
    api.get.return_value = {"numResults": False}
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await discover(api, source="search", query="视频")
