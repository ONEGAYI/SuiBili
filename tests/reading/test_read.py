"""Synthetic API fixtures only: no account, WBI, or media download."""

import asyncio
import json

import pytest

from suibili.contracts import SuiError
from suibili.explore import danmaku
from suibili.reading import extract

URL = "BV1234567890?p=4"
DETAIL = {
    "bvid": "BV1234567890",
    "page": 4,
    "aid": 100,
    "cid": 444,
    "mid": 990,
    "title": "课",
    "uploader": "讲师",
    "part_title": "第四课",
    "duration_sec": 90,
}
MANUAL = {"lan": "zh-CN", "subtitle_url": "//aisubtitle.hdslb.com/private"}
AI = {"lan": "ai-zh", "subtitle_url": "https://aisubtitle.hdslb.com/private-ai"}
CUES = [
    {"from": i + 0.05, "to": i + 0.875, "content": f"{'DSP' if i % 2 else 'FFT'} #{i}"}
    for i in range(10)
]


class Fake:
    authenticated = True

    def __init__(self):
        self.calls = []
        self.metadata = DETAIL
        self.profile = {"isLogin": True}
        self.player = {
            "view_points": [{"from": 0, "to": 2, "content": "序", "img_url": "private"}],
            "subtitle": {"subtitles": [AI, MANUAL]},
        }
        self.summary = {
            "code": 0,
            "model_result": {
                "summary": "摘要",
                "outline": [
                    {
                        "timestamp": 4.5,
                        "title": "基础",
                        "part_outline": [{"timestamp": 5, "content": "傅里叶"}],
                    }
                ],
                "debug": "private",
            },
        }
        self.document = {"body": CUES, "note": "private"}

    async def detail(self, url):
        self.calls.append(("detail", url))
        return self.metadata

    async def get(self, endpoint, **params):
        self.calls.append((endpoint, params))
        item = {"player": self.player, "summary": self.summary, "profile": self.profile}[endpoint]
        if isinstance(item, Exception):
            raise item
        return item

    async def subtitle(self, url):
        self.calls.append(("subtitle", url))
        if isinstance(self.document, Exception):
            raise self.document
        return self.document


async def test_overview_uses_selected_part_and_bounded_manual_samples():
    api = Fake()
    data = await extract(api, URL, limit=3)
    assert ("detail", URL) in api.calls
    assert ("player", {"bvid": DETAIL["bvid"], "cid": 444, "aid": 100}) in api.calls
    assert ("summary", {"bvid": DETAIL["bvid"], "cid": 444, "up_mid": 990}) in api.calls
    assert ("subtitle", MANUAL["subtitle_url"]) in api.calls
    assert data["timeline_version"] == 1
    assert (data["bvid"], data["cid"], data["page"]) == (DETAIL["bvid"], 444, 4)
    assert data["part_title"] == "第四课" and data["duration_sec"] == 90
    assert data["chapters"] == [{"start_ms": 0, "end_ms": 2000, "title": "序"}]
    assert data["summary"] == {
        "source": "platform_ai",
        "text": "摘要",
        "outline": [
            {"start_ms": 4500, "title": "基础", "points": [{"start_ms": 5000, "text": "傅里叶"}]}
        ],
    }
    assert (data["subtitle_status"], data["source"], data["language"]) == (
        "available",
        "manual",
        "zh-CN",
    )
    assert data["items"][0] == {"start_ms": 50, "end_ms": 875, "text": "FFT #0"}
    assert data["items"][-1]["start_ms"] == 9050
    assert len(data["items"]) == 3 and data["total"] == 10 and data["next_cursor"] is None
    assert "private" not in json.dumps(data) and "mid" not in data and "aid" not in data


async def test_requested_language_and_missing_optional_sections():
    api = Fake()
    api.player["view_points"] = [None, {"from": -42}, "private"]
    api.summary = SuiError("NETWORK_ERROR")
    data = await extract(api, URL, lang="ai-zh", mode="page", limit=1)
    assert ("subtitle", AI["subtitle_url"]) in api.calls
    assert data["source"] == "platform_ai" and data["language"] == "ai-zh"
    assert data["items"][0]["text"] == "FFT #0"
    assert data["summary"] is None and data["chapters"] == []


async def test_query_and_window_before_paging():
    api = Fake()
    cursor, found = None, []
    for _ in range(3):
        data = await extract(
            api, URL, query="dSp", at_ms=5000, window_ms=3000, cursor=cursor, limit=1
        )
        assert data["total"] == 3 and len(data["items"]) == 1
        found.extend(i["text"] for i in data["items"])
        cursor = data["next_cursor"]
    assert found == ["DSP #3", "DSP #5", "DSP #7"] and cursor is None
    assert (await extract(api, URL, at_ms=5200, window_ms=0))["items"][0]["text"] == "DSP #5"
    miss = await extract(api, URL, query="does not exist")
    assert miss["items"] == [] and miss["subtitle_status"] == "available"


async def test_filtered_continuation_reuses_only_projected_data_across_page_sizes():
    api = Fake()
    cache = {}
    options = dict(cache=cache, query="dSp", at_ms=5000, window_ms=3000, lang="zh")
    first = await extract(api, URL + "&private=1", limit=1, **options)
    assert first["total"] == 3 and first["items"][0]["text"] == "DSP #3"
    first["chapters"][0]["title"] = "被调用方修改"
    last = await extract(api, first["url"], cursor=first["next_cursor"], limit=2, **options)
    assert [item["text"] for item in last["items"]] == ["DSP #5", "DSP #7"]
    assert last["total"] == 3 and last["next_cursor"] is None
    assert last["chapters"][0]["title"] == "序" and last["language"] == "zh-CN"
    assert [action for action, _ in api.calls] == ["detail", "player", "subtitle"]
    assert "private" not in repr(cache) and "mid" not in repr(cache)


@pytest.mark.parametrize("read", [extract, danmaku])
@pytest.mark.parametrize("failed_refresh", [False, True])
@pytest.mark.parametrize("old_url", [URL, "av100?p=4"])
async def test_late_timeline_load_cannot_reverse_a_newer_refresh(read, failed_refresh, old_url):
    api = Fake()
    started, release = asyncio.Event(), asyncio.Event()
    fetches = 0

    async def timeline(_):
        nonlocal fetches
        fetches += 1
        if fetches == 1:
            started.set()
            await release.wait()
            letters = "ACD"
        elif fetches == 2 and failed_refresh:
            raise SuiError("RATE_LIMITED")
        else:
            letters = "ABCD"
        if read is danmaku:
            body = "".join(f'<d p="{i}">{c}</d>' for i, c in enumerate(letters))
            return f"<i>{body}</i>".encode()
        return {"body": [{"from": i, "to": i + 1, "content": c} for i, c in enumerate(letters)]}

    api.subtitle = api.danmaku = timeline
    opts = dict(cache={}, limit=2)
    if read is extract:
        opts["mode"] = "page"
    delayed = asyncio.create_task(read(api, old_url, **opts))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        if failed_refresh and read is danmaku:
            with pytest.raises(SuiError, match="RATE_LIMITED"):
                await read(api, URL, **opts)
        else:
            current = await read(api, URL, **opts)
            if failed_refresh:
                assert current["subtitle_status"] == "rate_limited"
            else:
                assert current["total"] == 4
    finally:
        release.set()
        older = await delayed
    assert older["total"] == 3
    cursor = (older if failed_refresh else current)["next_cursor"]
    last = await read(api, URL, cursor=cursor, **opts)
    assert last["total"] == 4 and [row["text"] for row in last["items"]] == ["C", "D"]
    assert fetches == (3 if failed_refresh else 2)


async def test_short_link_resolved_after_a_failed_canonical_refresh_cannot_fill_the_cache():
    old, new = Fake(), Fake()
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_detail(url):
        started.set()
        await release.wait()
        return DETAIL

    old.detail = slow_detail
    old.document = {"body": CUES[:3]}
    new.document = SuiError("RATE_LIMITED")
    opts = dict(mode="page", limit=2, cache={})
    delayed = asyncio.create_task(extract(old, "https://b23.tv/test", **opts))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert (await extract(new, URL, **opts))["subtitle_status"] == "rate_limited"
    finally:
        release.set()
        first = await delayed
    new.document = {"body": CUES}
    tail = await extract(new, URL, cursor=first["next_cursor"], **opts)
    assert tail["total"] == 10 and len(new.calls) == 6


async def test_continuation_expires_from_original_fetch_and_does_not_keep_errors(monkeypatch):
    from suibili.reading import continuation

    now = 1000
    monkeypatch.setattr(continuation, "monotonic", lambda: now)
    api = Fake()
    options = dict(mode="page", limit=1, cache={})
    first = await extract(api, URL, **options)
    now += 299
    second = await extract(api, URL, cursor=first["next_cursor"], **options)
    assert len(api.calls) == 3
    now += 1
    api.document = SuiError("RATE_LIMITED")
    failed = await extract(api, URL, cursor=second["next_cursor"], **options)
    assert failed["subtitle_status"] == "rate_limited" and not failed["items"]
    api.document = {"body": [dict(row, content="新字幕") for row in CUES]}
    again = await extract(api, URL, cursor=second["next_cursor"], **options)
    assert again["items"][0]["text"] == "新字幕"
    assert [op for op, _ in api.calls] == ["detail", "player", "subtitle"] * 3


async def test_only_four_most_recent_part_reads_are_kept_in_one_cache():
    api = Fake()
    options = dict(mode="page", limit=1, cache={})
    pages = []
    for p in range(1, 6):
        api.metadata = dict(DETAIL, page=p, cid=440 + p)
        pages.append(await extract(api, f"BV1234567890?p={p}", **options))
    assert len(api.calls) == 15
    for p in (2, 1):
        prior = pages[p - 1]
        api.metadata = dict(DETAIL, page=p, cid=440 + p)
        page = await extract(api, prior["url"], cursor=prior["next_cursor"], **options)
        assert page["cid"] == prior["cid"]
    assert [op for op, _ in api.calls[15:]] == ["detail", "player", "subtitle"]
    assert api.calls[15] == ("detail", pages[0]["url"])


@pytest.mark.parametrize("reference", ["BV1234567890", "av100", "https://b23.tv/test"])
async def test_can_continue_with_the_canonical_part_url_in_the_result(reference):
    api = Fake()
    api.metadata = dict(DETAIL, page=1)
    options = dict(mode="page", limit=1, cache={})
    first = await extract(api, reference, **options)
    second = await extract(api, first["url"], cursor=first["next_cursor"], **options)
    assert second["items"][0]["text"] == "DSP #1" and len(api.calls) == 3
    third = await extract(api, first["bvid"], cursor=second["next_cursor"], **options)
    assert third["items"][0]["text"] == "FFT #2" and len(api.calls) == 3


async def test_cached_pages_still_reject_other_tracks_parts_and_filters_and_recheck_access():
    api = Fake()
    options = dict(mode="page", limit=2, cache={})
    first = await extract(api, URL, **options)
    options["cursor"] = first["next_cursor"]
    for changed in ({"lang": "ai-zh"}, {"query": "FFT"}, {"window_ms": 50}, {"at_ms": 5000}):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await extract(api, URL, **options, **changed)
    api.metadata = dict(DETAIL, page=5, cid=555)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await extract(api, "BV1234567890?p=5", **options)
    api.metadata = DETAIL
    api.authenticated = False
    api.player = {"need_login_subtitle": True}
    anonymous = await extract(api, URL, **options)
    assert anonymous["subtitle_status"] == "login_required" and not anonymous["items"]


async def test_cursor_tied_to_part_language_and_filter():
    api = Fake()
    first = await extract(api, URL, mode="page", limit=4)
    cursor = first["next_cursor"]
    assert isinstance(cursor, str)
    second = await extract(api, URL, mode="page", cursor=cursor, limit=6)
    assert second["next_cursor"] is None and second["items"][0]["start_ms"] == 4050
    for extra in ({"query": "DSP"}, {"lang": "ai-zh"}, {"at_ms": 3000}):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            await extract(api, URL, mode="page", cursor=cursor, **extra)
    api.metadata = {**DETAIL, "cid": 445}
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        await extract(api, URL, mode="page", cursor=cursor)


@pytest.mark.parametrize(
    "args",
    [
        {"at_ms": -1},
        {"at_ms": True},
        {"window_ms": -1},
        {"limit": 0},
        {"limit": 101},
        {"mode": "unknown"},
        {"lang": "../../path"},
        {"query": " "},
        {"cursor": "history:2"},
        {"cursor": "x" * 1024},
        {"cursor": 3},
    ],
)
async def test_invalid_options_do_not_contact_apis(args):
    api = Fake()
    with pytest.raises(SuiError, match="INVALID_CURSOR" if "cursor" in args else "INVALID_REQUEST"):
        await extract(api, URL, **args)
    assert api.calls == []


@pytest.mark.parametrize(
    "authenticated,player,status",
    [
        (True, {"subtitle": {"subtitles": []}}, "none"),
        (False, {"subtitle": {"subtitles": []}}, "login_required"),
        (True, {"need_login_subtitle": True, "subtitle": {"subtitles": []}}, "login_required"),
        (True, {}, "unavailable"),
        (True, {"subtitle": {"subtitles": [None]}}, "unavailable"),
        (True, {"subtitle": {"subtitles": [{"lan": "zh-CN"}]}}, "unavailable"),
        (True, SuiError("RATE_LIMITED"), "rate_limited"),
        (True, SuiError("ACCESS_DENIED"), "forbidden"),
        (True, SuiError("NETWORK_TIMEOUT"), "unavailable"),
    ],
)
async def test_do_not_conflate_inaccessible_tracks_and_absent_subtitles(
    authenticated, player, status
):
    api = Fake()
    api.authenticated, api.player = authenticated, player
    data = await extract(api, URL)
    assert data["subtitle_status"] == status
    assert data["source"] is data["language"] is data["next_cursor"] is None
    assert data["items"] == []
    assert not any(k == "subtitle" for k, _ in api.calls)


@pytest.mark.parametrize(
    "document,status",
    [
        ({}, "unavailable"),
        ({"body": []}, "unavailable"),
        ({"body": [{"from": 2, "to": 1, "content": "wrong"}]}, "unavailable"),
        ({"body": [{"from": float("nan"), "to": 1, "content": "wrong"}]}, "unavailable"),
        (SuiError("ACCESS_DENIED"), "forbidden"),
        (SuiError("LOGIN_REQUIRED"), "login_required"),
        (SuiError("RATE_LIMITED"), "rate_limited"),
    ],
)
async def test_failed_subtitle_fetch_preserves_chapters_without_lying_about_absence(
    document, status
):
    api = Fake()
    api.document = document
    data = await extract(api, URL)
    assert data["chapters"][0]["title"] == "序" and data["items"] == []
    assert data["subtitle_status"] == status


async def test_expired_session_is_not_silently_retried_anonymously():
    api = Fake()
    api.player = SuiError("SESSION_EXPIRED")
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await extract(api, URL)
    assert len(api.calls) == 2


@pytest.mark.parametrize("value", [False, 0.0, 1, -101])
async def test_nested_summary_error_never_returns_misleading_text(value):
    api = Fake()
    api.summary["code"] = value
    data = await extract(api, URL)
    assert data["summary"] is None and data["subtitle_status"] == "available"


async def test_second_part_of_same_video_uses_its_own_cid_for_all_calls():
    api = Fake()
    await extract(api, URL)
    api.metadata = {**DETAIL, "cid": 555, "page": 5}
    await extract(api, "BV1234567890?p=5")
    for call in ("player", "summary"):
        assert [params["cid"] for action, params in api.calls if action == call] == [444, 555]


async def test_explicit_language_not_replaced_by_unrelated_track():
    api = Fake()
    out = await extract(api, URL, lang="ja")
    assert out["subtitle_status"] == "unavailable" and out["items"] == []
    assert "subtitle" not in [action for action, _ in api.calls]
    assert (await extract(api, URL, lang="zh"))["source"] == "manual"


async def test_optional_sections_tolerate_malformed_entries():
    api = Fake()
    api.document = {"body": [CUES[1], None, CUES[0], {"from": 0, "to": 1.2, "content": " "}]}
    api.summary["model_result"]["outline"] = [None, {"timestamp": True, "title": "bad"}]
    result = await extract(api, URL)
    assert [c["text"] for c in result["items"]] == ["FFT #0", "DSP #1"]
    assert result["summary"]["text"] == "摘要" and result["summary"]["outline"] == []


@pytest.mark.parametrize("mode", ["page", "overview"])
@pytest.mark.parametrize(
    "flags,expected",
    [
        ({"login_mid": 0}, "login_required"),
        ({"login_mid": "0"}, "login_required"),
        ({"isLogin": False}, "login_required"),
        ({"login_mid": 19, "is_login": False}, "login_required"),
        ({"login_mid": True}, "unavailable"),
        ({"login_mid": "19"}, "none"),
    ],
)
async def test_empty_tracks_use_player_auth_evidence_not_cookie_presence(mode, flags, expected):
    api = Fake()
    api.player = {**flags, "subtitle": {"subtitles": []}}
    result = await extract(api, URL, mode=mode)
    assert result["subtitle_status"] == expected
    assert ("profile", {}) not in api.calls


@pytest.mark.parametrize("mode", ["page", "overview"])
@pytest.mark.parametrize(
    "profile,expected",
    [
        ({"isLogin": True}, "none"),
        ({"isLogin": False}, "login_required"),
        ({"isLogin": 1}, "unavailable"),
        ({}, "unavailable"),
        (SuiError("NETWORK_TIMEOUT"), "unavailable"),
    ],
)
async def test_empty_tracks_missing_player_login_flag_checks_profile(mode, profile, expected):
    api = Fake()
    api.player = {"subtitle": {"subtitles": []}}
    api.profile = profile
    result = await extract(api, URL, mode=mode)
    assert ("profile", {}) in api.calls
    assert result["subtitle_status"] == expected


@pytest.mark.parametrize("failure", [SuiError("SESSION_EXPIRED"), {"code": -101}])
async def test_summary_login_error_downgrades_absence_but_not_available_captions(failure):
    api = Fake()
    api.summary = failure
    assert (await extract(api, URL))["subtitle_status"] == "available"
    api.player = {"login_mid": 91, "subtitle": {"subtitles": []}}
    assert (await extract(api, URL))["subtitle_status"] == "login_required"


@pytest.mark.parametrize("mismatch", [{"cid": 555}, {"aid": "990"}, {"bvid": "BV1234567891"}])
async def test_player_identity_mismatch_discards_sections_and_stops_fetching(mismatch):
    api = Fake()
    api.player.update(mismatch)
    data = await extract(api, URL)
    assert data["subtitle_status"] == "unavailable" and data["subtitle_error"] == "BAD_RESPONSE"
    assert not data["chapters"] and not data["items"]
    assert [call for call, _ in api.calls] == ["detail", "player"]


async def test_matching_echo_accepts_decimal_strings():
    api = Fake()
    api.player.update({"cid": "444", "aid": "100", "bvid": DETAIL["bvid"]})
    assert (await extract(api, URL))["subtitle_status"] == "available"
    assert ("profile", {}) not in api.calls
