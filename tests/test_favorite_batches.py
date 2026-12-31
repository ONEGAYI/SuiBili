"""Offline HTTP-level batch contract. Run the timed case with pytest -s -k twenty_moves."""

import asyncio
import sys
from contextlib import contextmanager
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from suibili import app, diagnostics, favorites
from suibili.auth.storage import Store
from suibili.contracts import SuiError
from suibili.favorites import Change, Inbox
from suibili.network import Network
from suibili.network.api import _data
from suibili.network.favorites import write

SPACE = "account-" + "b" * 32
COVER = "a" * 32 + ".jpg"


class Library:
    def __init__(self):
        self.folders = {11: list(range(100, 115)), 12: list(range(115, 120)), 22: [130]}
        self.calls = []
        self.posts = []
        self.delay = 0
        self.peak = self.active = 0
        self.drop = self.timeout = self.incomplete = False
        self.keep_source = set()
        self.reply = {"code": 0, "message": "0", "ttl": 1, "data": 0}
        self.lost_reply = None
        self.renamed = False
        self.invalid = set()

    @staticmethod
    def video(aid):
        return dict(type=2, id=aid, bvid=f"BV{aid:010d}")

    def row(self, aid):
        return dict(
            self.video(aid),
            title="已失效视频" if aid in self.invalid else f"Video {aid}",
            attr=9 if aid in self.invalid else 0,
            upper={"name": "Author"},
            duration=125,
            cover="https://i1.hdslb.com/bfs/archive/" + COVER,
        )

    async def respond(self, req):
        assert req.url.host == "api.bilibili.com"
        op = req.url.path.rsplit("/", 1)[1]
        self.calls.append(op)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        p = req.url.params
        if req.method == "POST":
            assert req.headers["cookie"] == "SESSDATA=fake; bili_jct=mock"
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            assert form.pop("csrf") == "mock"
            self.posts.append((op, form))
            if self.timeout:
                raise httpx.ReadTimeout("simulated")
            if op == "deal":
                dest = form.get("add_media_ids")
                folder = self.folders[int(dest or form["del_media_ids"])]
                (folder.append if dest else folder.remove)(int(form["rid"]))
            else:
                assert form["platform"] == "web"
                ids = [int(pair.split(":")[0]) for pair in form["resources"].split(",")]
                assert all(pair.endswith(":2") for pair in form["resources"].split(","))
                if op in {"copy", "move"}:
                    assert form["mid"] == "20" and set(ids) <= set(
                        self.folders[int(form["src_media_id"])]
                    )
                    self.folders[int(form["tar_media_id"])].extend(ids[:-1] if self.drop else ids)
                    if op == "move" and not self.drop:
                        for aid in ids:
                            if aid not in self.keep_source:
                                self.folders[int(form["src_media_id"])].remove(aid)
                else:
                    assert op == "batch-del"
                    for aid in ids:
                        self.folders[int(form["media_id"])].remove(aid)
            if self.lost_reply == "timeout":
                raise httpx.ReadTimeout("after commit")
            if self.lost_reply == "malformed":
                return httpx.Response(200, content=b"not json")
            return httpx.Response(200, json=self.reply)
        elif op == "nav":
            data = dict(isLogin=True, mid=20)
        elif op == "info":
            fid = int(p["media_id"])
            data = dict(id=fid, mid=20, title=str(fid), attr=1, media_count=len(self.folders[fid]))
        elif op == "view":
            aid = int(p["bvid"][2:])
            row = self.row(aid)
            data = dict(
                row,
                aid=aid,
                owner=row["upper"],
                pic=row["cover"],
                pages=[dict(cid=1, part="P1", duration=125)],
            )
        elif op == "list-all":
            data = {
                "list": [
                    dict(
                        id=fid,
                        mid=20,
                        title="New" if self.renamed else str(fid),
                        attr=1,
                        media_count=len(ids),
                        fav_state=int(int(p.get("rid", 0)) in ids),
                    )
                    for fid, ids in self.folders.items()
                ]
            }
        else:
            ids = self.folders[int(p["media_id"])]
            if op == "ids":
                data = [self.video(aid) for aid in (ids[:-1] if self.incomplete else ids)]
            else:
                assert op == "list" and p["ps"] == "20"
                start = 20 * (int(p["pn"]) - 1)
                data = dict(
                    medias=[self.row(aid) for aid in ids[start : start + 20]],
                    has_more=len(ids) > start + 20,
                )
        return httpx.Response(200, json={"code": 0, "data": data})

    async def cookies(self, refresh=False):
        return {"SESSDATA": "fake"}

    def expire_if_current(self, ticket):
        pytest.fail("unexpected expiry")

    async def note_space(self, **kw):
        return SPACE

    @contextmanager
    def favorite_lease(self, space, *, session_id=None):
        assert space == SPACE
        assert session_id == "original-session"
        yield {"SESSDATA": "fake", "bili_jct": "mock"}

    async def reviewer(self, count=20, action="move"):
        changes = [
            Change(
                bvid=self.video(aid)["bvid"],
                source=None if action == "add" else (11 if aid < 115 else 12),
                target=None if action in ("cleanup", "remove") else 22,
                action=action,
                reason="分类",
            )
            for aid in range(100, 100 + count)
        ]
        Inbox(app.home(), SPACE).submit(changes)
        return await favorites.local_reviewer(True, lambda items: True)


@pytest.fixture
def library(tmp_path, monkeypatch):
    if sys.platform != "win32":
        monkeypatch.setattr(Store, "_seal", staticmethod(lambda path, raw: path.write_bytes(raw)))
        monkeypatch.setattr(Store, "_unseal", staticmethod(lambda path: path.read_bytes()))
    lib = Library()
    monkeypatch.setattr(
        Store,
        "load",
        lambda _: SimpleNamespace(
            ticket="fake", note_space=SPACE, expired=False, session_id="original-session"
        ),
    )
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(app, "session", lambda: lib)
    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(lib.respond))
    )
    return lib


@pytest.mark.parametrize(
    "http,code", [(429, None), (412, None), (200, -352), (200, -412), (200, -509)]
)
async def test_review_rate_trace_keeps_failing_parallel_endpoint(library, http, code):
    respond = library.respond

    async def limited(req):
        if req.url.path.endswith("/ids") and req.url.params["media_id"] == "11":
            return httpx.Response(
                http, json={"code": code, "message": "PRIVATE"}, headers={"retry-after": "90"}
            )
        if req.url.path.endswith("/list-all"):
            await asyncio.sleep(0.01)  # A later successful sibling must not steal attribution.
        return await respond(req)

    library.respond = limited
    view = await library.reviewer(14)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await view.open()
    plan = view.inbox.pending()["id"]
    rows = diagnostics.recent(app.home(), level="error")
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "desktop" and row["plan"] == plan[:8].upper()
    assert row["operation"] == "review_open" and row["code"] == "RATE_LIMITED"
    assert row["stage"] == "favorite_ids" and row["endpoint"] == "/x/v3/fav/resource/ids"
    assert row["method"] == "GET" and row["writes_started"] == 0
    assert row["requests"] == {"profile": 1, "folders": 1, "favorite_ids": 2}
    assert (row["http_status"], row["api_code"]) == (http, code)
    assert row["retry_after_sec"] == 90
    assert len(diagnostics.recent(app.home(), plan=plan[:8])) == 2
    for token in ("PRIVATE", plan, "BV000", "SESSDATA", "media_id=", "Video 100"):
        assert token not in str(rows)


@pytest.mark.parametrize("phase", ["write", "readback"])
async def test_review_receipt_logs_write_and_readback_separately(library, phase):
    respond = library.respond

    async def limited(req):
        if phase == "write" and req.method == "POST":
            return httpx.Response(200, json={"code": -352})
        if phase == "readback" and library.posts and req.url.path.endswith("/ids"):
            return httpx.Response(429)
        return await respond(req)

    library.respond = limited
    view = await library.reviewer(14)
    await view.open()
    result = await view.execute(list(range(14)))
    assert result["status"] == "uncertain"
    row = diagnostics.recent(app.home())[-1]
    assert row["operation"] == "review_execute" and row["phase"] == phase
    assert row["writes_started"] == 1 and row["code"] == "RATE_LIMITED"
    assert row["outcome"] == "uncertain" and row["level"] == "error"
    assert row["stage"] == ("favorite_move" if phase == "write" else "favorite_ids")
    assert row["method"] == ("POST" if phase == "write" else "GET")


async def test_trace_of_14_moves_four_folders_with_limited_page(library):
    library.folders[23] = []
    library.folders[12].extend(range(201, 216))  # Third source spans two pages.
    library.folders[12].extend([120, 121, 122])
    changes = [
        Change(bvid=library.video(a)["bvid"], source=s, target=t, action="move", reason="测试")
        for ids, s, t in [(range(100, 106), 11, 22), ([130], 22, 23), (range(115, 122), 12, 23)]
        for a in ids
    ]
    Inbox(app.home(), SPACE).submit(changes)
    respond = library.respond

    async def limited(req):
        if req.url.path.endswith("/resource/list") and req.url.params["media_id"] == "11":
            return httpx.Response(412)
        return await respond(req)

    library.respond = limited
    view = await favorites.local_reviewer(False, None)
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await view.open()
    trace = diagnostics.recent(app.home(), level="error")[-1]
    assert trace["endpoint"] == "/x/v3/fav/resource/list"
    assert trace["http_status"] == 412 and trace["api_code"] is None
    # Only one wave starts: the fourth page must not launch after the 412.
    assert trace["requests"] == {"profile": 1, "folders": 1, "favorite_ids": 4, "favorites": 3}
    assert not library.posts and not trace["writes_started"]
    assert view.inbox.pending()["results"] == ["not_sent"] * 14


def moves(aids, source=11, target=22):
    return [
        dict(
            action="move",
            source=source,
            target=target,
            bvid=Library.video(a)["bvid"],
            reason="整理教程",
        )
        for a in aids
    ]


@pytest.fixture
def service(library, monkeypatch):
    from suibili import desktop, mcp_access, server

    monkeypatch.setattr(
        app, "Network", lambda: Network(transport=httpx.MockTransport(library.respond))
    )
    opened = []
    monkeypatch.setattr(
        desktop, "request_review", lambda key, home: opened.append(key) or "requested"
    )
    with mcp_access.override(frozenset({"favorites", "favorites_private", "favorite_proposals"})):
        mcp = server.make_server()

        async def call(tool, **args):
            _, data = await mcp.call_tool(tool, args)
            return data

        yield call, opened


async def test_one_large_approval_reuses_list_and_sends_one_native_move(service, library):
    call, opened = service
    library.folders[11] = list(range(200, 260))
    cursor = None
    for _ in range(3):
        page = await call("bili_list", source="favorites", target=11, limit=20, cursor=cursor)
        cursor = page["next_cursor"]
    # The first read also verifies ownership and visibility of the requested folder.
    assert library.calls.count("list") == 3 and set(library.calls) <= {"nav", "list-all", "list"}
    plan = await call("bili_fav_propose", changes=moves(range(200, 260)))
    assert "error" not in plan and opened == [plan["id"]]
    assert "Video 200" not in str(plan)
    confirmations = []
    view = await favorites.local_reviewer(
        False, lambda items: confirmations.append(len(items)) or True, request_id=plan["id"]
    )
    display = await view.open()
    assert len(display["rows"]) == 60 and display["rows"][-1]["title"] == "Video 259"
    assert view.checked[0].cover_key and view.checked[-1].duration == 125
    assert library.calls.count("list") == 3  # Preview reuses the MCP pages.
    receipt = await view.execute(list(range(60)))
    assert confirmations == [60] and receipt["results"] == ["applied"] * 60
    assert library.calls.count("list") == 6 and "view" not in library.calls
    assert not library.folders[11] and library.folders[22] == [130, *range(200, 260)]
    assert [op for op, _ in library.posts] == ["move"]
    assert b"Video 200" not in Store._unseal(view.inbox.path)


async def test_warm_14_in_four_folders_no_repeat_page_and_fresh_preflight(service, library):
    call, _ = service
    library.folders[23] = []
    library.folders[12].extend(range(201, 216))
    library.folders[12].extend([120, 121])
    for fid in (11, 12, 22):
        cursor = None
        while True:
            page = await call("bili_list", source="favorites", target=fid, limit=20, cursor=cursor)
            cursor = page["next_cursor"]
            if not cursor:
                break
    assert library.calls.count("list") == 4
    library.calls.clear()
    submitted = await call(
        "bili_fav_propose",
        changes=moves(range(100, 106)) + moves([130], 22, 23) + moves(range(115, 122), 12, 23),
    )
    library.calls.clear()  # Measure only the subsequent review.
    view = await favorites.local_reviewer(True, lambda _: True)
    state = await view.open()
    assert state["id"] == submitted["id"]
    assert sorted(library.calls) == sorted(["nav", "list-all", *["ids"] * 4])
    library.folders[11].remove(100)
    result = await view.execute(list(range(14)))
    assert result["status"] == "partial" and result["results"] == ["stale"] + ["applied"] * 13
    assert 100 not in library.folders[22] and len(library.posts) == 3
    # The three source folders occupy four pages. Refresh those once at confirmation.
    assert library.calls.count("list") == 4 and "view" not in library.calls


async def test_warm_metadata_is_not_authority_for_cleanup_or_membership(service, library):
    call, _ = service
    library.invalid.update(range(100, 106))
    assert "items" in await call("bili_list", source="favorites", target=11, limit=20)
    changes = [
        dict(action="cleanup", source=11, bvid=Library.video(a)["bvid"], reason="失效")
        for a in sorted(library.invalid)
    ]
    await call("bili_fav_propose", changes=changes)
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    assert library.calls.count("list") == 1
    library.invalid.remove(101)
    result = await view.execute(list(range(6)))
    assert result["results"] == ["applied", "stale"] + ["applied"] * 4
    assert library.calls.count("list") == 2 and len(library.posts) == 1
    assert 101 in library.folders[11]


async def test_same_membership_but_new_invalid_flag_excludes_only_that_move(library):
    view = await library.reviewer(3)
    await view.open()
    assert library.calls.count("list") == 1
    library.invalid.add(101)
    result = await view.execute([0, 1, 2])
    assert result["results"] == ["applied", "stale", "applied"]
    assert library.calls.count("list") == 2  # One shared page per phase.
    assert 101 in library.folders[11] and 101 not in library.folders[22]


@pytest.mark.parametrize("warm", [True, False])
async def test_already_done_missing_source_and_recovered_rows_are_disabled(service, library, warm):
    call, _ = service
    if warm:
        await call("bili_list", source="favorites", target=11, limit=20)
    library.folders[22].append(100)
    library.folders[11].remove(102)
    changes = [
        *moves([100, 101, 102]),
        dict(action="cleanup", source=11, bvid=library.video(103)["bvid"], reason="已恢复"),
        *moves([104]),
    ]
    plan = await call("bili_fav_propose", changes=changes)
    approvals = []
    view = await favorites.local_reviewer(
        False, lambda rows: approvals.append([r.aid for r in rows]) or True, request_id=plan["id"]
    )
    state = await view.open()
    assert [bool(r.get("stale")) for r in state["rows"]] == [True, False, True, True, False]
    assert "目标" in state["rows"][0]["stale"] and "失效" in state["rows"][3]["stale"]
    with pytest.raises(SuiError):
        view.save_selection([0])
    with pytest.raises(SuiError):
        await view.execute([0, 1])
    assert not approvals and not library.posts
    view.save_selection([4, 1])
    assert (await view.open())["selected"] == [1, 4]
    receipt = await view.execute([4, 1])
    assert approvals == [[101, 104]]
    assert receipt["results"] == ["stale", "applied", "stale", "stale", "applied"]
    assert len(library.posts) == 1 and library.posts[0][1]["resources"] == "101:2,104:2"
    assert receipt == await call("bili_fav_status", plan_id=plan["id"])


@pytest.mark.parametrize(
    "code,expected",
    [
        (-404, None),
        (-403, "ACCESS_DENIED"),
        (403, "ACCESS_DENIED"),
        (-101, "SESSION_EXPIRED"),
        (-412, "RATE_LIMITED"),
    ],
)
async def test_per_video_unavailability_never_masks_sibling_global_failure(library, code, expected):
    respond = library.respond
    expired = []
    library.expire_if_current = expired.append

    async def fail(req):
        if req.url.path.endswith("/view"):
            bv = req.url.params["bvid"]
            if bv.endswith("100") or (expected and bv.endswith("101")):
                return httpx.Response(200, json={"code": -404 if bv.endswith("100") else code})
        return await respond(req)

    library.respond = fail
    # Adds have no source page and must still request video details.
    view = await library.reviewer(2, "add")
    if expected:
        with pytest.raises(SuiError, match=expected):
            await view.open()
        assert not view.checked
    else:
        state = await view.open()
        assert state["rows"][0]["stale"] and not state["rows"][1].get("stale")
    assert expired == (["fake"] if code == -101 else [])
    assert not library.posts


async def test_missing_cleanup_candidate_does_not_block_another_in_same_scan(library):
    library.invalid.add(100)
    library.folders[11].remove(101)
    view = await library.reviewer(2, "cleanup")
    result = await view.open()
    assert result["rows"][1]["stale"] and library.calls.count("list") == 1
    assert (await view.execute([0]))["results"] == ["applied", "stale"]
    assert len(library.posts) == 1


async def test_one_plan_combines_operations_and_reports_in_input_order(service, library):
    call, opened = service
    library.invalid.add(116)
    changes = [
        {"action": "cleanup", "source": 12, "bvid": library.video(116)["bvid"], "reason": "失效"},
        *moves([100, 101, 102]),
        {"action": "remove", "source": 12, "bvid": library.video(115)["bvid"], "reason": "重复"},
    ]
    plan = await call("bili_fav_propose", changes=changes)
    assert opened == [plan["id"]] and not library.posts
    assert set(library.calls) <= {"nav", "list-all"}
    confirmations = []
    view = await favorites.local_reviewer(
        False, lambda items: confirmations.append(len(items)) or True, request_id=plan["id"]
    )
    state = await view.open()
    assert [r["action"] for r in state["rows"]] == [r["action"] for r in changes]
    result = await view.execute([1, 0, 2, 4])
    assert result["results"] == ["applied", "applied", "applied", "skipped", "applied"]
    assert confirmations == [4]
    assert (await call("bili_fav_status", plan_id=plan["id"])) == result
    assert len(library.posts) == 2 and 102 in library.folders[11]


async def test_different_folders_same_invalid_bv_can_be_cleaned_together(library):
    library.folders[12].append(100)
    library.invalid.add(100)
    items = [
        Change(action="cleanup", source=fid, bvid=library.video(100)["bvid"], reason="失效")
        for fid in (11, 12)
    ]
    Inbox(app.home(), SPACE).submit(items)
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    assert (await view.execute([0, 1]))["results"] == ["applied"] * 2
    assert not any(100 in v for v in library.folders.values())


async def test_plan_can_reopen_after_preflight_throttle_without_replaying(service, library):
    call, _ = service
    plan = await call("bili_fav_propose", changes=moves([100, 101]))
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    respond = library.respond

    async def throttle(req):
        return httpx.Response(412)

    library.respond = throttle
    result = await view.execute([0, 1])
    assert result["status"] == "pending" and result["error"] == "RATE_LIMITED"
    assert not library.posts and not view.checked
    library.respond = respond
    library.folders[22].append(101)
    again = await view.open()
    assert again["id"] == plan["id"] and "error" not in again
    assert again["selected"] == [0] and again["rows"][1]["stale"]
    assert (await view.execute([0]))["status"] == "applied" and len(library.posts) == 1


async def test_mcp_snapshot_misses_after_account_change_or_staleness(service, library, monkeypatch):
    from suibili import favorite_hints

    call, _ = service
    baseline = favorites.time()
    monkeypatch.setattr(favorite_hints, "time", lambda: baseline)
    await call("bili_list", source="favorites", target=11, limit=20)
    monkeypatch.setattr(favorite_hints, "time", lambda: baseline + favorite_hints.FRESH_SECONDS)
    await call("bili_fav_propose", changes=moves(range(100, 108)))
    box = Inbox(app.home(), SPACE)
    assert "hints" not in box.pending()
    box.advance(box.pending(), "pending", "rejected")
    await call("bili_list", source="favorites", target=11, limit=20)
    space = "account-" + "e" * 32

    async def switched(**kwargs):
        return space

    monkeypatch.setattr(library, "note_space", switched)
    await call("bili_fav_propose", changes=moves(range(100, 108)))
    assert "hints" not in Inbox(app.home(), space).pending()


async def test_one_deep_cleanup_reuses_position_for_current_flag_check(service, library):
    call, _ = service
    library.invalid.add(100)
    library.folders[11][:0] = range(1000, 1060)
    cursor = None
    for _ in range(4):
        response = await call("bili_list", source="favorites", target=11, limit=20, cursor=cursor)
        cursor = response["next_cursor"]
    library.calls.clear()
    await call(
        "bili_fav_propose",
        changes=[dict(action="cleanup", source=11, bvid=library.video(100)["bvid"], reason="失效")],
    )
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    assert "list" not in library.calls
    assert (await view.execute([0]))["status"] == "applied"
    assert library.calls.count("list") == 1


async def test_large_cleanup_checks_current_flags_once_per_page_and_per_source(service, library):
    call, _ = service
    library.invalid = set(range(201, 310))
    library.folders = {11: list(range(201, 261)), 12: list(range(261, 310)) + [201]}
    changes = []
    for fid, ids in library.folders.items():
        changes.extend(
            dict(action="cleanup", source=fid, bvid=library.video(x)["bvid"], reason="清理失效")
            for x in ids
        )
        cursor = None
        while True:
            result = await call(
                "bili_list", source="favorites", target=fid, limit=20, cursor=cursor
            )
            cursor = result["next_cursor"]
            if not cursor:
                break
    library.calls.clear()
    await call("bili_fav_propose", changes=changes)
    view = await favorites.local_reviewer(True, lambda _: True)
    assert len((await view.open())["rows"]) == 110 and "list" not in library.calls
    assert (await view.execute(list(range(110))))["status"] == "applied"
    assert library.calls.count("list") == 6 and len(library.posts) == 2
    assert library.folders == {11: [], 12: []}


async def test_twenty_moves(library):
    library.delay = 0.025
    view = await library.reviewer()
    start = perf_counter()
    state = await view.open()
    opened = perf_counter()
    reads = len(library.calls)
    result = await view.execute(list(range(20)))
    end = perf_counter()
    execution = len(library.calls) - reads
    print(
        f"20 moves, 15+5, mock delay 25ms: open={opened - start:.3f}s ({reads} requests), "
        f"execute={end - opened:.3f}s ({execution} requests), POST={len(library.posts)}, "
        f"total={end - start:.3f}s, peak={library.peak}, status={result['status']}"
    )
    assert result["results"] == ["applied"] * 20
    assert library.folders == {11: [], 12: [], 22: [130, *range(100, 120)]}
    assert [row["title"] for row in state["rows"]] == [f"Video {i}" for i in range(100, 120)]
    assert reads <= 8 and execution <= 15 and 1 < library.peak <= 6
    assert [op for op, _ in library.posts] == ["move", "move"]
    assert view.checked[0].cover_key == "i1/" + COVER and view.checked[0].duration == 125
    assert "hdslb" not in str(state)


async def test_short_routes_only_query_directly_for_an_isolated_single_write(library):
    changes = [*moves([100, 101]), *moves([115], 12)]
    Inbox(app.home(), SPACE).submit([Change(**c) for c in changes])
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    receipt = await view.execute([0, 1, 2])
    assert receipt["results"] == ["applied"] * 3
    assert [op for op, _ in library.posts] == ["move", "move"]
    reads = [row["requests"] for row in diagnostics.recent(app.home()) if row["event"] == "finish"]
    assert len(reads) == 2
    # The second move contains only one item. One direct read checks both
    # memberships plus ownership/title/visibility instead of three requests.
    assert [r.get("favorite_membership", 0) for r in reads] == [0, 1]
    assert [r["favorite_ids"] for r in reads] == [3, 5]  # preview, then preflight + 2 fresh
    assert [r["folders"] for r in reads] == [1, 2]
    assert library.calls.count("list") == 4 and "view" not in library.calls


async def test_same_video_multiple_targets_shares_detail_and_fallback_within_phase(library):
    changes = [
        Change(action="add", target=fid, bvid=library.video(100)["bvid"], reason="也加入")
        for fid in (12, 22)
    ]
    library.incomplete = True  # Each target lacks a complete compact index.
    Inbox(app.home(), SPACE).submit(changes)
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    receipt = await view.execute([0, 1])
    assert receipt["results"] == ["applied", "applied"] and len(library.posts) == 2
    traces = [r for r in diagnostics.recent(app.home()) if r["event"] == "finish"]
    assert [r["requests"]["video_view"] for r in traces] == [1, 1]
    # One direct fallback per snapshot covers both targets, then a new
    # read after *each* independent write (never reuse across POSTs).
    assert [r["requests"]["favorite_membership"] for r in traces] == [1, 3]
    for trace, phase in zip(traces, ("review", "recheck"), strict=True):
        assert trace["reconciliation"][phase]["exact_fallback"] == 1


async def test_ids_without_bvid_use_one_folder_page_instead_of_many_detail_queries(library):
    original = library.respond

    async def numeric(req):
        response = await original(req)
        if req.url.path.endswith("/ids"):
            data = response.json()
            for entry in data["data"]:
                entry.pop("bvid")
            return httpx.Response(200, json=data)
        return response

    library.respond = numeric
    view = await library.reviewer(14)
    state = await view.open()
    assert [row["title"] for row in state["rows"]] == [f"Video {i}" for i in range(100, 114)]
    library.folders[11].remove(103)
    receipt = await view.execute(list(range(14)))
    assert receipt["results"] == ["applied"] * 3 + ["stale"] + ["applied"] * 10
    assert library.calls.count("view") == 0
    assert library.calls.count("list") == 2  # A single page per phase.


async def test_directory_lags_multiple_moves_but_live_ids_match_all_members(library):
    # Keep unrelated IDs: an optimistic count or a successful POST isn't membership proof.
    library.folders[11].append(410)
    library.folders[12].append(420)
    counts = {fid: len(ids) for fid, ids in library.folders.items()}
    respond = library.respond

    async def lag(req):
        response = await respond(req)
        if library.posts and req.url.path.endswith("/list-all") and "rid" not in req.url.params:
            data = response.json()
            for row in data["data"]["list"]:
                row["media_count"] = counts[row["id"]]
            return httpx.Response(200, json=data)
        return response

    library.respond = lag
    view = await library.reviewer()
    await view.open()
    receipt = await view.execute(list(range(20)))
    assert receipt["results"] == ["applied"] * 20
    assert [op for op, _ in library.posts] == ["move", "move"]
    assert library.folders == {11: [410], 12: [420], 22: [130, *range(100, 120)]}
    reads = diagnostics.recent(app.home())[-1]["requests"]
    assert reads.get("favorite_membership", 0) == 0
    assert reads["favorite_ids"] == 7


async def test_verified_single_then_batch_out_of_same_folder_with_persistent_count_lag(library):
    original = library.respond

    async def lag(req):
        response = await original(req)
        if library.posts and req.url.path.endswith("/list-all") and "rid" not in req.url.params:
            data = response.json()
            data["data"]["list"][0]["media_count"] = 15
            return httpx.Response(200, json=data)
        return response

    library.respond = lag
    changes = [*moves([100], target=12), *moves(range(101, 113))]
    Inbox(app.home(), SPACE).submit([Change(**c) for c in changes])
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    receipt = await view.execute(list(range(13)))
    assert receipt["results"] == ["applied"] * 13 and len(library.posts) == 2
    assert library.folders[11] == [113, 114]
    assert diagnostics.recent(app.home())[-1]["requests"]["favorite_membership"] == 1


async def test_late_empty_count_confirms_explicit_null_with_one_directory_refresh(library):
    original = library.respond
    reads = []

    async def delayed(req):
        response = await original(req)
        if not library.posts:
            return response
        if req.url.path.endswith("/ids") and req.url.params["media_id"] == "11":
            reads.append("ids")
            assert not library.folders[11]
            return httpx.Response(200, json={"code": 0, "data": None})
        if req.url.path.endswith("/list-all") and "rid" not in req.url.params:
            reads.append("folders")
            if reads.count("folders") == 1:
                data = response.json()
                data["data"]["list"][0]["media_count"] = 15
                return httpx.Response(200, json=data)
        return response

    library.respond = delayed
    view = await library.reviewer(15)
    await view.open()
    receipt = await view.execute(list(range(15)))
    assert receipt["results"] == ["applied"] * 15 and len(library.posts) == 1
    assert reads == ["folders", "ids", "folders"]
    requests = diagnostics.recent(app.home())[-1]["requests"]
    assert not requests.get("favorite_membership") and requests["favorites"] == 1  # preflight


async def test_unexpected_empty_index_of_large_destination_refreshes_in_bulk(library):
    library.folders[22].extend(range(1000, 1300))
    original = library.respond
    reads = []

    async def lag(req):
        response = await original(req)
        if library.posts and req.url.path.endswith("/ids") and req.url.params["media_id"] == "22":
            reads.append(22)
            if len(reads) == 1:
                return httpx.Response(200, json={"code": 0, "data": None})
        return response

    library.respond = lag
    view = await library.reviewer(12)
    await view.open()
    receipt = await view.execute(list(range(12)))
    assert receipt["results"] == ["applied"] * 12 and len(library.posts) == 1
    assert reads == [22, 22]
    assert not diagnostics.recent(app.home())[-1]["requests"].get("favorite_membership")


@pytest.mark.parametrize("phase", ["review", "recheck"])
async def test_stale_directory_before_writing_does_not_trigger_per_video_reads(library, phase):
    original = library.respond
    phases = []

    async def delayed(req):
        response = await original(req)
        if req.url.path.endswith("/list-all") and "rid" not in req.url.params and not library.posts:
            phases.append(stage)
            if stage == phase and phases.count(stage) == 1:
                data = response.json()
                data["data"]["list"][0]["media_count"] = 17
                return httpx.Response(200, json=data)
        return response

    library.respond = delayed
    stage = "review"
    view = await library.reviewer(12)
    await view.open()
    stage = "recheck"
    receipt = await view.execute(list(range(12)))
    assert receipt["results"] == ["applied"] * 12
    assert phases.count(phase) == 2
    for trace in diagnostics.recent(app.home()):
        assert not trace.get("requests", {}).get("favorite_membership")


@pytest.mark.parametrize("phase", ["review", "recheck", "readback"])
async def test_one_lagging_index_refreshes_only_that_folder_once(library, phase):
    original = library.respond
    reads = []
    running = "review"

    async def lag(req):
        response = await original(req)
        if req.url.path.endswith("/ids"):
            key = ("readback" if library.posts else running, int(req.url.params["media_id"]))
            reads.append(key)
            if key == (phase, 11) and reads.count(key) == 1:
                if phase == "readback":
                    # Stale source even though the count matches; replacing membership
                    # with the requested IDs cannot certify any of those moves.
                    rows = [library.video(aid) for aid in range(100, 107)]
                else:
                    rows = response.json()["data"][:-1]
                return httpx.Response(200, json={"code": 0, "data": rows})
        return response

    library.respond = lag
    view = await library.reviewer(8)
    await view.open()
    running = "recheck"
    receipt = await view.execute(list(range(8)))
    assert receipt["results"] == ["applied"] * 8 and len(library.posts) == 1
    assert reads.count((phase, 11)) == 2 and reads.count((phase, 22)) == 1
    traces = [r for r in diagnostics.recent(app.home()) if r["event"] == "finish"]
    assert all(not t["requests"].get("favorite_membership") for t in traces)
    trace = traces[0 if phase == "review" else 1]
    reason = "index_conflict" if phase == "readback" else "index_incomplete"
    assert trace["reconciliation"][phase] == {reason: 1, "index_refresh": 1}


async def test_repeatedly_truncated_ids_use_complete_pages_once_per_phase(library):
    library.incomplete = True
    view = await library.reviewer(12)
    await view.open()
    receipt = await view.execute(list(range(12)))
    assert receipt["results"] == ["applied"] * 12
    assert len(library.posts) == 1 and library.folders[11] == [112, 113, 114]
    assert library.calls.count("list") == 6  # two folders × three independent snapshots
    assert "view" not in library.calls
    for trace in diagnostics.recent(app.home()):
        assert not trace.get("requests", {}).get("favorite_membership")


async def test_many_persistent_copy_conflicts_need_one_page_not_individual_queries(library):
    library.keep_source.update(range(100, 111))
    view = await library.reviewer()
    await view.open()
    receipt = await view.execute(list(range(20)))
    assert receipt["results"] == ["copied"] * 11 + ["applied"] * 4 + ["not_sent"] * 5
    assert receipt["status"] == "partial" and len(library.posts) == 1
    trace = diagnostics.recent(app.home())[-1]
    assert trace["requests"].get("favorite_membership", 0) == 0
    assert trace["requests"]["favorites"] == 3  # Two preflight pages, one conflict page.


async def test_post_group_metadata_change_stops_without_individual_lookups(library):
    original = library.respond

    async def changed(req):
        if library.posts:
            library.renamed = True
        return await original(req)

    library.respond = changed
    view = await library.reviewer()
    await view.open()
    receipt = await view.execute(list(range(20)))
    assert receipt["results"] == ["uncertain"] * 15 + ["not_sent"] * 5
    assert len(library.posts) == 1
    trace = diagnostics.recent(app.home())[-1]
    assert not trace["requests"].get("favorite_membership")
    assert trace["reconciliation"]["readback"]["index_conflict"]


@pytest.mark.parametrize("first", [100, 111])
async def test_truncated_source_cannot_hide_a_copy_even_when_it_matches_projection(library, first):
    original = library.respond
    library.keep_source.add(114)

    async def omit_tail(req):
        response = await original(req)
        if library.posts and req.url.path.endswith("/ids") and req.url.params["media_id"] == "11":
            return httpx.Response(200, json={"code": 0, "data": response.json()["data"][:-1]})
        return response

    library.respond = omit_tail
    view = await library.reviewer()
    await view.open()
    receipt = await view.execute(list(range(first - 100, 20)))
    assert receipt["results"][14:] == ["copied"] + ["not_sent"] * 5
    assert receipt["status"] == "partial" and len(library.posts) == 1
    assert 114 in library.folders[11] and 114 in library.folders[22]


@pytest.mark.parametrize("hidden", [[], None])
@pytest.mark.parametrize("with_info", [True, False])
async def test_matching_truncated_index_and_hidden_page_do_not_prove_removal(
    library, hidden, with_info
):
    library.folders = {11: [100, 101, 102], 12: [115], 22: [130]}
    library.keep_source.add(102)
    original = library.respond

    async def hide_retained(req):
        response = await original(req)
        if not library.posts or req.url.params.get("media_id") != "11":
            return response
        if req.url.path.endswith("/ids"):
            return httpx.Response(200, json={"code": 0, "data": hidden})
        if req.url.path.endswith("/list"):
            data = {"medias": hidden, "has_more": False}
            if with_info:
                data["info"] = dict(id=11, mid=20, attr=1, title="11", media_count=1)
            return httpx.Response(200, json={"code": 0, "data": data})
        return response

    library.respond = hide_retained
    changes = [*moves([100, 101, 102]), *moves([115], 12)]
    Inbox(app.home(), SPACE).submit([Change(**c) for c in changes])
    view = await favorites.local_reviewer(True, lambda _: True)
    await view.open()
    receipt = await view.execute([0, 1, 2, 3])
    assert receipt["results"] == ["applied", "applied", "copied", "not_sent"]
    assert len(library.posts) == 1 and library.folders[11] == [102]
    assert library.calls.count("info") == (0 if with_info else 1)


@pytest.mark.parametrize("count", [1, 14])
async def test_native_move_one_request_per_route_even_for_one_selection(library, count):
    view = await library.reviewer(14)
    await view.open()
    result = await view.execute(list(range(count)))
    assert result["status"] == "applied"
    assert result["results"] == ["applied"] * count + ["skipped"] * (14 - count)
    assert library.posts == [
        (
            "move",
            dict(
                resources=",".join(f"{aid}:2" for aid in range(100, 100 + count)),
                src_media_id="11",
                tar_media_id="22",
                mid="20",
                platform="web",
            ),
        )
    ]
    assert library.folders[11] == list(range(100 + count, 115))
    assert library.folders[22] == [130, *range(100, 100 + count)]


@pytest.mark.parametrize("payload", [0, None, {}, [], [1, 2], "ok"])
async def test_batch_ack_payload_is_not_a_read_object(library, payload):
    library.reply["data"] = payload
    view = await library.reviewer(14, "remove")
    await view.open()
    receipt = await view.execute(list(range(14)))
    assert receipt["status"] == "applied" and "error" not in receipt
    assert receipt["results"] == ["applied"] * 14
    assert [op for op, _ in library.posts] == ["batch-del"]
    assert library.folders[11] == [114]


@pytest.mark.parametrize("lost", ["timeout", "malformed"])
async def test_lost_reply_reconciles_committed_group_without_replaying(library, lost):
    library.lost_reply = lost
    view = await library.reviewer(4)
    await view.open()
    receipt = await view.execute([0, 1, 2, 3])
    assert receipt["status"] == "applied" and receipt["results"] == ["applied"] * 4
    assert len(library.posts) == 1 and library.posts[0][0] == "move"
    assert view.inbox.status(receipt["id"]) == receipt


async def test_both_folders_is_copy_not_success_and_never_auto_delete(library):
    library.keep_source.add(102)
    view = await library.reviewer()
    await view.open()
    receipt = await view.execute([0, 1, 2, 3, 16])
    assert receipt["status"] == "partial"
    assert receipt["results"][:4] == ["applied", "applied", "copied", "applied"]
    assert receipt["results"][16] == "not_sent"
    assert library.folders[11][0] == 102 and 102 in library.folders[22]
    assert [op for op, _ in library.posts] == ["move"]


@pytest.mark.parametrize("index", ["stale", "malformed"])
async def test_only_readbacks_recover_from_invalid_or_lagging_folder_index(library, index):
    original = library.respond

    async def respond(req):
        if library.posts and req.url.path.endswith("/ids") and req.url.params["media_id"] == "22":
            # One stale entry with a coincidentally correct directory count.
            rows = [library.video(i) for i in (130, 100, 101, 102, 999)]
            return httpx.Response(200, json={"code": 0, "data": rows if index == "stale" else 0})
        return await original(req)

    library.respond = respond
    view = await library.reviewer(4)
    await view.open()
    receipt = await view.execute([0, 1, 2, 3])
    assert receipt["status"] == "applied" and receipt["results"] == ["applied"] * 4
    assert len(library.posts) == 1 and library.posts[0][0] == "move"


async def test_readback_error_does_not_discard_other_verified_results(library):
    original = library.respond

    async def respond(req):
        # Only this disagreement needs an exact lookup; all eleven siblings
        # can be verified from complete folder indexes.
        if library.posts and req.url.path.endswith("/ids") and req.url.params["media_id"] == "22":
            rows = [library.video(i) for i in (130, 100, 999, *range(102, 112))]
            return httpx.Response(200, json={"code": 0, "data": rows})
        if library.posts and req.url.params.get("rid") == "101":
            return httpx.Response(200, json={"code": 0, "data": 0})
        return await original(req)

    library.respond = respond
    view = await library.reviewer(12)
    await view.open()
    receipt = await view.execute(list(range(12)))
    assert receipt["status"] == "uncertain" and receipt["error"] == "BAD_RESPONSE"
    assert receipt["results"] == ["applied", "uncertain"] + ["applied"] * 10
    assert len(library.posts) == 1
    assert diagnostics.recent(app.home())[-1]["requests"]["favorite_membership"] == 1


async def test_cleanup_ten_from_two_folders_preserves_every_other_video(library):
    library.folders[12].append(120)
    library.invalid = {*range(100, 104), *range(115, 121)}
    changes = [
        Change(
            bvid=library.video(a)["bvid"],
            source=11 if a < 115 else 12,
            action="cleanup",
            reason="平台标记失效",
        )
        for a in sorted(library.invalid)
    ]
    Inbox(app.home(), SPACE).submit(changes)
    view = await favorites.local_reviewer(True, lambda items: True)
    await view.open()
    receipt = await view.execute(list(range(10)))
    assert receipt["status"] == "applied" and receipt["results"] == ["applied"] * 10
    assert library.folders == {11: list(range(104, 115)), 12: [], 22: [130]}
    assert [op for op, _ in library.posts] == ["batch-del", "batch-del"]


@pytest.mark.parametrize(
    ("code", "error"),
    [
        (-101, "SESSION_EXPIRED"),
        (-412, "RATE_LIMITED"),
        (-403, "ACCESS_DENIED"),
        (-400, "BAD_RESPONSE"),
        (False, "BAD_RESPONSE"),
        ("0", "BAD_RESPONSE"),
    ],
)
async def test_mutations_validate_envelope_and_readers_still_require_objects(code, error):
    calls = []

    def reply(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"code": code, "data": 0})

    net = Network(transport=httpx.MockTransport(reply))

    async def move():
        await write(
            net, {"SESSDATA": "fake", "bili_jct": "mock"}, 20, [100, 101], 11, 22, move=True
        )

    with diagnostics.mcp_call(), pytest.raises(SuiError, match="ACCESS_DENIED"):
        await move()
    assert not calls
    with pytest.raises(SuiError, match=error):
        await move()
    assert calls == ["/x/v3/fav/resource/move"]
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        _data(b'{"code":0,"data":0}')


@pytest.mark.parametrize("mode", ["drop", "timeout", "renamed", "incomplete"])
async def test_batch_stops_on_mismatch(library, mode):
    view = await library.reviewer()
    await view.open()
    setattr(library, mode, True)
    if mode == "incomplete":
        library.folders[22].append(102)  # omitted tail must not turn into "not a member"
    result = await view.execute([0, 2, 4, 16])
    if mode == "incomplete":
        assert result["results"][2] == "stale" and result["status"] == "partial"
        assert library.folders[11] == [i for i in range(100, 115) if i not in (100, 104)]
        assert len(library.posts) == 2 and library.folders[22].count(102) == 1
        return
    assert library.folders[11] == list(range(100, 115))
    if mode == "renamed":
        assert result["status"] == "stale" and not library.posts
    else:
        assert result["status"] == "uncertain"
        assert result["results"][4] == "uncertain" and result["results"][16] == "not_sent"
        assert result["results"][1] == "skipped"
        assert len(library.posts) == 1 and library.posts[0][1]["resources"] == "100:2,102:2,104:2"
        if mode == "drop":
            assert result["results"][0] == "copied"


async def test_cleanup_reads_each_page_once_and_only_removes_selected_videos(library):
    library.invalid.update(range(100, 110))
    view = await library.reviewer(10, "cleanup")
    await view.open()
    result = await view.execute([1, 3, 5, 8])
    assert result["status"] == "applied" and library.calls.count("list") == 2
    assert library.posts == [
        ("batch-del", dict(resources="101:2,103:2,105:2,108:2", media_id="11", platform="web"))
    ]


async def test_single_add_has_cover_without_extra_fetch(library):
    view = await library.reviewer(1, "add")
    await view.open()
    assert view.checked[0].cover_key == "i1/" + COVER and view.checked[0].duration == 125
    assert library.calls == ["nav", "view", "list-all"]


async def test_deep_folder_uses_only_matching_pages_even_after_insert(library):
    library.folders[11][:0] = range(200, 2199)
    view = await library.reviewer(8, "copy")
    state = await view.open()
    assert state["rows"][0]["title"] == "Video 100"
    assert library.calls.count("list") == 2
    library.folders[11].insert(0, 2350)
    result = await view.execute([7, 5, 2, 0])
    assert result["results"] == ["applied", "skipped", "applied", "skipped"] + [
        "skipped",
        "applied",
        "skipped",
        "applied",
    ]
    # After the insert the freshly read index puts all selected videos on one page.
    assert library.calls.count("list") == 3 and "view" not in library.calls
    assert library.folders[22] == [130, 100, 102, 105, 107]
    assert library.folders[11][-8:] == list(range(107, 115))


async def test_cleanup_spares_recovered_video_before_confirmation(library):
    library.invalid.update(range(100, 110))
    view = await library.reviewer(10, "cleanup")
    await view.open()
    library.invalid.remove(108)
    result = await view.execute([1, 3, 5, 8])
    assert result["status"] == "partial" and result["results"][8] == "stale"
    assert len(library.posts) == 1 and library.posts[0][1]["resources"] == "101:2,103:2,105:2"
    assert 108 in library.folders[11]
