"""End-to-end review with temporary proposals and a synthetic Bilibili transport."""

import sys
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from suibili import app, desktop, diagnostics, favorites, mcp_access, server
from suibili.auth.storage import Store
from suibili.contracts import SuiError
from suibili.network import Network

SPACE = "account-" + "d" * 32
COVER = "https://i1.hdslb.com/bfs/archive/" + "b" * 40 + ".jpg"


def rename(fid=22, title="新名称"):
    return dict(action="rename_folder", source=fid, new_title=title, reason="按用途整理")


def delete(fid=22):
    return dict(action="delete_folder", source=fid, reason="合并归档")


class Catalog:
    def __init__(self):
        self.session_id = "original-session"
        self.rows = {
            11: self.folder(11, 0, "默认收藏夹", 1),
            22: self.folder(22, 23, "个人剪辑", 42),
            33: self.folder(33, 22, "旅行素材", 0),
            44: self.folder(44, 22, "风光", 3),
        }
        self.contents = {fid: self.items(m["media_count"]) for fid, m in self.rows.items()}
        self.unlisted = set()
        self.posts = []
        self.reads = []
        self.fail = None
        self.mid = 5

    def folder(self, fid, attr, title, count):
        return dict(
            id=fid,
            mid=5,
            attr=attr,
            title=title,
            media_count=count,
            cover=COVER,
            cover_type=2,
            intro="原介绍 & <不改>",
            state=0,
        )

    def items(self, n):
        return [
            dict(
                type=2,
                id=i,
                bvid=f"BV{i:010}",
                duration=i,
                upper={"name": "讲者"},
                title=f"场景 {i}" if i != 8 else "已失效视频",
                attr=0 if i != 8 else 9,
                cover=COVER,
            )
            for i in range(1, n + 1)
        ]

    async def cookies(self, refresh=False):
        return {"SESSDATA": "test"}

    def expire_if_current(self, ticket):
        pytest.fail("unexpected expiry")

    async def note_space(self, **kwargs):
        return SPACE

    @contextmanager
    def favorite_lease(self, space, *, session_id=None):
        assert space == SPACE
        assert self.session_id == session_id
        yield {"SESSDATA": "test", "bili_jct": "mock"}

    def respond(self, req):
        assert req.url.host == "api.bilibili.com"
        path = req.url.path
        if req.method == "POST":
            assert req.headers["Cookie"] == "SESSDATA=test; bili_jct=mock"
            form = {
                k: v[0] for k, v in parse_qs(req.content.decode(), keep_blank_values=True).items()
            }
            assert form.pop("csrf") == "mock"
            self.posts.append((path, form))
            if path == "/x/v3/fav/resource/move":
                source, target = int(form["src_media_id"]), int(form["tar_media_id"])
                for entry in form["resources"].split(","):
                    aid = int(entry.split(":")[0])
                    row = next(m for m in self.contents[source] if m["id"] == aid)
                    self.contents[source].remove(row)
                    self.contents[target].append(row)
                for fid in (source, target):
                    self.rows[fid]["media_count"] = len(self.contents[fid])
                if self.fail == "replaced":
                    self.contents[source][0].update(id=999, bvid="BV0000000999")
                data = 0
            elif path == "/x/v3/fav/folder/edit":
                f = self.rows[int(form["media_id"])]
                f.update(title=form["title"], intro=form["intro"], cover=form["cover"])
                if self.fail == "cover":
                    f["cover"] = ""
                data = f
            else:
                assert path == "/x/v3/fav/folder/del"
                for fid in form["media_ids"].split(","):
                    if self.fail == "partial" and fid == "33":
                        continue
                    self.rows.pop(int(fid))
                data = 0
            if self.fail == "ack":
                raise httpx.ReadTimeout("lost response")
        else:
            assert req.headers["Cookie"] == "SESSDATA=test"
            p = req.url.params
            fid = int(p.get("media_id", 0))
            self.reads.append((path.split("/")[-1], fid))
            if path.endswith("/nav"):
                data = dict(mid=self.mid, isLogin=True)
            elif path.endswith("/view"):
                data = dict(
                    bvid=p["bvid"],
                    aid=int(p["bvid"][2:]),
                    title="录像",
                    owner={"name": "讲者"},
                    pages=[dict(cid=1, part="示例", duration=110)],
                )
            elif path.endswith("/list-all"):
                assert p["up_mid"] == str(self.mid)
                data = {"count": len(self.rows), "list": list(self.rows.values())}
                if "rid" in p:
                    data["list"] = [
                        dict(
                            row,
                            fav_state=int(
                                any(m["id"] == int(p["rid"]) for m in self.contents[fid])
                            ),
                        )
                        for fid, row in self.rows.items()
                    ]
                if self.posts and self.fail == "incomplete":
                    data["list"].pop()
            elif path == "/x/v3/fav/folder/info":
                data = self.rows[fid]
            elif path.endswith("/ids"):
                if self.fail == "rate":
                    return httpx.Response(429)
                data = [
                    {"type": m["type"], "id": m["id"]}
                    if m["id"] in self.unlisted
                    else {"type": m["type"], "id": m["id"], "bvid": m["bvid"]}
                    for m in self.contents[fid]
                ]
            else:
                assert path == "/x/v3/fav/resource/list" and p["ps"] == "20"
                if self.fail == "read":
                    return httpx.Response(429)
                start = (int(p["pn"]) - 1) * 20
                data = dict(
                    medias=[
                        m
                        for m in self.contents[fid][start : start + 20]
                        if m["id"] not in self.unlisted
                    ],
                    has_more=start + 20 < len(self.contents[fid]),
                )
        return httpx.Response(200, json={"code": 0, "data": data})

    async def reviewer(self, *actions, confirm=lambda _: True, interactive=True):
        changes = favorites._CHANGES.validate_python(list(actions))
        plan = favorites.Inbox(app.home(), SPACE).submit(changes)
        return await favorites.local_reviewer(
            False, confirm, request_id=plan["id"] if interactive else None
        )


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    if sys.platform != "win32":
        monkeypatch.setattr(Store, "_seal", staticmethod(lambda path, raw: path.write_bytes(raw)))
        monkeypatch.setattr(Store, "_unseal", staticmethod(lambda path: path.read_bytes()))
    store = Catalog()
    monkeypatch.setattr(
        Store,
        "load",
        lambda _: SimpleNamespace(
            ticket="test", note_space=SPACE, expired=False, session_id=store.session_id
        ),
    )
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(app, "session", lambda: store)
    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(store.respond))
    )
    monkeypatch.setattr(app, "Network", favorites.Network)
    return store


async def test_mcp_schema_and_queue_do_not_execute_or_disclose_folder_contents(
    catalog, monkeypatch
):
    opened = []
    monkeypatch.setattr(
        desktop, "request_review", lambda key, home: opened.append(key) or "requested"
    )
    with mcp_access.override(frozenset({"favorites", "favorites_private", "favorite_proposals"})):
        srv = server.make_server()
        tool = next(t for t in await srv.list_tools() if t.name == "bili_fav_propose")
        assert "delete_folder" in str(tool.inputSchema) and "rename_folder" in str(tool.inputSchema)
        _, plan = await srv.call_tool(tool.name, {"changes": [delete(), delete(33)]})
        assert plan["window"] == "requested" and opened == [plan["id"]]
        assert not catalog.posts and "changes" not in plan
        assert {endpoint for endpoint, _ in catalog.reads} <= {"nav", "list-all"}
        _, state = await srv.call_tool("bili_fav_status", {"plan_id": plan["id"]})
        assert state["status"] == "pending" and "rows" not in state
        reviewer = await favorites.local_reviewer(False, None)
        assert (await reviewer.open())["rows"][0]["count"] == 42
        with pytest.raises(SuiError):
            await reviewer.execute([0])
        assert not catalog.posts
        reviewer.reject()
        _, pending = await srv.call_tool(tool.name, {"changes": [rename()], "open_review": False})
        assert pending["status"] == "pending" and len(opened) == 1


@pytest.mark.parametrize(
    "bad",
    [
        rename(title="  "),
        rename(title="假\n标题"),
        rename(title="混\u202e淆"),
        delete() | {"bvid": "BV1234567890"},
        delete() | {"new_title": "改名"},
        rename() | {"source": True},
        rename() | {"intro": "覆盖"},
        rename() | {"privacy": 0},
        rename() | {"cover": "别的"},
        delete() | {"reason": "覆\n盖"},
        delete() | {"approved": True},
    ],
)
def test_action_schema_rejects_hidden_and_irrelevant_fields(bad):
    with pytest.raises(ValueError):
        favorites.FolderChange.model_validate(bad)


async def test_type_boundaries_and_authorization(catalog):
    action = favorites.FolderChange.model_validate
    a = action(delete())
    # Mixing types is valid. Moving into a destination marked for deletion isn't.
    video = favorites.Change(
        bvid="BV0123456789", source=11, target=22, action="move", reason="整理"
    )
    for invalid in (
        [a, a],
        [a, video],
        [video, a],
        [a, action(rename(22))],
        [action(rename()), action(rename(33))],
    ):
        with pytest.raises(SuiError):
            favorites.Inbox(app.home(), SPACE).submit(invalid)
    with diagnostics.mcp_call(), mcp_access.override(frozenset({"favorites"})):
        assert (await favorites.propose([a]))["error"] == "ACCESS_DENIED"
    assert not catalog.posts and not catalog.reads


async def test_delete_preview_every_page_and_single_selected_batch(catalog):
    view = await catalog.reviewer(delete(), delete(33), delete(44))
    state = await view.open()
    assert state["interactive"] and not state["enabled"]
    assert [r["count"] for r in state["rows"]] == [42, 0, 3]
    assert state["rows"][0]["source"] == dict(name="个人剪辑", id="22", visibility="私密")
    assert state["rows"][0]["invalidCount"] == 1
    assert "hdslb" not in str(state) and "原介绍" not in str(state)
    assert len(view.checked[0].members) == 42 and view.checked[0].members[-1].title == "场景 42"
    assert catalog.reads.count(("list", 22)) == 3 and len(catalog.reads) <= 6
    assert not catalog.posts
    result = await view.execute([1, 0])
    assert result["results"] == ["applied", "applied", "skipped"]
    assert catalog.posts == [("/x/v3/fav/folder/del", dict(media_ids="22,33", platform="web"))]
    assert set(catalog.rows) == {11, 44}
    assert catalog.reads.count(("list", 22)) == 3 and catalog.reads.count(("ids", 22)) == 1
    with pytest.raises(SuiError):
        await view.execute([0])


async def test_private_rename_preserves_metadata_and_does_not_fetch_any_videos(catalog):
    answers = iter([False, True])
    view = await catalog.reviewer(rename(), rename(33, "空夹"), confirm=lambda items: next(answers))
    state = await view.open()
    assert state["rows"][0]["newTitle"] == "新名称"
    assert "原介绍" not in str(state)
    assert (await view.execute([0]))["status"] == "pending" and not catalog.posts
    assert (await view.execute([0, 1]))["results"] == ["applied", "applied"]
    assert catalog.posts == [
        (
            "/x/v3/fav/folder/edit",
            dict(media_id="22", title="新名称", privacy="1", cover=COVER, intro="原介绍 & <不改>"),
        ),
        (
            "/x/v3/fav/folder/edit",
            dict(media_id="33", title="空夹", privacy="0", cover=COVER, intro="原介绍 & <不改>"),
        ),
    ]
    assert not any(op in {"list", "ids"} for op, _ in catalog.reads)


async def test_one_mcp_call_rename_delete_and_video_in_any_order(catalog, monkeypatch):
    opened = []
    monkeypatch.setattr(
        desktop, "request_review", lambda key, home: opened.append(key) or "requested"
    )
    with mcp_access.override(frozenset({"favorites", "favorites_private", "favorite_proposals"})):
        srv = server.make_server()
        schema = next(t.inputSchema for t in await srv.list_tools() if t.name == "bili_fav_propose")
        assert set(schema["properties"]) == {"changes", "open_review"}
        video = dict(action="remove", bvid="BV0000000001", source=22, reason="只选中其他页")
        _, plan = await srv.call_tool(
            "bili_fav_propose", {"changes": [delete(44), video, rename(33)]}
        )
        assert opened == [plan["id"]]
        catalog.reads.clear()  # Measure the review, independently of the MCP access check.
        confirms = []
        view = await favorites.local_reviewer(
            False, lambda items: confirms.append(items) or True, request_id=plan["id"]
        )
        result = await view.open()
        assert [r["action"] for r in result["rows"]] == ["delete_folder", "remove", "rename_folder"]
        assert len(view.checked[0].members) == 3
        assert catalog.reads.count(("list-all", 0)) == 1
        receipt = await view.execute([2, 0])
        assert receipt["results"] == ["applied", "skipped", "applied"]
        assert len(confirms) == 1 and len(confirms[0]) == 2
        assert catalog.rows[33]["title"] == "新名称" and 44 not in catalog.rows
        assert 22 in catalog.rows


@pytest.mark.parametrize("case", ["rename", "delete", "replaced"])
async def test_move_and_handle_same_source_once_with_one_consent(catalog, case):
    from suibili.desktop import approval

    prompts = []
    view = await catalog.reviewer(
        rename(44) if case == "rename" else delete(44),
        dict(action="move", source=44, target=33, reason="保留这一条", bvid="BV0000000001"),
        confirm=lambda items: prompts.append(approval.confirmation_text(items)) or True,
    )
    await view.open()
    assert catalog.reads.count(("list", 44)) == 1
    catalog.fail = case
    result = await view.execute([0, 1])
    assert len(prompts) == 1
    assert [m["id"] for m in catalog.contents[33]] == [1]
    assert catalog.reads.count(("list", 44)) == 2  # Preview and fresh preflight.
    if case == "rename":
        assert catalog.rows[44]["title"] == "新名称"
        assert result["results"] == ["applied", "applied"]
    else:
        assert "剩余 2 条" in prompts[0]
        # One index for preview, one for preflight and one after moving.
        assert catalog.reads.count(("ids", 44)) <= 3
        if case == "replaced":
            assert result["results"] == ["not_sent", "applied"]
            assert len(catalog.posts) == 1 and 44 in catalog.rows
        else:
            assert result["results"] == ["applied", "applied"]
            assert 44 not in catalog.rows


async def test_more_than_one_page_of_folders_is_still_one_decision(catalog):
    ids = range(100, 124)
    for i in ids:
        catalog.rows[i] = catalog.folder(i, 2, f"历史 {i}", 0)
        catalog.contents[i] = []
    view = await catalog.reviewer(*(delete(i) for i in ids))
    assert len((await view.open())["rows"]) == 24
    result = await view.execute(list(range(24)))
    assert result["results"] == ["applied"] * 24
    assert len(catalog.posts) == 1


async def test_hidden_members_are_shown_by_numeric_id_and_rechecked(catalog):
    catalog.unlisted = {3, 41, 42}
    view = await catalog.reviewer(delete())
    state = await view.open()
    assert state["rows"][0]["unlistedCount"] == 3
    members = view.checked[0].members
    assert len(members) == 42 and members[2].label == "av3"
    assert members[40].title == "平台未返回标题" and members[41].label == "av42"
    assert catalog.reads.count(("ids", 22)) == 1 and catalog.reads.count(("list", 22)) == 3
    assert (await view.execute([0]))["status"] == "applied"
    assert catalog.reads.count(("ids", 22)) == 2


@pytest.mark.parametrize("rid", [21, 41])
async def test_sparse_cleanup_keeps_valid_choice_across_fully_hidden_pages(catalog, rid):
    catalog.contents[22][rid - 1].update(attr=9, title="已失效视频")
    catalog.unlisted = set(range(1, 20))
    item = dict(action="cleanup", source=22, bvid=f"BV{rid:010}", reason="失效候选")
    reviewer = await catalog.reviewer(item, confirm=None, interactive=False)
    assert not (await reviewer.open())["rows"][0].get("stale")
    reviewer.save_selection([0])
    catalog.unlisted = set(range(1, rid))
    catalog.reads.clear()
    fresh = await favorites.local_reviewer(False, None)
    reopened = await fresh.open()
    assert reopened["selected"] == [0] and not reopened["rows"][0].get("stale")
    assert fresh.checked[0].aid == rid
    assert catalog.reads.count(("list", 22)) == (rid + 19) // 20
    assert not catalog.posts


@pytest.mark.parametrize("when", ["review", "preflight"])
async def test_unbounded_empty_cleanup_pages_stop_without_forgetting_selection(catalog, when):
    respond = catalog.respond
    pages = []
    broken = False

    def transport(req):
        if broken and req.url.path.endswith("/resource/list"):
            pages.append(int(req.url.params["pn"]))
            assert len(pages) <= 8, "unbounded empty-page loop"
            return httpx.Response(200, json={"code": 0, "data": {"medias": [], "has_more": True}})
        return respond(req)

    catalog.respond = transport
    catalog.contents[22][20].update(attr=9, title="已失效视频")
    item = dict(action="cleanup", source=22, bvid="BV0000000021", reason="失效候选")
    view = await catalog.reviewer(item)
    await view.open()
    view.save_selection([0])
    broken = True
    if when == "review":
        with pytest.raises(SuiError, match="BAD_RESPONSE"):
            await view.open()
    else:
        result = await view.execute([0])
        assert result["status"] == "pending" and result["error"] == "BAD_RESPONSE"
    assert 1 < len(pages) <= 8 and len(pages) == len(set(pages))
    assert not view.checked and not catalog.posts
    assert view.inbox.status(view.request_id)["status"] == "pending"
    broken = False
    assert (await view.open())["selected"] == [0]
    assert not catalog.posts


async def test_completely_unlisted_but_identified_items_are_not_an_empty_folder(catalog):
    catalog.unlisted = {1, 2, 3}
    view = await catalog.reviewer(delete(44))
    state = await view.open()
    assert state["rows"][0]["unlistedCount"] == 3
    assert len(view.checked[0].members) == 3
    catalog.contents[44][0].update(type=12)
    assert (await view.execute([0]))["status"] == "stale"
    assert not catalog.posts


@pytest.mark.parametrize(
    "case", ["default", "other_owner", "kid", "incomplete", "duplicate", "collision", "no_intro"]
)
async def test_block_default_or_unverifiable_folder(catalog, case):
    action = delete()
    if case == "default":
        action = delete(11)
    if case == "kid":
        catalog.rows[22]["is_kid_playlist"] = True
    if case == "other_owner":
        catalog.rows[22]["mid"] = 9
    if case == "incomplete":
        catalog.contents[22].pop()
    if case == "duplicate":
        catalog.contents[22][2] = catalog.contents[22][1]
    if case == "collision":
        action = rename(title="风光")
    if case == "no_intro":
        action = rename()
        catalog.rows[22].pop("intro")
    view = await catalog.reviewer(action)
    if case in {"other_owner", "no_intro", "duplicate"}:
        with pytest.raises(SuiError):
            await view.open()
        assert not view.checked
    else:
        assert (await view.open())["rows"][0]["stale"]
        with pytest.raises(SuiError):
            await view.execute([0])
    assert not catalog.posts


async def test_missing_taken_and_already_renamed_only_disable_their_own_rows(catalog):
    view = await catalog.reviewer(
        delete(101), rename(33, "旅行素材"), rename(44, "默认收藏夹"), delete(22)
    )
    rows = (await view.open())["rows"]
    assert [bool(row.get("stale")) for row in rows] == [True, True, True, False]
    assert "101" in str(rows[0]) and len(view.checked[3].members) == 42
    assert ("list", 101) not in catalog.reads
    assert (await view.execute([3]))["results"] == ["stale"] * 3 + ["applied"]
    assert len(catalog.posts) == 1 and catalog.posts[0][1]["media_ids"] == "22"


@pytest.mark.parametrize("timing", ["before_open", "before_consent", "before_reopen"])
async def test_stale_move_never_silently_expands_related_deletion(catalog, timing):
    move = dict(action="move", source=44, target=33, reason="先留存", bvid="BV0000000001")
    view = await catalog.reviewer(delete(44), move, rename(22))
    if timing != "before_open":
        await view.open()
        view.save_selection([0, 1, 2])
    catalog.contents[33].append(catalog.items(1)[0])
    catalog.rows[33]["media_count"] = 1
    if timing != "before_consent":
        state = await view.open()
        assert state["rows"][1]["stale"] and state["rows"][0]["stale"]
        if timing == "before_reopen":
            assert state["selected"] == [2]
        with pytest.raises(SuiError):
            await view.execute([0, 2])
        chosen = [2]
    else:
        chosen = [0, 1, 2]
    receipt = await view.execute(chosen)
    assert receipt["results"] == ["stale", "stale", "applied"]
    assert len(catalog.posts) == 1 and catalog.rows[22]["title"] == "新名称"
    assert 44 in catalog.rows and len(catalog.contents[44]) == 3


async def test_preflight_same_count_replacement_spares_one_folder_only(catalog):
    view = await catalog.reviewer(delete(44), delete(22))
    await view.open()
    catalog.contents[44][0].update(id=888, bvid="BV0000000888")
    result = await view.execute([0, 1])
    assert result["results"] == ["stale", "applied"] and result["status"] == "partial"
    assert 44 in catalog.rows and 22 not in catalog.rows


async def test_now_empty_folder_does_not_abort_unrelated_delete(catalog, monkeypatch):
    respond = catalog.respond

    def emptied(req):
        if req.url.path.endswith("/ids") and req.url.params["media_id"] == "44":
            return httpx.Response(200, json={"code": 0, "data": None})
        return respond(req)

    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(emptied))
    )
    view = await catalog.reviewer(delete(44), delete(22))
    await view.open()
    result = await view.execute([0, 1])
    assert result["results"] == ["stale", "applied"] and result["status"] == "partial"
    assert 44 in catalog.rows and 22 not in catalog.rows


async def test_changed_target_cannot_restore_delete_without_the_move_it_depended_on(catalog):
    move = dict(action="move", source=44, target=33, reason="保留", bvid="BV0000000001")
    view = await catalog.reviewer(delete(44), move, rename(22))
    await view.open()
    view.save_selection([0, 1, 2])
    catalog.rows[33]["title"] = "用途已变"
    state = await view.open()
    # The move is still a valid proposal, but no longer the one the user picked.
    assert not state["rows"][1].get("stale")
    assert state["selected"] == [2] and not catalog.posts


async def test_stale_copy_does_not_turn_remove_into_loss_of_the_last_copy(catalog):
    video = dict(source=44, reason="留下备份", bvid="BV0000000001")
    view = await catalog.reviewer(
        dict(video, action="copy", target=33), dict(video, action="remove"), rename(22)
    )
    await view.open()
    del catalog.rows[33]
    receipt = await view.execute([0, 1, 2])
    assert receipt["results"] == ["stale", "stale", "applied"]
    assert catalog.contents[44][0]["id"] == 1 and len(catalog.posts) == 1


async def test_reopen_restores_unchanged_selections_not_same_size_folder_replacements(catalog):
    view = await catalog.reviewer(delete(44), rename(22), delete(33))
    await view.open()
    view.save_selection([0, 1, 2])
    view.cancel()
    catalog.contents[44][0].update(id=777, bvid="BV0000000777")
    catalog.rows[22]["intro"] += "变动"
    reopened = await favorites.local_reviewer(False, None, request_id=view.request_id)
    state = await reopened.open()
    assert state["selected"] == [2] and not catalog.posts
    with pytest.raises(SuiError):
        await reopened.execute([2])


@pytest.mark.parametrize(
    "case",
    [
        "same_count_swap",
        "changed_title",
        "private",
        "description",
        "default",
        "new_item",
        "account",
    ],
)
async def test_drift_before_write_cannot_apply(catalog, case):
    action = rename() if case in {"description", "private"} else delete()
    view = await catalog.reviewer(action)
    await view.open()
    if case == "same_count_swap":
        catalog.contents[22][-1].update(id=999, bvid="BV1111111111")
    elif case == "changed_title":
        catalog.rows[22]["title"] = "改名"
    elif case == "private":
        catalog.rows[22]["attr"] ^= 1
    elif case == "description":
        catalog.rows[22]["intro"] = "外部变更"
    elif case == "default":
        catalog.rows[22]["attr"] = 1
    elif case == "account":
        catalog.mid = 42
    else:
        catalog.contents[22].append(catalog.items(43)[-1])
    assert (await view.execute([0]))["status"] == "stale"
    assert not catalog.posts


@pytest.mark.parametrize("failure", ["partial", "incomplete", "ack", "cover"])
async def test_lost_ack_and_post_state_verification(catalog, failure):
    catalog.fail = failure
    view = (
        await catalog.reviewer(rename(), rename(33, "下一项"))
        if failure == "cover"
        else await catalog.reviewer(delete(), delete(33))
    )
    await view.open()
    receipt = await view.execute([0, 1])
    if failure == "ack":
        assert receipt["status"] == "applied"
    elif failure == "partial":
        assert receipt["status"] == "partial" and receipt["results"] == ["applied", "uncertain"]
    elif failure == "cover":
        assert receipt["results"] == ["uncertain", "not_sent"]
    else:
        assert receipt["status"] == "uncertain" and receipt["results"] == ["uncertain", "uncertain"]
    assert len(catalog.posts) == 1


async def test_rate_limit_before_writing_can_manually_reopen_same_plan(catalog):
    view = await catalog.reviewer(delete())
    catalog.fail = "read"
    with pytest.raises(SuiError, match="RATE_LIMITED"):
        await view.open()
    assert view.inbox.status(view.request_id)["status"] == "pending" and not catalog.posts
    catalog.fail = None
    await view.open()
    catalog.fail = "rate"
    result = await view.execute([0])
    assert (
        result["error"] == "RATE_LIMITED"
        and view.inbox.status(view.request_id)["status"] == "pending"
    )
    assert not view.checked and not catalog.posts
    catalog.fail = None
    refreshed = await view.open()
    assert "error" not in refreshed and refreshed["selected"] == [0]
    assert "error" not in view.inbox.status(view.request_id)
    assert diagnostics.recent(app.home())[-1]["code"] == "OK"
    receipt = await view.execute([0])
    assert receipt["status"] == "applied" and "error" not in receipt
    assert len(catalog.posts) == 1


@pytest.mark.parametrize("operation", ["edit", "del"])
async def test_folder_write_rate_limit_names_real_route(catalog, operation, monkeypatch):
    source = catalog.respond

    def throttle(req):
        if req.method == "POST":
            assert req.url.path == "/x/v3/fav/folder/" + operation
            return httpx.Response(429)
        return source(req)

    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(throttle))
    )
    view = await catalog.reviewer(rename() if operation == "edit" else delete())
    await view.open()
    assert (await view.execute([0]))["status"] == "uncertain"
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    assert trace["phase"] == "write" and trace["writes_started"] == 1
    assert trace["endpoint"] == "/x/v3/fav/folder/" + operation
    assert trace["code"] == "RATE_LIMITED" and trace["http_status"] == 429
    assert all(t not in str(trace) for t in ("个人剪辑", "新名称", "hdslb", "原介绍"))


async def test_next_rename_recheck_is_not_previous_readback(catalog, monkeypatch):
    source = catalog.respond

    def limit_second(req):
        if catalog.posts and req.url.path.endswith("/info") and req.url.params["media_id"] == "33":
            return httpx.Response(412)
        return source(req)

    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(limit_second))
    )
    view = await catalog.reviewer(rename(), rename(33, "下一项"))
    await view.open()
    receipt = await view.execute([0, 1])
    assert receipt["results"] == ["applied", "not_sent"]
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    assert trace["writes_started"] == 1 and trace["phase"] == "recheck"
    assert trace["endpoint"] == "/x/v3/fav/folder/info" and trace["http_status"] == 412
