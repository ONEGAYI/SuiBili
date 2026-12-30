"""Anonymous Bilibili search contracts, using only offline public fixtures."""

from unittest.mock import AsyncMock

import httpx
import pytest

from suibili.contracts import SuiError
from suibili.explore.native import avatar, fetch, uploaders
from suibili.explore.search_types import Query
from suibili.network import Api, Network

NAV = "/x/web-interface/nav"
SEARCH = "/x/web-interface/wbi/search/type"
AVATAR = "//i1.hdslb.com/bfs/face/" + "a" * 40 + ".jpg"
CARD = {"type": "ketang", "title": "广告"}
VIDEO = {"bvid": "BV1bw4m1v7pk", "title": "相机技巧"}
FILTERS = {
    "search_type": "video",
    "keyword": "摄影",
    "order": "click",
    "page": 1,
    "page_size": 20,
    "duration": 2,
    "tids": 95,
    "pubtime_begin_s": 1704038400,
    "pubtime_end_s": 1735660799,
}


async def test_search_route_signs_only_supported_fields_without_account_or_extra_reads():
    paths = []

    def handle(request):
        assert request.method == "GET" and "cookie" not in request.headers
        paths.append(request.url.path)
        if request.url.path == NAV:
            images = {field: "/" + "b" * 32 + ".png" for field in ("img_url", "sub_url")}
            return httpx.Response(200, json={"code": -101, "data": {"wbi_img": images}})
        assert request.url.path == SEARCH
        params = dict(request.url.params)
        assert params.pop("wts").isdigit() and params.pop("w_rid")
        assert params == {k: str(v) for k, v in FILTERS.items()}
        return httpx.Response(200, json={"code": 0, "data": {"numResults": 0}})

    api = Api(Network(transport=httpx.MockTransport(handle)), {"SESSDATA": "test-only"})
    for field in ("mid", "uid", "tid", "user_type", "category_id", "order_sort", "w_rid"):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await api.get("search", **FILTERS, **{field: 1})
    assert await api.get("search", **FILTERS) == {"numResults": 0}
    assert paths == [NAV, SEARCH]


async def test_combined_filters_and_tag_only_hit_retain_native_projection_and_page():
    api = AsyncMock()
    item = {
        **VIDEO,
        "type": "video",
        "aid": 1105575966,
        "mid": 946974,
        "uid": 0,
        "author": "测试者",
        "pubdate": 1718339400,
        "senddate": 1718888100,
        "typeid": "95",
        "typename": "数码",
        "duration": "17:00",
        "play": 14267515,
        "like": 1043924,
        "favorites": 266582,
        "review": 7566,
        "danmaku": 37552,
        "video_review": 37551,
        "hit_columns": ["tag"],
        "tag": "摄影, 相机, ,",
        "description": "样片 &amp; 技巧",
        "is_pay": 0,
        "is_union_video": 1,
        "is_charge_video": 0,
        "upic": AVATAR,
        "arcurl": "https://example.invalid/?token=secret",
    }
    api.get.side_effect = [
        {"numPages": 3, "numResults": 60, "result": [CARD, item]},
        {"numPages": 3, "numResults": 60, "result": [CARD]},
        {"numPages": 3, "numResults": 60, "result": [VIDEO]},
    ]
    query = Query(
        query="摄影",
        category_id=95,
        sort="views",
        duration="10_to_30m",
        published_from=1704038400,
        published_before=1735660800,
    )
    first = await fetch(api, query, "site", None)
    api.get.assert_awaited_once_with("search", **FILTERS)
    assert first.reported_total == 60
    assert first.items == [
        {
            **VIDEO,
            "aid": 1105575966,
            "uploader_id": 946974,
            "uploader": "测试者",
            "url": "https://www.bilibili.com/video/BV1bw4m1v7pk/",
            "cover_url": None,
            "published_at": 1718339400,
            "category_id": 95,
            "category_name": "数码",
            "duration_sec": 1020,
            "views": 14267515,
            "likes": 1043924,
            "favorite_count": 266582,
            "comment_count": 7566,
            "danmaku": 37552,
            "tags": ["摄影", "相机"],
            "description": "样片 & 技巧",
            "flags": {"is_pay": 0, "is_union_video": 1, "is_charge_video": 0},
            "uploader_avatar": "https:" + AVATAR,
            "match": {"scope": "site", "match_mode": "native", "hit_fields": ["tag"]},
        }
    ]
    empty = await fetch(api, query, "site", first.next_position)
    assert empty.items == [] and empty.next_position is not None
    last = await fetch(api, query, "site", empty.next_position)
    assert last.next_position is None and last.items[0]["uploader_id"] is None
    assert [c.kwargs["page"] for c in api.get.await_args_list] == [1, 2, 3]
    api.detail.assert_not_awaited()


@pytest.mark.parametrize(
    "sort, duration, native_order, native_duration",
    [
        (None, None, "totalrank", None),
        ("relevance", "under_10m", "totalrank", 1),
        ("published_at", "10_to_30m", "pubdate", 2),
        ("danmaku", "30_to_60m", "dm", 3),
        ("favorite_count", "over_60m", "stow", 4),
    ],
)
async def test_order_and_duration_mappings_leave_single_date_bounds_local(
    sort, duration, native_order, native_duration
):
    api = AsyncMock()
    api.get.return_value = {"numResults": 0}
    query = Query(query="相机", sort=sort, duration=duration, published_before=1735660800)
    page = await fetch(api, query, "site", None)
    expected = {
        "search_type": "video",
        "keyword": "相机",
        "order": native_order,
        "page": 1,
        "page_size": 20,
    }
    if native_duration:
        expected["duration"] = native_duration
    api.get.assert_awaited_once_with("search", **expected)
    assert page.items == [] and page.next_position is None and page.reported_total == 0


async def test_uploads_walk_each_publisher_and_only_fill_absent_uids():
    api = AsyncMock()
    upload = dict(
        VIDEO,
        aid=13,
        author="投稿者",
        play=0,
        comment=11,
        video_review=4,
        length="20:00",
        description="摄影教程",
        created=1718339400,
        typeid=95,
    )
    api.get.side_effect = [
        {
            "list": {"vlist": [upload, dict(upload, mid=1234), dict(upload, mid=True)]},
            "page": {"count": 21},
        },
        {"list": {"vlist": []}, "page": {"count": 21}},
        {"list": {"vlist": [dict(upload, mid="29")]}, "page": {"count": 1}},
    ]
    q = Query(query="摄影", uploader_ids=(17, 29), category_id=95, duration="10_to_30m")
    first = await fetch(api, q, "site", None)
    assert first.reported_total is None  # no single total across multiple publishers
    assert [r["uploader_id"] for r in first.items] == [17, 1234, None]
    card = first.items[0]
    assert card["match"] == {"scope": "site", "match_mode": "local", "hit_fields": []}
    assert card["views"] == 0 and card["likes"] is None and card["favorite_count"] is None
    assert card["comment_count"] == 11 and card["danmaku"] == 4
    assert card["duration_sec"] == 1200 and card["description"] == "摄影教程"
    assert card["category_id"] == 95 and card["published_at"] == 1718339400
    empty = await fetch(api, q, "site", first.next_position)
    assert empty.items == [] and empty.next_position is not None
    last = await fetch(api, q, "site", empty.next_position)
    assert last.next_position is None and last.items[0]["uploader_id"] == 29
    assert [(c.args, c.kwargs) for c in api.get.await_args_list] == [
        (("uploads",), {"mid": mid, "pn": page, "ps": 20, "order": "pubdate"})
        for mid, page in ((17, 1), (17, 2), (29, 1))
    ]
    api.detail.assert_not_awaited()


async def test_uploads_respect_smaller_server_page_size_and_do_not_claim_another_owner():
    api = AsyncMock()
    api.get.return_value = {
        "list": {"vlist": [dict(VIDEO, owner={"mid": 55}), dict(VIDEO, mid=17, owner={"mid": 55})]},
        "page": {"count": 3, "pn": 1, "ps": 2},
    }
    q = Query(uploader_ids=(17,))
    page = await fetch(api, q, "site", None)
    assert page.next_position is not None and page.reported_total == 3
    assert [row["uploader_id"] for row in page.items] == [55, None]
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        # Server unexpectedly repeated page 1. Do not present it as the last page.
        await fetch(api, q, "site", page.next_position)
    assert [c.kwargs["pn"] for c in api.get.await_args_list] == [1, 2]


async def test_upload_rate_limit_never_falls_back_to_search_or_another_uid():
    api = AsyncMock()
    api.get.side_effect = SuiError("RATE_LIMITED")
    query = Query(query="摄影", uploader_ids=(17, 29))
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await fetch(api, query, "site", None)
    api.get.assert_awaited_once_with("uploads", mid=17, pn=1, ps=20, order="pubdate")
    api.detail.assert_not_awaited()


async def test_popular_never_sends_local_filters_or_uses_an_upload_route():
    api = AsyncMock()
    item = dict(
        VIDEO,
        aid=23,
        tid=95,
        tidv2=21,
        tname="数码",
        pubdate=1718339400,
        desc="摄影幕后",
        owner={"name": "阿甲", "mid": 17, "face": AVATAR},
        stat={"view": 0, "reply": 6, "like": 8, "favorite": 3, "danmaku": 2},
    )
    api.get.side_effect = [
        {"list": [item], "no_more": False},
        {"list": [dict(VIDEO, mid=29, owner=None, stat=None)], "no_more": True},
    ]
    q = Query(scopes=("popular",), query="摄影", uploader_ids=(17, 29), category_id=95)
    first = await fetch(api, q, "popular", None)
    api.get.assert_awaited_once_with("popular", pn=1, ps=20)
    card = first.items[0]
    assert card["match"] == {"scope": "popular", "match_mode": "local", "hit_fields": []}
    assert card["uploader_id"] == 17 and card["uploader"] == "阿甲"
    assert card["uploader_avatar"] == "https:" + AVATAR and card["description"] == "摄影幕后"
    assert card["views"] == 0 and card["likes"] == 8 and card["favorite_count"] == 3
    assert card["comment_count"] == 6 and card["danmaku"] == 2
    assert card["category_id"] == 95 and card["category_name"] == "数码"
    last = await fetch(api, q, "popular", first.next_position)
    assert last.next_position is None and last.items[0]["uploader_id"] is None
    assert last.items[0]["views"] is None and last.items[0]["likes"] is None
    api.get.assert_awaited_with("popular", pn=2, ps=20)
    api.detail.assert_not_awaited()


@pytest.mark.parametrize("entries", [[], [VIDEO]])
async def test_popular_stops_if_the_same_nonterminal_page_is_returned_forever(entries):
    # Unlike the other endpoints this list doesn't echo the server page number.
    api = AsyncMock()
    api.get.return_value = {"list": entries, "no_more": False}
    query = Query(scopes=("popular",), query="未命中")
    first = await fetch(api, query, "popular", None)
    assert first.next_position is not None
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await fetch(api, query, "popular", first.next_position)
    assert api.get.await_count == 2


async def test_uploader_candidates_keep_homonyms_and_advance_only_in_user_search():
    user = {
        "type": "bili_user",
        "uname": "<em class='keyword'>阿甲</em> &amp; 朋友",
        "mid": 321,
        "fans": 0,
        "videos": 13,
        "official_verify": {"type": 0, "desc": "摄影师", "extra": "secret"},
        "res": [{"token": "secret"}],
    }
    users = [user, dict(user, mid=322, official_verify={"type": -1})]
    api = AsyncMock()
    api.get.side_effect = [
        {"numPages": 2, "result": [CARD, *users]},
        {"numPages": 2, "result": [CARD, *users]},
        {"numPages": 2, "result": [dict(user, mid=323, official_verify=None)]},
    ]
    first = await uploaders(api, query=" 阿甲 ", limit=1)
    assert first["items"] == [
        {
            "uploader_id": 321,
            "uploader": "阿甲 & 朋友",
            "fans": 0,
            "video_count": 13,
            "verified": True,
            "verification_desc": "摄影师",
        }
    ]
    token = first["next_cursor"]
    assert token and "阿甲" not in token
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await uploaders(api, query="乙", cursor=token)
    result = await uploaders(api, query="阿甲", limit=42, cursor=token)
    assert result["next_cursor"] is None
    assert [(c["uploader_id"], c["verified"]) for c in result["items"]] == [
        (322, False),
        (323, None),
    ]
    assert [(c.args, c.kwargs) for c in api.get.await_args_list] == [
        (("search",), {"keyword": "阿甲", "search_type": "bili_user", "page": pn, "page_size": 10})
        for pn in (1, 1, 2)
    ]
    api.detail.assert_not_awaited()


async def test_a_personal_keyword_cannot_accidentally_be_sent_to_the_public_routes():
    api = AsyncMock()
    api.get.return_value = {"numResults": 0}
    q = Query(scopes=("history",), query="仅个人")
    for scope in ("history", "site", "popular"):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await fetch(api, q, scope, None)
    api.get.assert_not_awaited()


async def test_uploader_search_rejects_invalid_requests_and_malformed_identities():
    api = AsyncMock()
    for args in ({"query": "  "}, {"query": "甲", "limit": True}, {"query": "甲", "limit": 0}):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await uploaders(api, **args)
    api.get.assert_not_awaited()
    for bad in ({"mid": True, "uname": "甲"}, {"mid": 11, "uname": ""}, {"uname": "甲"}):
        api.get.return_value = {"result": [bad]}
        with pytest.raises(SuiError, match="BAD_RESPONSE"):
            await uploaders(api, query="甲")


def test_shared_avatar_accepts_only_static_face_urls():
    assert avatar(AVATAR) == avatar("http:" + AVATAR) == "https:" + AVATAR
    for value in (
        None,
        AVATAR + "?token=secret",
        AVATAR + "#fragment",
        AVATAR.replace("/face/", "/archive/"),
        AVATAR.replace("i1.", "evil."),
    ):
        assert avatar(value) is None


async def test_upstream_total_is_metadata_not_a_filter_and_unknowns_stay_unknown():
    api = AsyncMock()
    data = dict(
        VIDEO,
        uid=999,
        mid=0,
        play=0,
        review=0,
        favorites=None,
        like=False,
        upic=AVATAR + "?token=secret",
        description=None,
        senddate=1718339400,
        hit_columns=["tag", {}, "https://example.invalid/?token=secret"],
        tag="",
    )
    api.get.return_value = {
        "result": [dict(data, danmaku=0, video_review=8), dict(data, danmaku=None, video_review=3)],
        "numPages": 1,
        "numResults": 0,
    }
    batch = await fetch(api, Query(query="摄影"), "site", None)
    assert batch.reported_total == 0 and len(batch.items) == 2
    assert [row["danmaku"] for row in batch.items] == [0, 3]
    for row in batch.items:
        assert row["views"] == row["comment_count"] == 0
        assert row["match"]["hit_fields"] == ["tag"]
        assert "secret" not in str(row)
        for key in (
            "uploader_id",
            "published_at",
            "favorite_count",
            "likes",
            "uploader_avatar",
            "description",
            "tags",
            "flags",
        ):
            assert row[key] is None
