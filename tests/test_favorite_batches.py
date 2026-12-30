"""Offline HTTP-level batch contract. Run the timed case with pytest -s -k twenty_moves."""

import asyncio
import sys
from contextlib import contextmanager
from time import perf_counter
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

    async def note_space(self, **kw):
        return SPACE

    @contextmanager
    def favorite_lease(self, space):
        assert space == SPACE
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
    assert trace["requests"] == {"profile": 1, "folders": 1, "favorite_ids": 4, "favorites": 4}
    assert not library.posts and not trace["writes_started"]
    assert view.inbox.pending()["results"] == ["not_sent"] * 14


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
        if library.posts and req.url.params.get("rid") == "101":
            return httpx.Response(200, json={"code": 0, "data": 0})
        return await original(req)

    library.respond = respond
    view = await library.reviewer(3)
    await view.open()
    receipt = await view.execute([0, 1, 2])
    assert receipt["status"] == "uncertain" and receipt["error"] == "BAD_RESPONSE"
    assert receipt["results"] == ["applied", "uncertain", "applied"] and len(library.posts) == 1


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
    assert library.folders[11] == list(range(100, 115))
    if mode in ("renamed", "incomplete"):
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
    assert library.calls.count("list") == 3 and "view" not in library.calls
    assert library.folders[22] == [130, 100, 102, 105, 107]
    assert library.folders[11][-8:] == list(range(107, 115))


async def test_cleanup_stops_if_one_video_recovers_before_confirmation(library):
    library.invalid.update(range(100, 110))
    view = await library.reviewer(10, "cleanup")
    await view.open()
    library.invalid.remove(108)
    result = await view.execute([1, 3, 5, 8])
    assert result["status"] == "stale" and not library.posts
