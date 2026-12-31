"""Exercise the real policy, queue, owner review and MCP delivery on a synthetic account."""

import asyncio
from unittest.mock import Mock

import httpx
import pytest
from test_management_flow import BV, Catalog
from test_mcp_policy import ACCOUNT, FAV, PRIVATE, PROPOSE, call, enroll, login, web

from suibili import access_policy, desktop, favorites
from suibili.favorite_drafts import Inbox
from suibili.network import Network

SUGGESTION = dict(action="move", bvid=BV, source=11, target=22, reason="学习")
ACTUAL = dict(action="copy", verified=True, result="applied")


class Platform(Catalog):
    def __init__(self):
        super().__init__()
        self.attr = 8
        self.owner = None
        self.reads = []
        self.problem = None
        self.window = Mock(return_value="requested")
        self.started = asyncio.Event()
        self.resume = asyncio.Event()

    async def respond(self, request):
        if request.method == "GET":
            self.reads.append(request.url.path.rsplit("/", 1)[-1])
        if self.problem == "rate":
            return httpx.Response(429)
        if self.problem == "rate_after_first" and request.method == "POST" and self.writes:
            return httpx.Response(429)
        if self.problem == "stalled":
            self.started.set()
            await self.resume.wait()
        if request.url.path.endswith("/resource/ids"):
            present = int(request.url.params["media_id"]) in self.in_folders
            ids = [dict(type=2, id=101, bvid=BV)] if present else []
            return httpx.Response(200, json={"code": 0, "data": ids})
        response = self(request)
        if not request.url.path.endswith("/created/list-all"):
            return response
        body = response.json()
        rows = body["data"]["list"]
        destination = rows[-1]
        assert destination["id"] == 33
        destination["attr"] = self.attr
        if self.owner:
            destination["mid"] = self.owner
        if self.problem == "duplicate":
            rows.append(destination.copy())
        if self.problem == "missing":
            rows.pop()
        return httpx.Response(200, json=body)


@pytest.fixture
def platform(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    for name in ("CLIENT", "NAME", "LIMIT", "ACCESS"):
        monkeypatch.delenv("SUIBILI_MCP_" + name, raising=False)
    login(tmp_path)
    fixture = Platform()
    init = Network.__init__
    monkeypatch.setattr(
        Network,
        "__init__",
        lambda self, **kw: init(self, transport=httpx.MockTransport(fixture.respond)),
    )
    monkeypatch.setattr(desktop, "request_review", fixture.window)
    return fixture


async def approved(platform):
    service, cid = await enroll(FAV, PROPOSE)
    listing = await call(service, "list", source=FAV)
    assert [item["media_id"] for item in listing["items"]] == [11, 22, 33]
    plan = await call(service, "fav_propose", changes=[SUGGESTION], open_review=False)
    key = plan["id"]
    review = await favorites.local_reviewer(False, lambda items: True, request_id=key)
    await review.open()
    await review.revise([0], action="copy", target=33)
    assert (await review.execute([0]))["status"] == "applied"
    platform.reads.clear()
    return service, cid, key


@pytest.mark.parametrize("tool", ["fav_open", "fav_status"])
@pytest.mark.parametrize("change", ["private", "unknown", "owner", "duplicate", "missing"])
async def test_receipt_current_visibility_beats_commit_snapshot_and_warm_list(
    platform, tmp_path, tool, change
):
    service, _, key = await approved(platform)
    if change == "private":
        platform.attr = 9
    elif change == "unknown":
        platform.attr = None
    elif change == "owner":
        platform.owner = 501
    else:
        platform.problem = change
    reply = await call(service, tool, plan_id=key)
    assert reply["status"] == "applied" and reply["items"] == [ACTUAL]
    assert "本人可见的去向" not in str(reply)
    assert platform.reads == ["nav", "list-all"] and not platform.window.called
    assert platform.writes == [33]
    assert Inbox(tmp_path, ACCOUNT).list_records()[0]["items"][0]["target"] == 33


async def test_each_explicit_delivery_intersects_fresh_scope_and_updates_browse_cache(platform):
    service, cid, key = await approved(platform)
    receipt = await call(service, "fav_status", plan_id=key)
    assert receipt["items"] == [dict(ACTUAL, target=33)]
    platform.attr = 9
    assert (await call(service, "fav_open", plan_id=key))["items"] == [ACTUAL]
    assert platform.reads == ["nav", "list-all"] * 2
    denied = await call(service, "list", source=FAV, target=33)
    assert denied["error"] == "ACCESS_DENIED" and "list" not in platform.reads
    await web("update", id=cid, grants=[FAV, PRIVATE, PROPOSE])
    assert (await call(service, "fav_status", plan_id=key))["items"] == [dict(ACTUAL, target=33)]
    platform.attr = None
    assert (await call(service, "fav_status", plan_id=key))["items"] == [ACTUAL]
    assert platform.writes == [33]


async def test_receipt_verification_limited_or_stalled_keeps_actual_result(platform):
    service, _, key = await approved(platform)
    platform.problem = "rate"
    result = await call(service, "fav_status", plan_id=key)
    assert result["results"] == ["applied"] and result["items"] == [ACTUAL]
    assert platform.reads == ["nav"] and result["partial_error"] == "RATE_LIMITED"
    advice = result["next_action"]
    assert "去向" in advice and "原编号" in advice and "限流解除后" in advice
    assert "写入结果尚未核实" not in advice and "next_cursor" not in advice
    platform.problem = "stalled"
    result = await asyncio.wait_for(call(service, "fav_status", plan_id=key, wait_ms=140), 1.5)
    assert result["status"] == "applied" and result["items"] == [ACTUAL]
    assert platform.writes == [33]


async def test_pending_polling_remains_local_but_final_status_declares_possible_read(platform):
    service, _ = await enroll(FAV, PROPOSE)
    attrs = {t.name: t.annotations for t in await service.list_tools()}
    mark = attrs["bili_fav_status"]
    assert mark.readOnlyHint is True and mark.openWorldHint is True
    plan = await call(service, "fav_propose", changes=[SUGGESTION], open_review=False)
    platform.reads.clear()
    pending = await call(service, "fav_status", plan_id=plan["id"], wait_ms=140)
    assert pending["status"] == "pending" and not platform.reads and not platform.window.called


@pytest.mark.parametrize("open_review", [True, False])
async def test_revocation_after_commit_before_first_delivery_never_drops_unknown_marker(
    tmp_path, platform, monkeypatch, open_review
):
    service, cid = await enroll(FAV, PROPOSE)
    submit = Inbox.submit

    def revoke_after_save(*args, **kwargs):
        plan = submit(*args, **kwargs)
        with access_policy.edit(tmp_path) as policy:
            policy.update(ACCOUNT, cid, [])
        return plan

    monkeypatch.setattr(Inbox, "submit", revoke_after_save)
    outcome = await call(service, "fav_propose", changes=[SUGGESTION], open_review=open_review)
    [saved] = Inbox(tmp_path, ACCOUNT).list_records()
    assert outcome["error"] == "ACCESS_DENIED" and saved["id"] not in str(outcome)
    assert outcome["acceptance"] == "unknown" and outcome["retry_allowed"] is False
    assert "核对" in outcome["next_action"]
    assert not platform.window.called and not platform.writes
    await web("update", id=cid, grants=[FAV, PROPOSE])
    found = await call(service, "fav_status", plan_id=saved["id"])
    assert found["status"] == "pending" and found["id"] == saved["id"]
    assert len(Inbox(tmp_path, ACCOUNT).list_records()) == 1


async def test_local_ui_failure_after_enqueue_preserves_number(tmp_path, platform):
    service, _ = await enroll(FAV, PROPOSE)
    platform.window.side_effect = OSError("fixture-path")
    reply = await call(service, "fav_propose", changes=[SUGGESTION])
    [saved] = Inbox(tmp_path, ACCOUNT).list_records()
    assert reply["id"] == saved["id"] and reply["window"] == "unavailable"
    assert "fixture-path" not in str(reply) and platform.window.call_count == 1


async def test_running_wait_remains_local_during_owner_write_lease(platform):
    service, _ = await enroll(FAV, PROPOSE)
    change = dict(SUGGESTION, action="copy")
    plan = await call(service, "fav_propose", changes=[change], open_review=False)
    view = await favorites.local_reviewer(False, lambda items: True, request_id=plan["id"])
    await view.open()
    platform.reads.clear()
    platform.problem = "stalled"
    task = asyncio.create_task(view.execute([0]))
    try:
        await asyncio.wait_for(platform.started.wait(), 1)
        status = await call(service, "fav_status", plan_id=plan["id"], wait_ms=140)
        assert status["status"] == "running" and platform.reads == ["nav"]
    finally:
        platform.problem = None
        platform.resume.set()
        assert (await task)["status"] == "applied"


async def test_partial_write_throttle_stops_before_any_directory_lookup(platform):
    service, _ = await enroll(FAV, PROPOSE)
    changes = [dict(SUGGESTION, action="copy", target=target) for target in (22, 33)]
    plan = await call(service, "fav_propose", changes=changes, open_review=False)
    view = await favorites.local_reviewer(False, lambda items: True, request_id=plan["id"])
    await view.open()
    platform.problem = "rate_after_first"
    receipt = await view.execute([0, 1])
    assert receipt["results"] == ["applied", "uncertain"] and receipt["error"] == "RATE_LIMITED"
    platform.reads.clear()
    reply = await call(service, "fav_status", plan_id=plan["id"])
    assert reply["items"][0] == ACTUAL and reply["error"] == "RATE_LIMITED"
    assert reply["results"] == ["applied", "uncertain"]
    advice = reply["next_action"]
    assert "未核实" in advice and "限流解除后" in advice and "原编号" in advice
    assert "不得重发" in advice and "重投" in advice and "next_cursor" not in advice
    assert not platform.reads and platform.writes == [22]


async def test_preflight_throttle_needs_fresh_review_not_unknown_write_recovery(platform):
    service, _ = await enroll(FAV, PROPOSE)
    plan = await call(service, "fav_propose", changes=[SUGGESTION], open_review=False)
    view = await favorites.local_reviewer(False, lambda items: True, request_id=plan["id"])
    await view.open()
    platform.problem = "rate"
    await view.execute([0])
    reply = await call(service, "fav_status", plan_id=plan["id"])
    assert reply["status"] == "pending" and reply["results"] == ["not_sent"]
    assert reply["error"] == "RATE_LIMITED" and not platform.writes
    advice = reply["next_action"]
    assert "未发送" in advice and "本人" in advice and "重新核对" in advice
    assert "限流解除后" in advice and "原编号" in advice
    assert "未核实" not in advice and "next_cursor" not in advice


@pytest.mark.parametrize(
    "tool,params",
    [
        ("list", {"source": FAV, "target": 22}),
        ("search", {"scopes": [FAV], "folder_ids": [22]}),
        ("search", {"scopes": [FAV], "folder_ids": [11, 22], "query": "没有这门课"}),
    ],
)
async def test_empty_explicit_folders_do_not_consume_cross_folder_permission_hint(
    platform, tool, params
):
    platform.attr = 9
    service, _ = await enroll(FAV)
    fixed = await call(service, tool, **params)
    assert fixed["items"] == [] and fixed["favorites_scope"] == "public_only"
    assert "hint" not in fixed
    broad = await call(service, "search", scopes=[FAV], query="没有这门课")
    assert broad["coverage"][FAV]["complete"] and not broad["items"]
    assert PRIVATE in broad["hint"]
    again = await call(service, "search", scopes=[FAV], query="没有这门课")
    assert "hint" not in again and again["favorites_scope"] == "public_only"


async def test_visibility_deadline_includes_a_concurrent_directory_refresh(platform):
    service, cid, key = await approved(platform)
    platform.problem = "stalled"
    first = asyncio.create_task(call(service, "fav_status", plan_id=key))
    try:
        await asyncio.wait_for(platform.started.wait(), 1)
        bounded = await asyncio.wait_for(call(service, "fav_status", plan_id=key, wait_ms=100), 1)
        assert bounded["items"] == [ACTUAL] and platform.reads == ["nav"]
        await web("update", id=cid, grants=[FAV])
    finally:
        platform.problem = None
        platform.resume.set()
        result = await first
    assert result["error"] == "ACCESS_DENIED" and key not in str(result)
