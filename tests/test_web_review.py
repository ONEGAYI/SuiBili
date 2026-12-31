"""Both approval bridges use frozen, account-bound snapshots. No host or live session."""

import asyncio
import sys
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from suibili import diagnostics
from suibili.auth.storage import Store
from suibili.contracts import SuiError
from suibili.desktop import approval
from suibili.favorite_drafts import Change, Inbox
from suibili.favorite_folders import CheckedFolder, Folder, FolderChange, Member
from suibili.favorites import Checked, Reviewer

PLAN = "1" * 32
SPACE = "account-" + "a" * 32
DEVICE = "a" * 64
OTHER = "b" * 64
LOW = 2**53
HIGH = LOW + 1


def membership(action, target, aid=8):
    change = Change(
        action=action, source=11, target=target, bvid=f"BV{aid:010d}", reason="保留课程"
    )
    return Checked(
        change,
        aid,
        "第一讲",
        "老师",
        {11: ("课程", 3, True), target: ("资料", 2, False)},
        None,
        duration=137,
    )


def deletion(fid, title, attr, n):
    members = tuple(
        Member(2, i, f"BV{i:010d}", f"第 {i} 讲", "老师", False, False, None, 61)
        for i in range(1, n + 1)
    )
    return CheckedFolder(
        FolderChange(action="delete_folder", source=fid, reason="归并旧夹"),
        Folder(title, attr, n),
        members,
    )


class Queue:
    """Small in-memory stand-in for the engine's persisted revision / journal."""

    def __init__(self, home):
        self.home, self.space = home, SPACE
        self.original = self.rows = (
            membership("move", 22),
            membership("copy", 23),
            deletion(11, "课程", 3, 19),
            deletion(33, "摄影", 2, 0),
        )
        self.revision, self.selected, self.state = 0, [], "pending"
        self.posts, self.clears, self.checks = [], 0, []
        self.entered, self.acknowledge, self.release = Event(), Event(), Event()
        self.acknowledge.set()
        self.release.set()
        self.changed_at_confirm = False
        self.preflight_error = False
        self.expected_target = 24

    def status(self, key):
        if key != PLAN:
            raise SuiError("INVALID_REQUEST")
        row = dict(id=key, status=self.state, results=["not_sent"] * len(self.rows))
        if self.state == "pending" and self.preflight_error:
            row["error"] = "RATE_LIMITED"
        if self.state == "applied":
            row["results"] = [
                "applied" if i in self.selected else "skipped" for i in range(len(self.rows))
            ]
            row["items"] = [
                {"target": self.rows[i].change.model_dump().get("target")} for i in self.selected
            ]
        return row

    def list_records(self):
        items = [
            {**item.change.model_dump(), "original": self.original[i].change.model_dump()}
            for i, item in enumerate(self.rows)
        ]
        return [{**self.status(PLAN), "items": items}]

    def adjacent_folders(self):
        self.original = self.rows = (membership("move", LOW),)
        self.expected_target = HIGH

    def clear_history(self):
        self.clears += 1

    async def get(self, endpoint, **kw):
        assert endpoint == "folders" and kw == {"up_mid": 42}
        if self.expected_target == HIGH:
            return {"list": [dict(id=fid, mid=42, title="同名", attr=2) for fid in (LOW, HIGH)]}
        return {
            "list": [
                dict(id=11, mid=42, title="课程", attr=3),
                dict(id=22, mid=42, title="资料", attr=2),
                dict(id=23, mid=42, title="第二夹", attr=2),
                dict(id=24, mid=42, title="私密学习", attr=3),
                dict(id=25, mid=42, title="未知", attr=None),
                dict(id=26, mid=66, title="他人", attr=2),
                dict(id=33, mid=42, title="摄影", attr=2),
            ]
        }


class Checker:
    def __init__(self, queue, confirm=None):
        self.inbox = self.api = queue
        self.mid, self.confirm, self.request_id = 42, confirm, PLAN
        self.plan, self.checked, self.cancelled = None, (), False

    async def open(self):
        q = self.inbox
        if q.state != "pending":
            return {"status": "empty"}
        self.checked = q.rows
        self.plan = {"id": PLAN, "revision": q.revision}
        return dict(
            **self.plan,
            enabled=False,
            interactive=True,
            selected=list(q.selected),
            status="pending",
            rows=[
                {**item.display(), "original": q.original[i].change.model_dump()}
                for i, item in enumerate(self.checked)
            ],
        )

    def current(self):
        if self.inbox.state != "pending" or self.inbox.revision != self.plan["revision"]:
            raise SuiError("SESSION_BUSY")

    def save_selection(self, chosen):
        self.current()
        if self.inbox.selected != sorted(chosen):
            self.inbox.selected = sorted(chosen)
            self.inbox.revision += 1
            self.plan["revision"] = self.inbox.revision
        return self.inbox.selected

    async def revise(self, indices, *, action=None, target=None):
        self.current()
        assert indices == [0] and action == "copy"
        assert type(target) is int and target == self.inbox.expected_target
        self.inbox.rows = (membership(action, target), *self.checked[1:])
        self.inbox.revision += 1
        return await self.open()

    def reject(self):
        self.current()
        self.inbox.state = "rejected"
        return self.inbox.status(PLAN)

    async def execute(self, chosen, *, accepted=None):
        self.current()
        q = self.inbox
        items = [self.checked[i] for i in chosen]
        if q.changed_at_confirm:
            items[0] = replace(items[0], title="已换项")
        if self.confirm(items) is not True:
            return q.status(PLAN)
        q.state = "running"
        q.entered.set()
        assert q.acknowledge.wait(3)
        if accepted:
            accepted(q.status(PLAN))
        assert q.release.wait(3)
        assert not self.cancelled
        if q.preflight_error:
            q.state = "pending"
            self.checked = ()
        else:
            q.posts.append(chosen)
            q.state = "applied"
        return q.status(PLAN)

    async def reconcile(self, key):
        assert self.confirm is None
        self.inbox.checks.append(key)
        return self.inbox.status(key)

    def cancel(self):
        self.cancelled = True


@pytest.fixture
async def desk(tmp_path, monkeypatch):
    from suibili.web import review

    queue = Queue(tmp_path)

    async def factory(enabled, confirm, *, request_id=None):
        assert not enabled and request_id in (PLAN, None)
        return Checker(queue, confirm)

    def inbox(home, space):
        assert home == tmp_path and space == SPACE
        return queue

    monkeypatch.setattr(review, "local_reviewer", factory)
    monkeypatch.setattr(review, "Inbox", inbox)
    service = review.Reviews(tmp_path)

    async def call(op, rid=None, *, device=DEVICE, space=SPACE, **data):
        if rid:
            data["review_id"] = rid
        return await service.dispatch("review." + op, data, space, device)

    try:
        yield SimpleNamespace(queue=queue, call=call, service=service)
    finally:
        queue.acknowledge.set()
        queue.release.set()
        await service.close()


async def test_review_is_bound_to_account_browser_generation_and_window(desk):
    call = desk.call
    state = await call("open", id=PLAN)
    rid = state["review_id"]
    assert (await call("status", rid))["status"] == "pending"
    assert state["selected"] == [] and state["rows"][0]["time"] == "02:17"
    assert state["targets"] == [
        {"id": "22", "title": "资料", "visibility": "公开"},
        {"id": "23", "title": "第二夹", "visibility": "公开"},
        {"id": "24", "title": "私密学习", "visibility": "私密"},
    ]
    assert state["rows"][0]["bvid"] == state["rows"][1]["bvid"]
    rid = (await call("select", rid, indices=[0], serial=1))["review_id"]
    for opts in ({"device": OTHER}, {"space": "account-" + "b" * 32}):
        for op in ("decline", "status", "execute"):
            extra = {"indices": [0], "confirmed_deletions": []} if op == "execute" else {}
            with pytest.raises(SuiError, match="ACCESS_DENIED"):
                await call(op, rid, **opts, **extra)
    with diagnostics.mcp_call(), pytest.raises(SuiError, match="ACCESS_DENIED"):
        await call("list")
    with pytest.raises(SuiError):
        await call("open", id="")
    with pytest.raises(SuiError):
        await call("open", id=PLAN, enabled=True)
    with pytest.raises(SuiError):
        await call("decline", rid, id=PLAN)
    assert desk.queue.state == "pending"
    assert (await call("decline", rid))["status"] == "rejected"
    assert (await call("open", id=PLAN))["status"] == "rejected"


async def test_native_and_web_use_the_same_durable_revision(tmp_path, monkeypatch):
    """Real reviewer and queue, with synthetic catalog and test-only storage."""
    from suibili.web import review

    monkeypatch.setattr(Store, "_seal", staticmethod(lambda path, raw: path.write_bytes(raw)))
    monkeypatch.setattr(Store, "_unseal", staticmethod(lambda path: path.read_bytes()))
    box = Inbox(tmp_path, SPACE)
    key = box.submit([deletion(33, "摄影", 2, 0).change])["id"]

    async def get(endpoint, **kw):
        if endpoint == "profile":
            return {"mid": 42, "isLogin": True}
        assert endpoint == "folders" and kw == {"up_mid": 42}
        return {"list": [dict(id=33, mid=42, title="摄影", attr=2, media_count=0)]}

    async def factory(enabled, confirm, *, request_id):
        return Reviewer(
            Inbox(tmp_path, SPACE),
            SimpleNamespace(pool=nullcontext, get=get),
            lease=lambda *_: pytest.fail("No execution was approved"),
            enabled=enabled,
            confirm=confirm,
            request_id=request_id,
        )

    monkeypatch.setattr(review, "local_reviewer", factory)
    service = review.Reviews(tmp_path)

    async def web(op, **data):
        return await service.dispatch("review." + op, data, SPACE, DEVICE)

    native = await factory(False, None, request_id=key)
    try:
        assert (await native.open())["selected"] == []
        rid = (await web("open", id=key))["review_id"]
        saved = await web("select", review_id=rid, indices=[0], serial=1)
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            native.reject()
        assert (await native.open())["selected"] == [0]
        native.save_selection([])
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await web("decline", review_id=saved["review_id"])
        assert box.status(key)["status"] == "pending"
        current = await web("open", id=key)
        assert current["selected"] == []
        assert (await web("decline", review_id=current["review_id"]))["status"] == "rejected"
    finally:
        await service.close()


async def test_web_preserves_adjacent_folder_ids_in_draft_history_and_receipt(desk):
    desk.queue.adjacent_folders()
    state = await desk.call("open", id=PLAN)
    rid = state["review_id"]
    assert [t["id"] for t in state["targets"]] == [str(LOW), str(HIGH)]
    for target in ["0" + str(HIGH), "+" + str(HIGH), str(HIGH) + " ", str(2**63), True]:
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await desk.call("revise", rid, indices=[0], action="copy", target=target)
    result = await desk.call("revise", rid, indices=[0], action="copy", target=str(HIGH))
    row = result["rows"][0]
    assert row["original"]["target"] == str(LOW) and row["original"]["source"] == "11"
    assert row["target"]["id"] == str(HIGH)
    assert desk.queue.rows[0].change.target == HIGH
    assert desk.queue.original[0].change.target == LOW
    detail = (await desk.call("list"))["items"][0]["items"][0]
    assert detail["source"] == "11" and detail["target"] == str(HIGH)
    assert detail["original"]["target"] == str(LOW)
    desk.queue.state, desk.queue.selected = "applied", [0]
    receipt = await desk.call("status", result["review_id"])
    assert receipt["items"] == [{"target": str(HIGH)}]


async def test_least_recent_and_abandoned_reviews_are_retired_without_rejection(desk, monkeypatch):
    from suibili.web import review

    monkeypatch.setattr(review, "_MAX_WINDOWS", 2)
    clock = [1]
    monkeypatch.setattr(review, "monotonic", lambda: clock[0])
    first = (await desk.call("open", id=PLAN))["review_id"]
    clock[0] += 1
    second = (await desk.call("open", id=PLAN))["review_id"]
    clock[0] += 1
    await desk.call("open", id=PLAN)
    with pytest.raises(SuiError):
        await desk.call("decline", first)
    assert (await desk.call("status", second))["status"] == "pending"
    clock[0] += review._IDLE_SECONDS + 1
    with pytest.raises(SuiError):
        await desk.call("decline", second)
    assert desk.queue.state == "pending"


async def test_snapshot_contents_cannot_change_full_delete_scope_or_inject_covers(desk):
    call = desk.call
    rid = (await call("open", id=PLAN))["review_id"]
    page = await call("contents", rid, index=2, page=1, query="")
    assert page["total"] == 19 and page["pages"] == 2
    assert len(page["items"]) == 7 and page["items"][0]["time"] == "01:01"
    filtered = await call("contents", rid, index=2, page=0, query=" 第 15 讲 ")
    assert filtered["total"] == 1 and filtered["items"][0]["id"] == "2:15"
    assert await call("covers", rid, ids=["2:15", "https://example.invalid"]) == {
        "images": {"2:15": None}
    }
    for index in [True, 0, 20]:
        with pytest.raises(SuiError):
            await call("contents", rid, index=index, page=0, query="")
    with pytest.raises(SuiError):
        await call("covers", rid, ids=["2:15"] * 17)
    assert desk.queue.rows[2].folder.count == 19 and not desk.queue.selected


async def test_reference_rotates_even_on_reselect_and_revise_invalidates_other_windows(desk):
    call = desk.call
    first = (await call("open", id=PLAN))["review_id"]
    other = (await call("open", id=PLAN, device=OTHER))["review_id"]
    a = await call("select", first, indices=[0], serial=2)
    assert a["ok"] and a["review_id"] != first
    assert not (await call("select", a["review_id"], indices=[], serial=1))["ok"]
    b = await call("select", a["review_id"], indices=[], serial=3)
    c = await call("select", b["review_id"], indices=[0], serial=4)
    with pytest.raises(SuiError):
        await call("execute", a["review_id"], indices=[0], confirmed_deletions=[])
    for op, opts in (
        ("select", dict(indices=[], serial=10)),
        ("revise", dict(indices=[0], action="copy", target=24)),
        ("decline", {}),
    ):
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await call(op, other, device=OTHER, **opts)
    for bad in ({"action": "remove"}, {"target": 11}, {"target": 26}, {"source": 23}):
        with pytest.raises(SuiError):
            await call("revise", c["review_id"], indices=[0], **bad)
    revised = await call("revise", c["review_id"], indices=[0], action="copy", target=24)
    assert revised["review_id"] != c["review_id"] and revised["selected"] == [0]
    assert revised["rows"][0]["action"] == "copy"
    assert revised["rows"][0]["original"]["action"] == "move"
    assert revised["rows"][1]["target"]["id"] == "23"
    with pytest.raises(SuiError):
        await call("execute", c["review_id"], indices=[0], confirmed_deletions=[])
    assert desk.queue.state == "pending" and not desk.queue.posts


async def test_execute_requires_saved_exact_selection_and_individual_deletions(desk):
    call = desk.call
    rid = (await call("open", id=PLAN))["review_id"]
    selected = [0, 2, 3]
    with pytest.raises(SuiError):
        await call("execute", rid, indices=selected, confirmed_deletions=[2, 3])
    rid = (await call("select", rid, indices=selected, serial=1))["review_id"]
    for bad in ([], [2], [2, 2, 3], [0, 2, 3], [False, 2, 3], [2, 3.0]):
        with pytest.raises(SuiError):
            await call("execute", rid, indices=selected, confirmed_deletions=bad)
    with pytest.raises(SuiError):
        await call("execute", rid, indices=[False, 2, 3], confirmed_deletions=[2, 3])
    assert not desk.queue.posts
    result = await call("execute", rid, indices=[3, 0, 2], confirmed_deletions=[3, 2])
    assert result["status"] == "running"
    await desk.service.close()
    assert desk.queue.posts == [selected]


async def test_confirmation_bound_to_checked_identity(desk):
    call = desk.call
    rid = (await call("open", id=PLAN))["review_id"]
    rid = (await call("select", rid, indices=[0], serial=1))["review_id"]
    desk.queue.changed_at_confirm = True
    result = await call("execute", rid, indices=[0], confirmed_deletions=[])
    assert result["status"] == "blocked"
    assert not desk.queue.posts and desk.queue.state == "pending"


async def test_undelivered_confirmation_can_only_be_recovered_by_reviewing_original(desk):
    call = desk.call
    rid = (await call("open", id=PLAN))["review_id"]
    saved = (await call("select", rid, indices=[0], serial=1))["review_id"]
    # The browser's execute request never arrived. Only look up the durable record.
    assert await call("status", saved) == {
        "id": PLAN,
        "status": "pending",
        "results": ["not_sent"] * len(desk.queue.rows),
    }
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await call("status", rid)
    reopened = await call("open", id=PLAN)
    assert reopened["id"] == PLAN and reopened["review_id"] != saved
    assert reopened["selected"] == [0] and reopened["rows"]
    assert not desk.queue.entered.is_set() and not desk.queue.posts


async def test_disconnect_between_acceptance_and_receipt_cannot_cancel_job(desk):
    call = desk.call
    desk.queue.acknowledge.clear()
    rid = (await call("open", id=PLAN))["review_id"]
    rid = (await call("select", rid, indices=[0], serial=1))["review_id"]
    client = asyncio.create_task(call("execute", rid, indices=[0], confirmed_deletions=[]))
    assert await asyncio.to_thread(desk.queue.entered.wait, 1)
    client.cancel()
    with pytest.raises(asyncio.CancelledError):
        await client
    assert (await call("status", rid))["status"] == "running"
    desk.queue.acknowledge.set()
    await desk.service.close()
    assert desk.queue.posts == [[0]] and desk.queue.state == "applied"


async def test_two_browsers_cannot_both_claim_one_saved_decision(desk):
    desk.queue.selected = [0]
    call = desk.call
    first = (await call("open", id=PLAN))["review_id"]
    second = (await call("open", id=PLAN, device=OTHER))["review_id"]
    revised = await call("revise", first, indices=[0], action="copy", target=24)
    opts = dict(indices=[0], confirmed_deletions=[])
    stale = await call("execute", second, device=OTHER, **opts)
    assert stale["status"] == "blocked" and stale["code"] == "SESSION_BUSY"
    assert desk.queue.state == "pending" and not desk.queue.posts
    assert (await call("execute", revised["review_id"], **opts))["status"] == "running"
    await desk.service.close()
    assert desk.queue.posts == [[0]]


async def test_accepted_job_outlives_request_keeps_receipts_readable_and_cannot_replay(desk):
    call = desk.call
    desk.queue.release.clear()
    rid = (await call("open", id=PLAN))["review_id"]
    rid = (await call("select", rid, indices=[0], serial=1))["review_id"]
    opts = dict(indices=[0], confirmed_deletions=[])
    job = asyncio.create_task(call("execute", rid, **opts))
    async with asyncio.timeout(1.5):
        assert (await job)["status"] == "running"
        assert (await call("status", rid))["status"] == "running"
        assert (await call("list"))["items"][0]["status"] == "running"
        again = await call("open", id=PLAN, device=OTHER)
        assert again["status"] == "running" and again["review_id"] != rid
        with pytest.raises(SuiError):
            await call("execute", rid, **opts)
        with pytest.raises(SuiError):
            await call("execute", again["review_id"], device=OTHER, **opts)
        desk.queue.release.set()
        while (receipt := await call("status", again["review_id"], device=OTHER))[
            "status"
        ] == "running":
            await asyncio.sleep(0.01)
    assert receipt["status"] == "applied" and receipt["results"][0] == "applied"
    assert desk.queue.posts == [[0]]


async def test_preflight_error_demands_fresh_review_not_automatic_execution(desk):
    call = desk.call
    rid = (await call("open", id=PLAN))["review_id"]
    rid = (await call("select", rid, indices=[0], serial=1))["review_id"]
    desk.queue.preflight_error = True
    assert (await call("execute", rid, indices=[0], confirmed_deletions=[]))["status"] == "running"
    async with asyncio.timeout(1):
        while (result := await call("status", rid))["status"] == "running":
            await asyncio.sleep(0.01)
    assert result["status"] == "blocked" and result["canReload"]
    assert result["code"] == "RATE_LIMITED" and "error" not in result
    with pytest.raises(SuiError):
        await call("execute", rid, indices=[0], confirmed_deletions=[])
    assert not desk.queue.posts


async def test_history_clear_and_read_only_reconciliation(desk):
    desk.queue.state = "uncertain"
    assert (await desk.call("reconcile", id=PLAN))["status"] == "uncertain"
    assert desk.queue.checks == [PLAN] and not desk.queue.posts
    assert await desk.call("clear") == {"ok": True}
    assert desk.queue.clears == 1


def test_account_change_retires_native_review_and_blocks_cached_data(tmp_path, monkeypatch):
    dismissed = Event()
    valid = Event()
    valid.set()
    bridge = {}

    class Closing:
        def __iadd__(self, callback):
            self.close = callback
            return self

    def destroy():
        if closing.close():
            dismissed.set()

    def verify():
        if not valid.is_set():
            raise SuiError("SESSION_BUSY")

    closing = Closing()
    win = SimpleNamespace(
        events=SimpleNamespace(closing=closing),
        destroy=destroy,
        expose=lambda *fns: bridge.update({fn.__name__: fn for fn in fns}),
    )
    monkeypatch.setattr(approval, "shell", lambda *_: win)
    checker = Checker(Queue(tmp_path))
    checker.guard = verify
    approval.approval_window(checker, request_id=PLAN)
    assert bridge["proposal"]()["status"] == "pending"
    assert bridge["folder_contents"](2, 0, "")["total"] == 19
    valid.clear()
    with pytest.raises(ValueError):
        bridge["folder_contents"](2, 0, "")
    assert not bridge["save_selection"]([0], 1)
    assert dismissed.wait(3) and checker.cancelled
    assert not bridge["covers"]([])
    assert not checker.inbox.posts


def test_windows_every_deletion_has_its_own_default_no_dialog(monkeypatch):
    prompts = []
    flags = SimpleNamespace(MB_YESNO=4, MB_ICONWARNING=48, MB_DEFBUTTON2=256, IDYES=6)

    def dialog(hwnd, text, title, mask):
        assert hwnd == 123 and mask & flags.MB_DEFBUTTON2
        prompts.append(text)
        return flags.IDYES if len(prompts) < 3 else 7

    monkeypatch.setitem(sys.modules, "win32con", flags)
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(MessageBox=dialog))
    window = SimpleNamespace(native=SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 123)))
    assert not approval.native_confirmation(window, Queue(None).rows)
    assert len(prompts) == 3
    assert "移动 1 条" in prompts[0] and "复制 1 条" in prompts[0]
    assert "资料" in prompts[0] and "22" in prompts[0] and "23" in prompts[0]
    assert all(label in prompts[1] for label in ["课程", "11", "私密", "剩余 18 条", "视频作品"])
    assert all(label in prompts[2] for label in ["摄影", "33", "公开", "剩余 0 条"])
    assert "摄影" not in prompts[1] and "课程" not in prompts[2]


@pytest.fixture
def desktop_bridge(monkeypatch):
    class Closing:
        def __iadd__(self, callback):
            self.close = callback
            return self

    bridge = {}
    win = SimpleNamespace(
        events=SimpleNamespace(closing=Closing()),
        expose=lambda *fns: bridge.update({fn.__name__: fn for fn in fns}),
    )
    monkeypatch.setattr(approval, "shell", lambda *_: win)
    return win, bridge


def test_windows_bridge_preserves_adjacent_folder_ids(tmp_path, desktop_bridge):
    win, bridge = desktop_bridge
    queue = Queue(tmp_path)
    queue.adjacent_folders()
    checker = Checker(queue, lambda items: items[0].change.target == HIGH)
    approval.approval_window(checker, request_id=PLAN)
    assert bridge["proposal"]()["rows"][0]["original"]["target"] == str(LOW)
    revised = bridge["revise"]([0], "copy", str(HIGH))
    assert revised["rows"][0]["target"]["id"] == str(HIGH)
    assert bridge["save_selection"]([0], 1)
    receipt = bridge["execute"]([0])
    assert receipt["status"] == "applied" and receipt["items"][0]["target"] == str(HIGH)
    assert win.events.closing.close()


def test_windows_bridge_rechecks_edits_and_readonly_cannot_gain_write(tmp_path, desktop_bridge):
    win, bridge = desktop_bridge
    queue = Queue(tmp_path)
    approval.approval_window(Checker(queue))
    assert "execute" not in bridge and "revise" not in bridge
    win.events.closing.close()
    events = []

    def decline_native(items):
        assert not win.events.closing.close()
        assert not checker.cancelled
        events.append(items)
        return False

    checker = Checker(queue, decline_native)
    approval.approval_window(checker, request_id=PLAN)
    assert bridge["proposal"]()["targets"][2]["visibility"] == "私密"
    assert bridge["save_selection"]([0], 2)
    assert not bridge["save_selection"]([1], 1)
    assert bridge["revise"]([0], "copy", 24)["rows"][0]["action"] == "copy"
    assert bridge["execute"]([0])["status"] == "pending"
    assert events[0][0].change.target == 24 and not queue.posts
    failed = bridge["revise"]([0], "move", 26)
    assert failed["code"] == "INVALID_REQUEST" and failed["canReload"]
    assert bridge["execute"]([0])["status"] == "blocked"
    assert len(events) == 1 and not queue.posts
    assert win.events.closing.close()
    assert bridge["execute"]([0])["status"] == "blocked"
