"""Offline tests through the per-session search and fetch boundary."""

from dataclasses import replace
from unittest.mock import AsyncMock, call

import pytest

from suibili.contracts import SuiError
from suibili.explore.search_flow import SearchFlow
from suibili.explore.search_types import Batch, Query

A, B, C, D = "BV1234567890", "BVabcdefghij", "BVABCDEFGHIJ", "BV0000000000"


def video(bvid, scope="history", *, match=None, **fields):
    return {
        "bvid": bvid,
        "title": "新相机",
        "uploader": "甲",
        "views": 0,
        "match": {"scope": scope, "match_mode": "local", "hit_fields": [], **(match or {})},
        **fields,
    }


async def test_native_tag_only_hit_keeps_evidence_and_only_requested_extra_fields():
    match = {"scope": "site", "match_mode": "native", "hit_fields": ["tag"]}
    item = video(A, "site", match=match, tags=["摄影"], description="相机", flags={"is_pay": True})
    fetch = AsyncMock(return_value=Batch([item], reported_total=42))
    result = await SearchFlow().run(Query(query="摄影", include=("tags",)), fetch)
    fetch.assert_awaited_once_with("site", None)
    (row,) = result["items"]
    assert row["bvid"] == A and row["views"] == 0 and row["tags"] == ["摄影"]
    assert row["matches"] == [match]
    assert not {"match", "flags", "description", "uploader_avatar"} & row.keys()
    assert "match" in item and "description" in item
    coverage = result["coverage"]["site"]
    assert coverage["reported_total"] == 42 and coverage["scanned"] == 1
    assert coverage["matched"] == 1 and coverage["complete"] and coverage["error"] is None
    assert result["next_cursor"] is None and not result["match_updates"]


async def test_filters_apply_to_one_part_before_combining_and_count_unknown_authors():
    q = Query(scopes=("history",), query="CAM  X", uploader_ids=(1, 2), duration="10_to_30m")
    part = {"part_title": "演示 cam\tx", "page": 5, "cid": 555, "url": f"{C}?p=5"}
    rows = [
        video(A, uploader_id=1, duration_sec=600, match={"page": 1}),
        video(A, uploader_id=1, duration_sec=599, match=part),
        video(B, uploader_id=3, duration_sec=610, match=part),
        video(B, uploader_id=None, duration_sec=610, match=part),
        video(C, uploader_id=2, duration_sec=600, match=part, url=part["url"]),
        video(D, uploader_id=1, duration_sec=1799, tags=["CAM X"], description="cam   x"),
    ]
    out = await SearchFlow().run(q, AsyncMock(return_value=Batch(rows)))
    assert [r["bvid"] for r in out["items"]] == [C, D]
    first, second = out["items"]
    assert first["url"] == part["url"]
    assert first["matches"] == [
        {"scope": "history", "match_mode": "local", "hit_fields": ["part_title"], **part}
    ]
    assert second["matches"][0]["hit_fields"] == ["tags", "description"]
    assert "tags" not in second and "description" not in second
    assert rows[-1]["match"]["hit_fields"] == []
    stats = out["coverage"]["history"]
    assert stats["scanned"] == 6 and stats["matched"] == 2
    assert stats["unknown_uploader_count"] == 1


async def test_native_rechecks_numeric_filters_and_reports_unverifiable_fields_separately():
    match = {"match_mode": "native", "hit_fields": ["tag"]}
    good = video(A, "site", match=match, published_at=100, category_id=95, duration_sec=1800)
    q = Query(
        query="摄影", published_from=100, published_before=200, category_id=95, duration="30_to_60m"
    )
    rows = [
        dict(good, bvid=B, published_at=99),
        dict(good, bvid=B, category_id=1),
        dict(good, bvid=B, published_at=200),
        dict(good, bvid=B, duration_sec=3600),
        dict(good, bvid=B, duration_sec=None, published_at=None, category_id=None),
        good,
        dict(good, bvid=C, published_at=199, duration_sec=3599),
    ]
    out = await SearchFlow().run(q, AsyncMock(return_value=Batch(rows)))
    assert [r["bvid"] for r in out["items"]] == [A, C]
    stats = out["coverage"]["site"]
    assert stats["unknown_category_count"] == stats["unknown_published_count"] == 1
    assert stats["unknown_duration_count"] == 1 and stats["unknown_uploader_count"] == 0
    assert stats["matched"] == 2 and stats["scanned"] == 7


async def test_round_robin_keeps_its_turn_and_page_tails_across_limit_changes():
    flow = SearchFlow()
    q = Query(scopes=("history", "favorites", "toview"), query="相机")
    history = Batch([video(A), video(B)], "p2")
    hidden = Batch([], (101, 2))
    later = Batch([video(C, "toview"), video(D, "toview")])
    fetch = AsyncMock(side_effect=[history, hidden, later])

    first = await flow.run(q, fetch, limit=1)
    assert [c["bvid"] for c in first["items"]] == [A]
    fetch.assert_awaited_once_with("history", None)
    assert first["next_cursor"] and not first["coverage"]["history"]["complete"]
    second = await flow.run(q, fetch, limit=2, cursor=first["next_cursor"])
    assert [c["bvid"] for c in second["items"]] == [C, B]
    assert fetch.await_args_list == [call(scope, None) for scope in q.scopes]

    e, f = "BV0000000001", "BV0000000002"
    # The second call must not have saved the old transport in its cursor.
    resume = AsyncMock(
        side_effect=[
            Batch([video(e, "favorites", match={"media_id": 101})]),
            Batch([video(A, title="无关")], "p3"),
            Batch([], "p4"),
            Batch([video(f)]),
        ]
    )
    last = await flow.run(q, resume, cursor=second["next_cursor"], limit=50)
    assert [c["bvid"] for c in last["items"]] == [e, D, f]
    assert resume.await_args_list == [
        call("favorites", (101, 2)),
        call("history", "p2"),
        call("history", "p3"),
        call("history", "p4"),
    ]
    assert last["next_cursor"] is None
    assert all(stats["complete"] for stats in last["coverage"].values())
    assert last["coverage"]["history"]["scanned"] == 4
    assert last["coverage"]["history"]["matched"] == 3
    assert not first["coverage"]["history"]["complete"]


async def test_cursor_is_opaque_one_use_and_bound_to_every_filter_and_session():
    flow = SearchFlow()
    q = Query(scopes=("history", "popular"), query="新相机")
    first = await flow.run(q, AsyncMock(return_value=Batch([video(A), video(B)])), limit=1)
    token = first["next_cursor"]
    assert q.query not in token
    fetch = AsyncMock(return_value=Batch([]))
    for other in (
        replace(q, query="其他"),
        replace(q, scopes=("popular", "history")),
        replace(q, uploader_ids=(3,)),
        replace(q, category_id=3),
        replace(q, published_before=333),
        replace(q, include=("tags",)),
    ):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await flow.run(other, fetch, cursor=token)
    for session, invalid in ((SearchFlow(), token), (flow, ""), (flow, "x" * 5000)):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await session.run(q, fetch, cursor=invalid)
    for limit in (0, -1, True):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await flow.run(q, fetch, cursor=token, limit=limit)
    fetch.assert_not_awaited()
    out = await flow.run(q, fetch, cursor=token)
    assert [r["bvid"] for r in out["items"]] == [B] and not out["next_cursor"]
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await flow.run(q, fetch, cursor=token)


async def test_a_session_retains_only_bounded_recent_independent_searches():
    q = Query(scopes=("history",))
    flow = SearchFlow()
    fetch = AsyncMock(return_value=Batch([video(A), video(B)]))
    tokens = [(await flow.run(q, fetch, limit=1))["next_cursor"] for _ in range(32)]
    unused = AsyncMock()
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await flow.run(q, unused, cursor=tokens[0])
    for token in tokens[-2:]:
        assert (await flow.run(q, unused, cursor=token))["items"][0]["bvid"] == B
    unused.assert_not_awaited()


async def test_same_bv_combines_parts_and_public_folders_without_losing_the_original_part():
    q = Query(scopes=("history", "favorites"), folder_ids=(101, 205), include=("tags",))
    part2 = {"page": 2, "cid": 11, "view_at": 555, "url": f"{A}?p=2", "finished": False}
    part5 = {"page": 5, "cid": 55, "view_at": 444, "url": f"{A}?p=5", "finished": True}
    history = Batch(
        [
            video(A, match=part2, url=part2["url"]),
            video(A, match=part5, url=part5["url"]),
            video(None),
            video(None),
        ]
    )
    folder = Batch(
        [
            video(A, "favorites", match={"media_id": 101}, tags=["相机"], views=123),
            video(A, "favorites", match={"media_id": 205}),
            video(B, "favorites", match={"media_id": 205}),
        ]
    )
    out = await SearchFlow().run(q, AsyncMock(side_effect=[history, folder]))
    assert [r["bvid"] for r in out["items"]] == [A, B, None, None]
    row = out["items"][0]
    assert row["url"] == part2["url"] and row["views"] == 0 and row["tags"] == ["相机"]
    assert row["matches"] == [
        history.items[0]["match"],
        history.items[1]["match"],
        folder.items[0]["match"],
        folder.items[1]["match"],
    ]
    assert out["next_cursor"] is None and out["match_updates"] == []


async def test_duplicate_waiting_in_two_scopes_then_new_matches_for_an_earlier_bv():
    q = Query(scopes=("history", "favorites"))
    h2 = video(A, match={"cid": 2, "page": 2})
    h5 = video(A, match={"cid": 5, "page": 5})
    f1 = video(A, "favorites", match={"media_id": 101})
    f2 = video(A, "favorites", match={"media_id": 205})
    same = video(C, "favorites", match={"media_id": 101})
    fetch = AsyncMock(
        side_effect=[
            Batch([h2, video(C)], "h2"),
            Batch([video(B, "favorites"), same], "f2"),
            Batch([same, f1, f2, video(D, "favorites")]),
            Batch([h2, h5]),
        ]
    )
    flow = SearchFlow()
    result = await flow.run(q, fetch, limit=3)
    assert [r["bvid"] for r in result["items"]] == [A, B, C]
    assert [m["scope"] for m in result["items"][2]["matches"]] == ["history", "favorites"]
    assert fetch.await_count == 2
    last = await flow.run(q, fetch, cursor=result["next_cursor"])
    assert [r["bvid"] for r in last["items"]] == [D]
    assert last["match_updates"] == [
        {"bvid": A, "matches": [f1["match"], f2["match"], h5["match"]]}
    ]
    assert result["items"][0]["matches"] == [h2["match"]]
    assert last["next_cursor"] is None and fetch.await_count == 4


async def test_rate_limit_pauses_every_lane_and_resumes_exactly_at_the_failed_fetch():
    q = Query(scopes=("history", "favorites", "popular"))
    fetch = AsyncMock(
        side_effect=[
            Batch([video(A), video(B), video(C)]),
            Batch([], (101, 3)),
            Batch([], 2),
            SuiError("RATE_LIMITED"),
        ]
    )
    flow = SearchFlow()
    paused = await flow.run(q, fetch)
    assert fetch.await_args_list == [
        call("history", None),
        call("favorites", None),
        call("popular", None),
        call("favorites", (101, 3)),
    ]
    assert [r["bvid"] for r in paused["items"]] == [A, B]
    assert paused["next_cursor"] and paused["partial_error"] == "RATE_LIMITED"
    assert paused["coverage"]["favorites"]["error"] == "RATE_LIMITED"
    assert not any(s["complete"] for s in paused["coverage"].values())

    resume = AsyncMock(side_effect=[Batch([video(D, "favorites")]), Batch([])])
    out = await flow.run(q, resume, cursor=paused["next_cursor"])
    assert resume.await_args_list == [call("favorites", (101, 3)), call("popular", 2)]
    assert [r["bvid"] for r in out["items"]] == [D, C]
    assert out["next_cursor"] is None and not out.get("partial_error")
    assert all(s["complete"] and not s["error"] for s in out["coverage"].values())
    assert paused["coverage"]["favorites"]["error"] == "RATE_LIMITED"


@pytest.mark.parametrize("error", ["RATE_LIMITED", "LOGIN_REQUIRED", "ACCESS_DENIED"])
async def test_unavailable_first_scope_is_not_reported_as_an_empty_success(error):
    q = Query(scopes=("history", "favorites"))
    fetch = AsyncMock(side_effect=[SuiError(error), SuiError(error)])
    flow = SearchFlow()
    out = await flow.run(q, fetch)
    assert out["error"] == error and out["items"] == []
    assert not any(s["complete"] for s in out["coverage"].values())
    if error == "RATE_LIMITED":
        fetch.assert_awaited_once_with("history", None)
        assert out["next_cursor"]
        resumed = await flow.run(q, AsyncMock(return_value=Batch([])), cursor=out["next_cursor"])
        assert not resumed.get("error") and not resumed["next_cursor"]
    else:
        assert fetch.await_count == 2 and out["next_cursor"] is None


async def test_an_unusable_author_filter_and_a_denied_folder_do_not_hide_healthy_results():
    q = Query(scopes=("favorites", "history", "toview"), uploader_ids=(1,))
    history = Batch([video(A, uploader_id=1), video(B, uploader_id=1)])
    missing = Batch([video(C, "toview", uploader_id=value) for value in (None, 0, True)])
    fetch = AsyncMock(side_effect=[SuiError("ACCESS_DENIED"), history, missing])
    flow = SearchFlow()
    first = await flow.run(q, fetch, limit=1)
    assert [r["bvid"] for r in first["items"]] == [A]
    assert not first["coverage"]["favorites"]["complete"]
    assert first["coverage"]["favorites"]["error"] == "ACCESS_DENIED"
    last = await flow.run(q, fetch, cursor=first["next_cursor"])
    assert last["partial_error"] == "ACCESS_DENIED" and not last.get("error")
    assert [r["bvid"] for r in last["items"]] == [B]
    stats = last["coverage"]["toview"]
    assert stats["scanned"] == stats["unknown_uploader_count"] == 3
    assert stats["complete"] and stats["unavailable_filters"] == ["uploader_ids"]
    assert not last["next_cursor"] and fetch.await_count == 3


async def test_invalidate_favorites_discards_buffered_cards_without_resetting_history():
    flow = SearchFlow()
    mixed = Query(scopes=("favorites", "history"))
    single = Query(scopes=("history",))
    fetch = AsyncMock(
        side_effect=[
            Batch([video(A, "favorites"), video(B, "favorites")]),
            Batch([video(C), video(D)]),
        ]
    )
    first = await flow.run(mixed, fetch, limit=1)
    second = await flow.run(single, fetch, limit=1)
    flow.invalidate("favorites")
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await flow.run(mixed, fetch, cursor=first["next_cursor"])
    out = await flow.run(single, fetch, cursor=second["next_cursor"])
    assert [r["bvid"] for r in out["items"]] == [D] and fetch.await_count == 2


@pytest.mark.parametrize("middle", [[], [Batch([], "p3")]])
async def test_an_upstream_cursor_cycle_stops_without_losing_confirmed_hits(middle):
    q = Query(scopes=("history",))
    flow = SearchFlow()
    fetch = AsyncMock(side_effect=[Batch([video(A)], "p2"), *middle, Batch([video(B)], "p2")])
    first = await flow.run(q, fetch, limit=1)
    last = await flow.run(q, fetch, cursor=first["next_cursor"])
    assert [r["bvid"] for r in last["items"]] == [B]
    assert not last["coverage"]["history"]["complete"]
    assert last["coverage"]["history"]["error"] == last["partial_error"] == "BAD_RESPONSE"
    assert last["next_cursor"] is None and fetch.await_count == 2 + len(middle)


async def test_folder_filter_only_constrains_favorites_while_author_and_query_apply_everywhere():
    q = Query(
        scopes=("history", "favorites", "site"),
        folder_ids=(11, 22),
        uploader_ids=(7,),
        query="alice",
    )
    history = Batch([video(A, uploader="Alice", uploader_id=7)])
    folders = Batch(
        [
            video(B, "favorites", uploader="Alice", uploader_id=7, match={"media_id": 33}),
            video(C, "favorites", uploader="Alice", uploader_id=7, match={"media_id": 22}),
        ]
    )
    uploads = Batch(
        [
            video(D, "site", uploader="other", uploader_id=7),
            video(B, "site", uploader="Alice", uploader_id=123),
        ]
    )
    out = await SearchFlow().run(q, AsyncMock(side_effect=[history, folders, uploads]))
    assert [r["bvid"] for r in out["items"]] == [A, C]
    assert [r["matches"][0]["hit_fields"] for r in out["items"]] == [["uploader"], ["uploader"]]


async def test_unresolved_history_parts_keep_their_names_and_never_borrow_a_first_part_url():
    q = Query(scopes=("history", "toview"))
    history = Batch(
        [
            video(A, match={"part_title": title, "page": None, "cid": None, "url": None})
            for title in ("上篇", "下篇")
        ]
    )
    toview = Batch([video(A, "toview", url=f"https://www.bilibili.com/video/{A}/")])
    out = await SearchFlow().run(q, AsyncMock(side_effect=[history, toview]))
    (row,) = out["items"]
    assert row["url"] is None
    assert [m.get("part_title") for m in row["matches"]] == ["上篇", "下篇", None]


async def test_expired_ticket_discards_pending_and_unread_private_lanes_but_keeps_public_hits():
    q = Query(scopes=("toview", "history", "favorites", "popular"))
    flow = SearchFlow()
    initial = Batch([video(n, "toview") for n in (A, B, C)])
    first = await flow.run(q, AsyncMock(return_value=initial), limit=1)
    assert [r["bvid"] for r in first["items"]] == [A]

    async def resume(scope, position):
        if scope == "history":
            raise SuiError("SESSION_EXPIRED")
        if scope == "popular":
            return Batch([video(C, "popular")])
        return Batch([video(D, "favorites")])

    fetch = AsyncMock(side_effect=resume)
    result = await flow.run(q, fetch, cursor=first["next_cursor"])
    assert fetch.await_args_list == [call("history", None), call("popular", None)]
    assert [r["bvid"] for r in result["items"]] == [C]
    assert [m["scope"] for m in result["items"][0]["matches"]] == ["popular"]
    for scope in ("history", "favorites", "toview"):
        assert result["coverage"][scope]["error"] == "SESSION_EXPIRED"
        assert not result["coverage"][scope]["complete"]
    assert result["coverage"]["popular"]["complete"]
    assert result["partial_error"] == "SESSION_EXPIRED" and result["next_cursor"] is None
