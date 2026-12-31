"""Offline contract: durable acceptance, private receipts and account-local review."""

import asyncio
import json
from contextlib import contextmanager

import pytest
from test_favorite_folders import catalog as catalog
from test_favorite_folders import delete, rename
from test_favorite_operations import Fake, Inbox, Reviewer, request, setup_review
from test_favorite_operations import box as box
from test_mcp_policy import ACCOUNT, FAV, PROPOSE, call, enroll
from test_mcp_policy import home as home

from suibili import access_policy, desktop, diagnostics, favorites, mcp_access
from suibili.auth.storage import Store
from suibili.contracts import SuiError

CLIENT = "client-" + "a" * 32
CONNECTION = "connection-" + "a" * 32


@pytest.fixture
def origin(monkeypatch, box):
    actor = [CLIENT]
    grants = {"favorites", "favorite_proposals"}

    async def inbox():
        return box

    def check():
        if not {"favorites", "favorite_proposals"} <= grants:
            raise SuiError("ACCESS_DENIED")

    monkeypatch.setenv("SUIBILI_HOME", str(box.home))
    monkeypatch.setattr(favorites, "_inbox", inbox)
    monkeypatch.setattr(mcp_access, "actor", lambda: actor[0], raising=False)
    monkeypatch.setattr(mcp_access, "recheck", check, raising=False)
    monkeypatch.setattr(mcp_access, "effective", lambda: list(grants))
    return actor, grants


@pytest.mark.parametrize("registered", [True, False])
async def test_ownership_on_lost_reply_and_no_cross_client_handoff(
    box, origin, registered, monkeypatch
):
    actor, grants = origin
    actor[0] = owner = CLIENT if registered else CONNECTION
    windows = []
    monkeypatch.setattr(
        desktop, "request_review", lambda key, home: windows.append(key) or "requested"
    )
    legacy = box.submit([request()])["id"]
    with diagnostics.mcp_call():
        # Drop the first result. Recovery starts with the owner's inbox, never a resubmit.
        await favorites.propose([request()], open_review=False)
    record = next(r for r in box.list_records() if r["id"] != legacy)
    key = record["id"]
    assert len(key) == 32 and record["created_at"] > 0 and record["client"]
    assert record["items"][0]["reason"] == "整理"
    with diagnostics.mcp_call():
        assert (await favorites.open_proposal(legacy)) == {"error": "INVALID_REQUEST"}
        for other in (CLIENT, CONNECTION, "connection-" + "b" * 32, "client-" + "b" * 32):
            if owner == other:
                continue
            actor[0] = other
            assert (await favorites.open_proposal(key)) == {"error": "INVALID_REQUEST"}
            with pytest.raises(SuiError, match="INVALID_REQUEST"):
                box.status(key)
        assert not windows
        actor[0] = owner
        assert (await favorites.open_proposal(key))["id"] == key
        assert windows == [key]
        same = await favorites.propose([request()], open_review=False)
        assert same["id"] != key
        grants.remove("favorite_proposals")
        assert "error" in await favorites.open_proposal(key)
        assert windows == [key]
        for private in (box.list_records, box.clear_history, box.pending):
            with pytest.raises(SuiError, match="ACCESS_DENIED"):
                private()
    assert len(box.list_records()) == 3


async def test_lost_proposal_and_history_match_doctor_client_marker(home, monkeypatch):
    key = "a1b2c3d4e5" + "0" * 14 + "deadbeef"
    with monkeypatch.context() as patch:
        patch.setattr(access_policy, "_id", lambda: key)
        service, client_id = await enroll(FAV, PROPOSE)
    marker = (await call(service, "doctor"))["mcp_policy"]["client_marker"]
    assert client_id == key and marker == "a1b2c3d4e5"
    inbox = Inbox(home, ACCOUNT)
    with diagnostics.mcp_call(), service.connection.call():
        inbox.submit([request()])  # First response lost, so locate the pending record by host.
    [pending] = inbox.list_records()
    assert pending["client"] == f"客户端 · {marker}" and key not in str(pending)
    inbox.advance(inbox.pending(pending["id"]), "pending", "rejected")
    [history] = inbox.list_records()
    assert history["client"] == pending["client"] and history["id"] == pending["id"]
    assert (await call(service, "fav_status", plan_id=history["id"]))["status"] == "rejected"


def test_unregistered_connections_keep_distinct_labels(box, origin):
    actor, _ = origin
    with diagnostics.mcp_call():
        for suffix in ("1234abcd", "deaf5678"):
            actor[0] = "connection-" + "0" * 24 + suffix
            box.submit([request()])
    assert {r["client"] for r in box.list_records()} == {
        "未登记连接 · 1234ABCD",
        "未登记连接 · DEAF5678",
    }


class Destinations(Fake):
    async def get(self, what, **kw):
        data = await super().get(what, **kw)
        if what in {"favorite_membership", "folders"}:
            for fid, name, owner, attr in (
                (33, "私人归档", 20, 3),
                (44, "公开分享", 20, 2),
                (55, "他人", 10, 3),
                (66, "未知", 20, None),
            ):
                data["list"].append(
                    dict(
                        id=fid,
                        title=name,
                        mid=owner,
                        attr=attr,
                        media_count=0,
                        fav_state=int(fid in self.ids),
                    )
                )
        return data


async def test_revision_is_atomic_stable_by_original_row_and_requires_a_fresh_confirmation(box):
    fake = Destinations()
    key, view = setup_review(box, fake, [request(), request("copy", target=33)])
    twin = Reviewer(box, fake, fake.lease, enabled=True, confirm=lambda _: True)
    assert (await view.open())["selected"] == []
    view.save_selection([0, 1])
    before = await twin.open()
    revised = await view.revise([0], target=44, action="copy")
    assert revised["revision"] > before["revision"]
    assert revised["selected"] == [0, 1]
    a, b = revised["rows"]
    assert a["bvid"] == b["bvid"]
    assert a["action"] == "copy" and a["target"]["id"] == "44"
    assert a["original"] == request().model_dump() and b["target"]["id"] == "33"
    assert a["reason"] == a["original"]["reason"]
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await twin.revise([1], target=22)
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await twin.execute([0])
    persisted = await twin.open()
    assert persisted["selected"] == [0, 1] and persisted["rows"] == revised["rows"]
    with diagnostics.mcp_call(), pytest.raises(SuiError, match="ACCESS_DENIED"):
        await twin.revise([0], target=22)
    assert not fake.posts and box.status(key)["status"] == "pending"


@pytest.mark.parametrize(
    "args",
    [
        {"target": 11},
        {"target": 33},
        {"target": 55},
        {"target": 66},
        {"target": 77},
        {"target": True},
        {"action": "remove"},
        {"action": "cleanup"},
        {"action": "add"},
        {},
    ],
)
async def test_edit_never_changes_source_upgrades_to_delete_or_commits_invalid_plan(box, args):
    fake = Destinations()
    key, view = setup_review(box, fake, [request(), request("copy", target=33)])
    await view.open()
    original = box.pending(key)
    with pytest.raises(SuiError):
        await view.revise([0], **args)
    assert box.pending(key) == original and not fake.posts


async def test_add_retargets_only_and_rejects_target_being_deleted(catalog):
    add = dict(action="add", bvid="BV0000000099", target=22, reason="收藏")
    view = await catalog.reviewer(add, delete(44))
    await view.open()
    for indices, change in (
        ([0], dict(target=44)),
        ([0], dict(action="copy")),
        ([1], dict(target=33)),
        ([True], dict(target=33)),
        ([-1], dict(target=33)),
        ([0, 0], dict(target=33)),
    ):
        with pytest.raises(SuiError):
            await view.revise(indices, **change)
    state = await view.revise([0], target=33)
    assert state["rows"][0]["target"]["id"] == "33" and not catalog.posts


async def test_receipt_uses_actual_action_and_current_private_grant(box, origin):
    actor, grants = origin
    fake = Destinations()
    with diagnostics.mcp_call():
        key = box.submit([request()])["id"]
    view = Reviewer(box, fake, fake.lease, enabled=True, confirm=lambda _: True)
    await view.open()
    await view.revise([0], action="copy", target=33)
    await view.execute([0])
    assert fake.posts == [(100, 11, 33, False)]
    with diagnostics.mcp_call():
        expected = dict(action="copy", verified=True, result="applied")
        assert box.status(key)["items"] == [expected]
        grants.add("favorites_private")
        assert box.status(key)["items"] == [expected]  # No live directory evidence.
        assert box.status(key, visible={33})["items"] == [dict(expected, target=33)]
        grants.remove("favorites_private")
        assert box.status(key, visible={33})["items"] == [expected]
        actor[0] = CONNECTION
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            box.status(key)
    [record] = box.list_records()
    [item] = record["items"]
    assert record["completed_at"] >= record["created_at"]
    assert item["original"] == request().model_dump()
    assert item["target_name"] == "私人归档" and item["target"] == 33
    assert item["title"] == "实际标题" and item["action"] == "copy"
    assert "SESSDATA" not in str(record) and "hints" not in str(record)
    box.clear_history()
    assert not box.list_records()
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        box.status(key)
    with pytest.raises(SuiError):
        await view.execute([0])
    assert len(fake.posts) == 1


async def test_running_signal_after_durable_acceptance_and_disconnect_does_not_stop_work(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    received = []
    reader = Inbox(box.home, box.space)

    def accepted(receipt):
        assert not fake.posts
        assert reader.status(key) == receipt
        assert reader.list_records()[0]["status"] == "running"
        reader.clear_history()
        assert reader.status(key)["results"] == ["not_sent"]
        received.append(receipt["status"])
        view.cancel()  # browser closed after acceptance

    result = await view.execute([0], accepted=accepted)
    assert result["status"] == "applied" and received == ["running"]
    assert len(fake.posts) == 1
    with pytest.raises(SuiError):
        await view.execute([0], accepted=accepted)
    assert received == ["running"]


@pytest.mark.parametrize("both", [False, True])
async def test_crash_recovery_only_reads_and_never_replays_remaining_routes(box, both):
    fake = Fake()
    key, view = setup_review(box, fake, [request(), request("copy", bvid="BVabcdefghij")])
    await view.open()

    async def crash(*args, **kwargs):
        assert box.status(key)["results"] == ["uncertain", "not_sent"]
        fake.posts.append((args, kwargs))
        fake.ids = {11, 22} if both else {22}
        raise asyncio.CancelledError

    fake.post = crash
    with pytest.raises(asyncio.CancelledError):
        await view.execute([0, 1])
    reader = Inbox(box.home, box.space)
    desk = Reviewer(reader, fake, fake.lease)
    reader.clear_history()
    assert reader.status(key)["status"] == "uncertain"
    assert reader.status(key)["reconciliation"] == "available"
    assert reader.list_records()[0]["reconciliation"] == "available"
    assert reader.list_records()[0]["results"] == ["uncertain", "not_sent"]
    with diagnostics.mcp_call(), pytest.raises(SuiError, match="ACCESS_DENIED"):
        await desk.reconcile(key)
    verified = await desk.reconcile(key)
    assert verified["status"] == "partial"
    assert verified["results"] == ["copied" if both else "applied", "not_sent"]
    assert verified["items"][0]["action"] == ("copy" if both else "move")
    assert verified["items"][0]["verified"] and not verified["items"][1]["verified"]
    assert not reader.pending() and len(fake.posts) == 1
    assert await desk.reconcile(key) == verified
    reader.clear_history()
    assert not reader.list_records()


@pytest.mark.parametrize("operation", ["rename", "delete"])
async def test_interrupted_folder_recovery_does_not_send_another_post(catalog, operation):
    action = delete(44) if operation == "delete" else rename(44)
    respond = catalog.respond
    failed = False

    def interrupt(req):
        nonlocal failed
        if catalog.posts and not failed:
            failed = True
            raise asyncio.CancelledError
        return respond(req)

    catalog.respond = interrupt
    view = await catalog.reviewer(action)
    await view.open()
    with pytest.raises(asyncio.CancelledError):
        await view.execute([0])
    assert view.inbox.status(view.request_id)["results"] == ["uncertain"]
    history = await favorites.local_reviewer(False, None)
    assert (await history.reconcile(view.request_id))["results"] == ["applied"]
    assert len(catalog.posts) == 1


async def test_zero_send_interrupted_acceptance_never_replays_or_looks_sent(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()

    def crash(_):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await view.execute([0], accepted=crash)
    interrupted = Inbox(box.home, box.space)
    assert interrupted.status(key)["status"] == "failed"
    assert interrupted.status(key)["results"] == ["not_sent"]
    assert not interrupted.pending(key) and not fake.posts


@pytest.mark.parametrize(
    ("status", "results"),
    [("uncertain", ["not_sent"]), ("partial", ["applied", "uncertain"])],
)
async def test_legacy_unknown_is_history_not_an_endless_recheck(box, monkeypatch, status, results):
    from suibili.web import review

    async def unexpected(*args, **kwargs):
        pytest.fail("No platform reader or writer for a receipt without a journal")

    monkeypatch.setattr(review, "local_reviewer", unexpected)
    old = dict(id="9" * 32, status=status, results=results)
    box.path.parent.mkdir()
    Store._seal(box.path, json.dumps([old]).encode())
    service = review.Reviews(box.home)

    async def call(op, **data):
        return await service.dispatch("review." + op, data, box.space, "browser")

    [record] = (await call("list"))["items"]
    assert record["items"] == [] and record["created_at"] == 0
    assert record["reconciliation"] == "unavailable"
    for op in ("open", "reconcile"):
        result = await call(op, id=old["id"])
        assert result["status"] == status and result["results"] == results
        assert result["reconciliation"] == "unavailable"
    assert not box.unresolved(old["id"]) and not box.pending(old["id"])
    assert (await call("list"))["items"] == [record]
    pending = box.submit([request()])["id"]
    await call("clear")
    assert [p["id"] for p in (await call("list"))["items"]] == [pending]
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await call("reconcile", id=old["id"])
    rows = json.loads(Store._unseal(box.path))
    assert any(row["id"] == old["id"] and row["status"] == "cleared" for row in rows)
    await service.close()


def test_interrupted_legacy_writer_with_details_has_no_execution_journal(box, monkeypatch):
    now = 2_000_000
    monkeypatch.setattr("suibili.favorite_drafts.time", lambda: now)
    key = box.submit([request()])["id"]
    legacy = dict(box.pending(key), status="running", deadline=now + 1, results=["uncertain"])
    Store._seal(box.path, json.dumps([legacy]).encode())
    box.clear_history()
    assert box.status(key)["status"] == "running"
    now += 2
    for _ in range(2):  # first recovery, then a read of the archived copy
        [record] = box.list_records()
        assert record["items"] and record["status"] == "uncertain"
        assert record["reconciliation"] == "unavailable"
    now += 30 * 86400 - 1
    assert box.list_records()
    now += 1
    assert not box.list_records() and not box.pending()


def test_legacy_records_do_not_inherit_a_client_or_fabricate_missing_history(box, origin):
    old = dict(id="9" * 32, status="expired", error="EXPIRED", results=["not_sent"])
    box.path.parent.mkdir()
    Store._seal(box.path, json.dumps([old]).encode())
    [record] = box.list_records()
    assert record["items"] == [] and record["created_at"] == 0
    assert box.status(old["id"]) == old
    with diagnostics.mcp_call(), pytest.raises(SuiError, match="INVALID_REQUEST"):
        box.status(old["id"])


async def test_same_account_new_session_invalidates_old_confirmation(catalog):
    view = await catalog.reviewer(rename(44))
    await view.open()
    catalog.session_id = "new-session"
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await view.execute([0])
    assert view.inbox.status(view.request_id)["status"] == "pending"
    assert not catalog.posts


async def test_invalidated_selection_inside_confirmation_cannot_be_accepted(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    view.confirm = lambda rows: not view.save_selection([])
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await view.execute([0])
    assert box.status(key)["status"] == "pending" and not fake.posts


async def test_web_handoff_only_returns_plain_running_url(monkeypatch, origin):
    import sys
    from types import SimpleNamespace

    url = "http://127.0.0.1:18765/"
    monkeypatch.setattr(desktop, "request_review", lambda *_: "web")
    monkeypatch.setitem(sys.modules, "suibili.web.host", SimpleNamespace(running_url=lambda _: url))
    with diagnostics.mcp_call():
        reply = await favorites.propose([request()])
        assert reply["window"] == "web" and reply["review_url"] == url
        assert reply["id"] not in reply["review_url"]


async def test_only_preflight_zero_send_timeout_may_return_to_pending(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    read = fake.get

    async def timeout(*_, **kw):
        raise SuiError("NETWORK_TIMEOUT")

    fake.get = timeout
    result = await view.execute([0])
    assert result["status"] == "pending" and result["results"] == ["not_sent"]
    assert not view.checked and not fake.posts
    fake.get = read
    assert (await view.open())["id"] == key
    fake.uncertain = True
    assert (await view.execute([0]))["status"] == "uncertain"
    assert len(fake.posts) == 1 and not box.pending(key)


def test_storage_never_accepts_a_different_object_or_destructive_upgrade(box):
    key = box.submit([request()])["id"]
    original = box.pending(key)
    for value in (
        [request("remove")],
        [request(source=22, target=33)],
        [request(), request("copy", target=33)],
    ):
        with pytest.raises(SuiError):
            box.save(original, {}, changes=[row.model_dump() for row in value])
        assert box.pending(key) == original


async def test_lost_acceptance_notification_held_lease_does_not_cancel_write(box):
    active = []
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()

    @contextmanager
    def lease(space):
        with fake.lease(space) as handles:
            active.append(space)
            try:
                yield handles
            finally:
                active.pop()

    view.lease = lease

    def disconnect(receipt):
        assert active == [box.space] and receipt["status"] == "running"
        raise ConnectionError

    with pytest.raises(ConnectionError):
        await view.execute([0], accepted=disconnect)
    assert not active and box.status(key)["status"] == "applied" and len(fake.posts) == 1


def test_unreadable_archive_does_not_destroy_receipt_on_clear(box, monkeypatch):
    key = box.submit([request()])["id"]
    box.advance(box.pending(key), "pending", "rejected")
    read = Store._unseal

    def broken(path):
        if path == box.history_path:
            raise SuiError("STORE_ERROR")
        return read(path)

    with monkeypatch.context() as m:
        m.setattr(Store, "_unseal", broken)
        with pytest.raises(SuiError, match="STORE_ERROR"):
            box.clear_history()
    assert box.status(key)["status"] == "rejected"
    assert box.list_records()[0]["items"][0]["bvid"] == request().bvid


async def test_only_confirmed_rows_affect_recovered_final_status(box):
    fake = Fake()
    key, view = setup_review(
        box,
        fake,
        [request(), request("copy", bvid="BVabcdefghij", source=22, target=11)],
    )
    state = await view.open()
    assert state["rows"][1]["stale"]

    async def crash(*args, **kwargs):
        fake.ids = {22}
        raise asyncio.CancelledError

    fake.post = crash
    with pytest.raises(asyncio.CancelledError):
        await view.execute([0])
    verified = await view.reconcile(key)
    assert verified["results"] == ["applied", "stale"] and verified["status"] == "applied"


async def test_terminal_retention_starts_on_completion_and_ambiguous_items_survive_clear(
    box, monkeypatch
):
    now = [100]
    monkeypatch.setattr("suibili.favorite_drafts.time", lambda: now[0])
    fake = Fake()
    key, view = setup_review(box, fake)
    now[0] += 31 * 86400
    await view.open()
    fake.uncertain = True
    assert (await view.execute([0]))["status"] == "uncertain"
    now[0] += 31 * 86400
    box.clear_history()
    fake.ids = {22}
    assert (await view.reconcile(key))["status"] == "applied"
    now[0] += 30 * 86400 - 1
    assert box.list_records()[0]["items"][0]["title"] == "实际标题"
    now[0] += 1
    assert not box.list_records() and len(fake.posts) == 1


async def test_public_edit_visible_without_private_grant(box, origin):
    fake = Destinations()
    with diagnostics.mcp_call():
        key = box.submit([request()])["id"]
    view = Reviewer(box, fake, fake.lease, request_id=key, confirm=lambda _: True)
    await view.open()
    await view.revise([0], target=44)
    await view.execute([0])
    with diagnostics.mcp_call():
        assert "target" not in box.status(key)["items"][0]
        assert box.status(key, visible={44})["items"] == [
            dict(action="move", result="applied", verified=True, target=44)
        ]


@pytest.mark.parametrize("missing", ["favorites", "favorite_proposals"])
def test_current_call_still_requires_both_grants_for_original_actor(
    box, origin, monkeypatch, missing
):
    _, grants = origin
    # A fresh call after revocation has a valid generation, not the missing grant.
    monkeypatch.setattr(mcp_access, "recheck", lambda: None)
    with diagnostics.mcp_call():
        key = box.submit([request()])["id"]
        grants.remove(missing)
        for candidate in (key, "b" * 32):
            with pytest.raises(SuiError, match="ACCESS_DENIED"):
                box.status(candidate)
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            box.submit([request()])
    assert len(box.list_records()) == 1
