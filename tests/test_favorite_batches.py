"""Offline HTTP-level batch contract. Run the timed case with pytest -s -k twenty_moves."""

import asyncio
import sys
from contextlib import contextmanager
from time import perf_counter
from urllib.parse import parse_qs

import httpx
import pytest

from suibili import app, favorites
from suibili.auth.storage import Store
from suibili.favorites import Change, Inbox
from suibili.network import Network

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
                if op == "copy":
                    assert form["mid"] == "20" and set(ids) <= set(
                        self.folders[int(form["src_media_id"])]
                    )
                    self.folders[int(form["tar_media_id"])].extend(ids[:-1] if self.drop else ids)
                else:
                    assert op == "batch-del"
                    for aid in ids:
                        self.folders[int(form["media_id"])].remove(aid)
            data = None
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
    assert reads <= 8 and execution <= 25 and 1 < library.peak <= 6
    assert [op for op, _ in library.posts] == ["copy", "batch-del"] * 2
    assert view.checked[0].cover_key == "i1/" + COVER and view.checked[0].duration == 125
    assert "hdslb" not in str(state)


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
