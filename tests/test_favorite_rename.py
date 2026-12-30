"""Rename against synthetic live folder forms, never proposal-provided metadata."""

import httpx
import pytest
from test_favorite_folders import COVER, delete, rename
from test_favorite_folders import catalog as catalog

from suibili import app, diagnostics

NEXT = "https://i1.hdslb.com/bfs/archive/" + "a" * 40 + ".jpg"


@pytest.mark.parametrize("attr,kind", [(2, 0), (2, 2), (6, 0)])
async def test_edit_can_normalize_response_flags_without_changing_the_form(catalog, attr, kind):
    respond = catalog.respond

    def normalize(req):
        reply = respond(req)
        if req.url.path.endswith("/edit") and len(catalog.posts) == 1:
            catalog.rows[44].update(attr=attr, cover_type=kind, cover=COVER.replace("i1.", "i0."))
        return reply

    catalog.respond = normalize
    desk = await catalog.reviewer(rename(44), rename(22, "另一夹"), delete(33))
    await desk.open()
    result = await desk.execute([0, 1, 2])
    assert result["results"] == ["applied", "applied", "applied"]
    assert [url.split("/")[-1] for url, _ in catalog.posts] == ["edit", "edit", "del"]
    assert catalog.posts[0][1]["privacy"] == "0" and catalog.posts[0][1]["cover"] == COVER
    assert catalog.reads.count(("info", 44)) == 2
    assert catalog.reads.count(("ids", 33)) == 1


@pytest.mark.parametrize("stale_name", [True, False])
async def test_delete_rechecks_members_once_even_when_all_renames_stale(catalog, stale_name):
    desk = await catalog.reviewer(rename(22), delete(44))
    await desk.open()
    catalog.reads.clear()
    if stale_name:
        catalog.rows[22]["title"] = "另一个名称"
    catalog.contents[44][0]["id"] = 12345
    result = await desk.execute([0, 1])
    assert result["results"] == ["stale" if stale_name else "applied", "stale"]
    assert catalog.reads.count(("ids", 44)) == 1 and 44 in catalog.rows
    assert len(catalog.posts) == int(not stale_name)


@pytest.mark.parametrize(
    "change", [dict(attr=3), dict(cover=""), dict(cover=NEXT), dict(intro="changed")]
)
async def test_normalized_flags_do_not_hide_unintended_edits(catalog, change):
    respond = catalog.respond

    def changed(req):
        reply = respond(req)
        if req.url.path.endswith("/edit"):
            catalog.rows[44].update({"attr": 2, "cover_type": 0} | change)
        return reply

    catalog.respond = changed
    desk = await catalog.reviewer(rename(44), delete(33))
    await desk.open()
    result = await desk.execute([0, 1])
    assert result["results"] == ["uncertain", "not_sent"]
    assert len(catalog.posts) == 1


async def test_one_unconfirmed_name_does_not_suppress_unrelated_approved_folders(catalog):
    old = dict(catalog.rows[44])
    respond = catalog.respond

    def delayed(req):
        reply = respond(req)
        if catalog.posts and req.url.path.endswith("/info") and req.url.params["media_id"] == "44":
            return httpx.Response(200, json={"code": 0, "data": old})
        return reply

    catalog.respond = delayed
    desk = await catalog.reviewer(rename(44), rename(22, "另一夹"), delete(33))
    await desk.open()
    result = await desk.execute([0, 1, 2])
    assert result["status"] == "partial"
    assert result["results"] == ["uncertain", "applied", "applied"]
    assert [url.split("/")[-1] for url, _ in catalog.posts] == ["edit", "edit", "del"]
    assert catalog.reads.count(("info", 44)) == 3


@pytest.mark.parametrize("incomplete", [{"intro": None}, {"cover": 0}, {"cover_type": False}])
async def test_only_incomplete_preview_forms_need_an_extra_lookup(catalog, incomplete):
    respond = catalog.respond
    catalog.rows[33].update(intro="", cover="", cover_type=0)

    def mixed(req):
        reply = respond(req)
        if req.url.path.endswith("/list-all"):
            body = reply.json()
            for row in body["data"]["list"]:
                if row["id"] == 44:
                    row.update(incomplete)
            return httpx.Response(200, json=body)
        return reply

    catalog.respond = mixed
    view = await catalog.reviewer(rename(), rename(33, "分类甲"), rename(44, "分类乙"))
    await view.open()
    assert [fid for op, fid in catalog.reads if op == "info"] == [44]
    catalog.reads.clear()
    assert (await view.execute([0, 1, 2]))["results"] == ["applied"] * 3
    assert [fid for op, fid in catalog.reads if op == "info"] == [22, 22, 33, 33, 44, 44]


@pytest.mark.parametrize("phase", ["sparse_review", "sparse_recheck", "full_recheck"])
@pytest.mark.parametrize(
    ("field", "new_value", "reason"),
    [
        ("cover", NEXT.replace("/archive/", "/album/"), "rename_cover"),
        ("intro", "", "rename_intro"),
        ("cover_type", 0, "rename_type"),
    ],
)
async def test_lagging_detail_cannot_undo_explicit_directory_change(
    catalog, phase, field, new_value, reason
):
    catalog.rows[44]["cover"] = COVER.replace("/archive/", "/album/")
    old = dict(catalog.rows[44])
    respond = catalog.respond

    def delayed(req):
        reply = respond(req)
        if req.url.path.endswith("/folder/info") and not catalog.posts:
            return httpx.Response(200, json={"code": 0, "data": old})
        if req.url.path.endswith("/list-all") and phase.startswith("sparse"):
            body = reply.json()
            for row in body["data"]["list"]:
                for key in {"intro", "cover", "cover_type"} - {field}:
                    del row[key]
            return httpx.Response(200, json=body)
        return reply

    catalog.respond = delayed
    view = await catalog.reviewer(rename(44))
    if phase == "sparse_review":
        catalog.rows[44][field] = new_value
        assert (await view.open())["rows"][0]["stale"]
    else:
        await view.open()
        catalog.rows[44][field] = new_value
        assert (await view.execute([0]))["results"] == ["stale"]
    assert not catalog.posts and catalog.rows[44][field] == new_value
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    assert trace["reconciliation"][phase.split("_")[1]] == {reason: 1}


async def test_move_then_rename_when_folder_info_count_lags(catalog):
    respond = catalog.respond

    def delayed_count(req):
        if catalog.posts and req.url.path.endswith("/folder/info"):
            data = dict(catalog.rows[33], media_count=0)
            return httpx.Response(200, json={"code": 0, "data": data})
        return respond(req)

    catalog.respond = delayed_count
    view = await catalog.reviewer(
        dict(action="move", source=44, target=33, reason="归档", bvid="BV0000000001"),
        rename(33),
    )
    await view.open()
    result = await view.execute([0, 1])
    assert result["results"] == ["applied", "applied"]
    assert [path.rsplit("/", 1)[-1] for path, _ in catalog.posts] == ["move", "edit"]
    assert catalog.rows[33]["title"] == "新名称"


@pytest.mark.parametrize("phase", ["review", "recheck", "readback"])
async def test_rename_count_is_not_an_edit_field(catalog, phase):
    respond = catalog.respond

    def changed_count(req):
        reply = respond(req)
        if req.url.path.endswith("/list-all"):
            # A directory of headers alone cannot supply the edit form.
            body = reply.json()
            for row in body["data"]["list"]:
                for key in ("intro", "cover", "cover_type"):
                    del row[key]
            return httpx.Response(200, json=body)
        if req.url.path.endswith("/folder/info") and (
            (phase == "review" and catalog.reads.count(("info", 22)) == 1)
            or (phase == "readback" and catalog.posts)
        ):
            return httpx.Response(
                200, json={"code": 0, "data": dict(catalog.rows[22], media_count=41)}
            )
        return reply

    catalog.respond = changed_count
    view = await catalog.reviewer(rename())
    assert not (await view.open())["rows"][0].get("stale")
    if phase == "recheck":
        catalog.rows[22]["media_count"] = 43
    assert (await view.execute([0]))["results"] == ["applied"]
    assert catalog.reads.count(("info", 22)) == 3 and len(catalog.posts) == 1
    assert catalog.posts[0][1]["intro"] == "原介绍 & <不改>"
    assert catalog.posts[0][1]["cover"] == COVER
    traces = diagnostics.recent(app.home(), plan=view.request_id[:8])
    assert any(row.get("reconciliation", {}).get(phase, {}).get("rename_count") for row in traces)


@pytest.mark.parametrize("code", [-400, False, "0"])
async def test_rejected_edit_is_not_a_lost_reply(catalog, code):
    respond = catalog.respond

    def same_title(req):
        # A concurrent actor could have set the same name despite the explicit refusal.
        reply = respond(req)
        if req.url.path.endswith("/folder/edit"):
            return httpx.Response(200, json={"code": code})
        return reply

    catalog.respond = same_title
    view = await catalog.reviewer(rename(), delete(33))
    await view.open()
    catalog.reads.clear()
    receipt = await view.execute([0, 1])
    if code == -400:
        assert receipt["results"] == ["uncertain", "not_sent"]
        assert receipt["error"] == "BAD_RESPONSE"
        assert catalog.reads.count(("info", 22)) == 1
        assert len(catalog.posts) == 1
    else:
        assert receipt["results"] == ["applied", "applied"]
        assert catalog.reads.count(("info", 22)) == 2
        assert len(catalog.posts) == 2


@pytest.mark.parametrize("fid", [33, 44], ids=["incoming", "outgoing"])
@pytest.mark.parametrize("timing", ["move", "edit"])
@pytest.mark.parametrize("host", ["i1", "i2"])
async def test_member_cover_updates_without_overwriting_live_metadata(catalog, fid, timing, host):
    catalog.rows[fid].update(cover_type=0)
    # Folder 33 will receive this cover; folder 44 will lose its current first item.
    catalog.contents[44][0 if fid == 33 else 1]["cover"] = NEXT
    for entry in catalog.contents[44]:
        entry["cover"] = entry["cover"].replace("i1.hdslb", host + ".hdslb")
    respond = catalog.respond

    def new_cover(req):
        reply = respond(req)
        if req.url.path.endswith("/" + timing):
            catalog.rows[fid]["cover"] = NEXT
        return reply

    catalog.respond = new_cover
    view = await catalog.reviewer(
        dict(action="move", source=44, target=33, bvid="BV0000000001", reason="归档"),
        rename(fid),
    )
    await view.open()
    receipt = await view.execute([0, 1])
    assert receipt["results"] == ["applied", "applied"]
    assert len(catalog.posts) == 2
    assert catalog.posts[-1][1]["cover"] == (NEXT if timing == "move" else COVER)
    assert catalog.rows[fid]["cover"] == NEXT
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    phase = "recheck" if timing == "move" else "readback"
    assert trace["reconciliation"][phase]["rename_cover"] == 1
    assert "hdslb" not in str(trace)


async def test_incoming_video_does_not_authorize_replacing_uploaded_cover(catalog):
    catalog.rows[33]["cover"] = COVER.replace("/archive/", "/album/")
    catalog.contents[44][0]["cover"] = NEXT
    respond = catalog.respond

    def override(req):
        reply = respond(req)
        if req.url.path.endswith("/move"):
            catalog.rows[33]["cover"] = NEXT
        return reply

    catalog.respond = override
    view = await catalog.reviewer(
        dict(action="move", source=44, target=33, bvid="BV0000000001", reason="归档"),
        rename(33),
    )
    await view.open()
    assert (await view.execute([0, 1]))["results"] == ["applied", "stale"]
    assert len(catalog.posts) == 1


@pytest.mark.parametrize(
    ("case", "reads", "outcome"),
    [
        ("one_read_late", 2, "applied"),
        ("still_old", 2, "uncertain"),
        ("rate_limited", 2, "uncertain"),
        ("other_name", 1, "uncertain"),
        ("changed_intro", 1, "uncertain"),
    ],
)
async def test_only_an_unchanged_old_form_allows_one_read_only_retry(catalog, case, reads, outcome):
    original = dict(catalog.rows[22])
    respond = catalog.respond
    attempts = 0

    def delayed(req):
        nonlocal attempts
        if catalog.posts and req.url.path.endswith("/folder/info"):
            attempts += 1
            if case == "rate_limited" and attempts == 2:
                return httpx.Response(412)
            if attempts == 1 or case == "still_old":
                if case == "other_name":
                    original["title"] = "另一个名称"
                if case == "changed_intro":
                    original["intro"] = "不同的简介"
                return httpx.Response(200, json={"code": 0, "data": original})
        return respond(req)

    catalog.respond = delayed
    view = await catalog.reviewer(rename())
    await view.open()
    receipt = await view.execute([0])
    assert receipt["results"] == [outcome]
    assert attempts == reads and len(catalog.posts) == 1
    if case == "rate_limited":
        assert receipt["error"] == "RATE_LIMITED"
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    assert trace["reconciliation"]["readback"].get("rename_lag", 0) == reads - 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"id": 55}, "rename_missing"),
        ({"mid": 42}, "rename_owner"),
        ({"attr": 22}, "rename_attr"),
        ({"is_kid_playlist": True}, "rename_attr"),
        ({"title": "外部变更"}, "rename_title"),
        ({"intro": "外部变更"}, "rename_intro"),
        ({"cover": NEXT}, "rename_cover"),
        ({"cover_type": 1}, "rename_type"),
        ({"cover_type": False}, "rename_type"),
    ],
)
@pytest.mark.parametrize("phase", ["recheck", "readback"])
async def test_rename_requires_matching_metadata_and_logs_only_reason(
    catalog, change, reason, phase
):
    catalog.rows[22]["cover_type"] = 0
    respond = catalog.respond

    def drift(req):
        reply = respond(req)
        if req.url.path.endswith("/folder/info") and bool(catalog.posts) == (phase == "readback"):
            return httpx.Response(200, json={"code": 0, "data": catalog.rows[22] | change})
        return reply

    view = await catalog.reviewer(rename())
    await view.open()
    catalog.respond = drift
    receipt = await view.execute([0])
    assert receipt["status"] == ("stale" if phase == "recheck" else "uncertain")
    assert len(catalog.posts) == (0 if phase == "recheck" else 1)
    trace = diagnostics.recent(app.home(), plan=view.request_id[:8])[-1]
    assert trace["reconciliation"][phase] == {reason: 1}
    assert all(word not in str(trace) for word in ("外部变更", "个人剪辑", "hdslb", "原介绍"))
