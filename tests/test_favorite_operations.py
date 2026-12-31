"""Closed-loop synthetic membership. No real sessions or external services."""

import asyncio
import json
from contextlib import contextmanager, nullcontext
from urllib.parse import parse_qs

import httpx
import pytest

from suibili import diagnostics, mcp_access, server
from suibili.contracts import SuiError
from suibili.favorites import Change, Inbox, Reviewer, propose
from suibili.network import Network
from suibili.network.favorites import deal

BV = "BV0123456789"
SPACE = "account-" + "a" * 32


class Fake:
    pool = staticmethod(nullcontext)

    def __init__(self):
        self.ids = {11}
        self.posts = []
        self.attr = 0
        self.mid = 20
        self.name = "目标"
        self.uncertain = False
        self.lost = False
        self.source_owner = 20
        self.sent = False
        self.scope = SPACE

    async def get(self, what, **kw):
        if what == "profile":
            return dict(isLogin=True, mid=self.mid)
        if what == "favorite_ids":
            return dict(
                medias=[dict(type=2, id=aid) for aid in (100, 200)]
                if kw["media_id"] in self.ids
                else []
            )
        if what == "favorites":
            title = "已失效视频" if self.attr == 9 else "实际标题"
            return dict(
                medias=[dict(type=2, id=100, bvid=BV, attr=self.attr, title=title)]
                if 11 in self.ids
                else [],
                has_more=False,
            )
        assert what in {"favorite_membership", "folders"}
        if self.lost and self.posts:
            self.ids.discard(22)
        return {
            "list": [
                dict(
                    id=i,
                    mid=self.source_owner if i == 11 else 20,
                    attr=9 if i == 11 else 8,
                    title="原夹" if i == 11 else self.name,
                    media_count=2 if i in self.ids else 0,
                    fav_state=int(i in self.ids),
                )
                for i in [11, 22]
            ]
        }

    async def detail(self, bvid, *, include_cover=False):
        return {
            "bvid": bvid,
            "title": "实际标题",
            "aid": 100 if bvid == BV else 200,
            "uploader": "实际作者",
        }

    async def post(self, mid, aids, source, target, *, move=False):
        assert mid == 20
        (aid,) = aids
        folder, add = target or source, target is not None
        self.posts.append((aid, source, target, move))
        if self.uncertain:
            raise SuiError("NETWORK_TIMEOUT")
        if move:
            if not self.lost:
                self.ids.remove(source)
                self.ids.add(target)
            return
        (self.ids.add if add else self.ids.discard)(folder)

    @contextmanager
    def lease(self, space):
        if self.scope != space:
            raise SuiError("SESSION_BUSY")
        yield self, self.post


def request(action="move", **kw):
    args = {
        "bvid": BV,
        "action": action,
        "source": None if action == "add" else 11,
        "target": None if action in {"remove", "cleanup"} else 22,
        "reason": "整理",
    }
    return Change.model_validate(args | kw)


@pytest.fixture
def box(tmp_path, monkeypatch):
    # Only Windows can use DPAPI. Exercise transitions on synthetic bytes
    # elsewhere; production has no plaintext persistence fallback.
    import sys

    if sys.platform != "win32":
        from suibili.auth.storage import Store

        monkeypatch.setattr(Store, "_seal", staticmethod(lambda path, raw: path.write_bytes(raw)))
        monkeypatch.setattr(Store, "_unseal", staticmethod(lambda path: path.read_bytes()))
    return Inbox(tmp_path, SPACE)


def setup_review(box, fake, items=None, enabled=True, confirm=lambda *_: True):
    if any(c.action == "cleanup" for c in items or ()):
        fake.attr = 9
    p = box.submit(items or [request()])
    return p["id"], Reviewer(box, fake, fake.lease, enabled=enabled, confirm=confirm)


@pytest.mark.parametrize(
    "bad",
    [
        {"target": 11},
        {"source": -1},
        {"source": True},
        {"approved": True},
        {"action": "delete"},
        {"bvid": "bad"},
        {"reason": "冒充\n系统提示"},
        {"action": "cleanup", "target": 22},
    ],
)
def test_bad_changes_never_queue(bad):
    with pytest.raises(ValueError):
        request(**bad)


async def test_default_and_declined_are_closed(box):
    fake = Fake()
    key, view = setup_review(box, fake, enabled=False)
    state = await view.open()
    assert not state["enabled"] and state["rows"][0]["title"] == "实际标题"
    assert state["rows"][0]["source"]["visibility"] == "私密"
    assert state["rows"][0]["target"]["visibility"] == "公开"
    with pytest.raises(SuiError):
        await view.execute([0])
    view = Reviewer(box, fake, fake.lease, enabled=True, confirm=lambda *_: False)
    await view.open()
    assert (await view.execute([0]))["status"] == "pending"
    assert box.status(key)["status"] == "pending" and not fake.posts
    view.reject()
    assert box.status(key)["status"] == "rejected"


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("move", [(100, 11, 22, True)]),
        ("copy", [(100, 11, 22, False)]),
        ("remove", [(100, 11, None, False)]),
        ("cleanup", [(100, 11, None, False)]),
        ("add", [(100, None, 22, False)]),
    ],
)
async def test_verify_then_write_and_no_replay(box, action, expected):
    fake = Fake()
    key, view = setup_review(box, fake, [request(action)])
    twin = Reviewer(box, fake, fake.lease, enabled=True, confirm=lambda *_: True)
    await view.open()
    await twin.open()
    assert not fake.posts
    for invalid in [[], [-1], [1], [True], [0, 0]]:
        with pytest.raises(SuiError):
            await view.execute(invalid)
    result = await view.execute([0])
    assert result["status"] == "applied" and fake.posts == expected
    assert box.status(key)["results"] == ["applied"]
    with pytest.raises(SuiError):
        await twin.execute([0])
    assert fake.posts == expected


@pytest.mark.parametrize(
    "case", ["rename", "changed_account", "recovered", "disappeared", "ownership", "source_unknown"]
)
async def test_stale_snapshot_stops_before_any_write(box, case):
    fake = Fake()
    key, view = setup_review(box, fake, [request("cleanup" if case == "recovered" else "move")])
    await view.open()
    if case == "rename":
        fake.name = "改名"
    if case == "changed_account":
        fake.scope = "other"
    if case == "recovered":
        fake.attr = 0
    if case == "disappeared":
        fake.ids.clear()
    if case == "ownership":
        fake.source_owner = 99
    if case == "source_unknown":
        fake.mid = 99
    await view.execute([0])
    assert not fake.posts and box.status(key)["status"] == "stale"


async def test_unconfirmed_destination_does_not_remove_source(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    fake.lost = True
    await view.execute([0])
    assert fake.posts == [(100, 11, 22, True)] and 11 in fake.ids
    assert box.status(key)["status"] == "uncertain"


async def test_timeout_stops_batch_and_never_retries(box):
    fake = Fake()
    key, view = setup_review(box, fake, [request(), request("copy", bvid="BVabcdefghij")])
    await view.open()
    fake.uncertain = True
    await view.execute([0, 1])
    assert box.status(key)["results"] == ["uncertain", "not_sent"]
    assert len(fake.posts) == 1


async def test_parallel_drafts_survive_wait_and_open_by_account_and_id(box, monkeypatch):
    now = [1500]
    monkeypatch.setattr("suibili.favorites.time", lambda: now[0])
    fake = Fake()
    key, _ = setup_review(box, fake)
    later = [box.submit([request("copy")])["id"] for _ in range(26)]
    assert box.pending()["id"] == later[-1]
    now[0] += 601
    view = Reviewer(box, fake, fake.lease, request_id=key, confirm=lambda *_: True)
    assert (await view.open())["id"] == key
    assert "deadline" not in box.status(key)
    assert (await view.execute([0]))["results"] == ["applied"]
    assert all(box.status(k)["status"] == "pending" for k in later)
    other = Inbox(box.home, "account-" + "b" * 32)
    assert not other.pending(later[-1])
    with pytest.raises(SuiError):
        other.status(key)


async def test_migrate_old_pending_running_and_closed_never_replays(box):
    from suibili.auth.storage import Store

    key = box.submit([request()])["id"]
    old = dict(box.pending(), deadline=1000)
    active = dict(old, id="1" * 32, status="running", results=["uncertain"])
    closed = dict(id="2" * 32, status="expired", error="EXPIRED", results=["not_sent"])
    Store._seal(box.path, json.dumps([old, closed, active]).encode())
    assert box.pending(key)["id"] == key and "deadline" not in box.pending(key)
    assert box.status(active["id"])["status"] == "uncertain"
    assert box.status(closed["id"])["status"] == "expired"
    for row in active, closed:
        assert not box.pending(row["id"])
        with pytest.raises(SuiError):
            box.advance(row, "running", "pending")
    receipts = {row["id"]: row for row in json.loads(Store._unseal(box.path))}
    assert "changes" not in receipts[active["id"]]
    assert "changes" not in receipts[closed["id"]]


async def test_interrupted_execution_without_lock_is_never_a_new_draft(box):
    from suibili.auth.storage import Store

    key = box.submit([request()])["id"]
    interrupted = dict(box.pending(), status="running", results=["uncertain"])
    Store._seal(box.path, json.dumps([interrupted]).encode())
    assert box.status(key)["status"] == "uncertain" and not box.pending()
    assert "changes" not in json.loads(Store._unseal(box.path))[0]


async def test_legacy_running_stays_protected_until_its_own_deadline(box, monkeypatch):
    from suibili.auth.storage import Store

    now = [1000]
    monkeypatch.setattr("suibili.favorite_drafts.time", lambda: now[0])
    active = box.submit([request()])["id"]
    old = dict(box.pending(), status="running", deadline=1500)
    Store._seal(box.path, json.dumps([old]).encode())
    assert box.status(active)["status"] == "running" and not box.pending(active)
    fake = Fake()
    key, view = setup_review(box, fake)
    assert (await view.open())["id"] == key
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await view.execute([0])
    assert not fake.posts and box.status(key)["status"] == "pending"
    now[0] += 600
    assert box.status(active)["status"] == "uncertain"
    assert (await view.execute([0]))["status"] == "applied"
    assert len(fake.posts) == 1


def test_finished_receipts_expire_by_age_not_count(box, monkeypatch):
    now = [1000]
    monkeypatch.setattr("suibili.favorite_drafts.time", lambda: now[0])
    keep = box.submit([request("remove")])["id"]
    old = box.submit([request()])["id"]
    finished = []
    for _ in range(24):
        key = box.submit([request()])["id"]
        box.advance(box.pending(key), "pending", "rejected")
        finished.append(key)
    box.advance(box.pending(old), "pending", "rejected")
    assert box.pending()["id"] == keep
    assert box.status(old)["status"] == "rejected"
    assert box.status(finished[0])["status"] == "rejected"
    now[0] += 30 * 86400 - 1
    assert len(box.list_records()) == 26
    now[0] += 1
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        box.status(finished[0])
    assert [row["id"] for row in box.list_records()] == [keep]


async def test_same_account_no_overlap_no_lost_drafts_or_double_confirmation(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    second = box.submit([request("copy", bvid="BVabcdefghij")])["id"]
    prompts = []
    twin = Reviewer(
        Inbox(box.home, SPACE),
        fake,
        fake.lease,
        request_id=second,
        confirm=lambda *_: prompts.append(second) or True,
    )
    await twin.open()
    started, release = asyncio.Event(), asyncio.Event()
    post = fake.post

    async def pause(*args, **kwargs):
        started.set()
        await release.wait()
        await post(*args, **kwargs)

    fake.post = pause
    executing = asyncio.create_task(view.execute([0]))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert box.status(key)["status"] == "running" and not box.pending(key)
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await twin.execute([0])
        assert box.status(second)["status"] == "pending" and not prompts
        assert box.submit([request("remove")])["status"] == "pending"
    finally:
        release.set()
        assert (await executing)["status"] == "applied"
    assert len(fake.posts) == 1 and box.status(second)["status"] == "pending"


async def test_saving_is_local_not_consent_and_older_windows_cannot_revert(box):
    fake = Fake()
    prompts = []
    key = box.submit([request(), request("copy", bvid="BVabcdefghij")])["id"]

    def open_window():
        return Reviewer(
            box, fake, fake.lease, request_id=key, confirm=lambda *_: prompts.append(1) or False
        )

    first, old = open_window(), open_window()
    await first.open()
    await old.open()
    first.save_selection([1, 0])
    for bad in ([True], [1, 1], [2], [-1], "0"):
        with pytest.raises(SuiError):
            first.save_selection(bad)
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        old.save_selection([])
    with pytest.raises(SuiError):
        await old.execute([1])
    assert not fake.posts and not prompts
    assert set(box.status(key)) == {"id", "status", "results"}
    first.cancel()
    again = open_window()
    assert (await again.open())["selected"] == [0, 1]
    with diagnostics.mcp_call():
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            again.save_selection([])
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            await again.execute([1])
    assert not fake.posts and not prompts
    assert (await again.execute([1]))["status"] == "pending" and prompts == [1]
    assert (await open_window().open())["selected"] == [1] and not fake.posts
    fake.name = "变更目标夹名"
    assert (await open_window().open())["selected"] == []
    fake.name = "目标"
    assert (await open_window().open())["selected"] == []


async def test_deal_only_fixed_endpoint_and_fields():
    sent = []

    def mock(req):
        sent.append(req)
        assert (
            req.method == "POST"
            and str(req.url) == "https://api.bilibili.com/x/v3/fav/resource/deal"
        )
        assert parse_qs(req.content.decode()) == dict(
            rid=["100"], type=["2"], add_media_ids=["22"], csrf=["fake-csrf"]
        )
        assert "fake-csrf" in req.headers["cookie"] and "fake-ticket" in req.headers["cookie"]
        return httpx.Response(200, json={"code": 0})

    net = Network(transport=httpx.MockTransport(mock))
    cookies = {"SESSDATA": "fake-ticket", "bili_jct": "fake-csrf"}
    with diagnostics.mcp_call(), pytest.raises(SuiError):
        await deal(net, cookies, 100, 22, True)
    assert not sent
    await deal(net, cookies, 100, 22, True)
    assert len(sent) == 1


async def test_mcp_proposal_is_opt_in_never_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    for grants in [[], ["favorites"], ["favorite_proposals"], ["favorites", "favorite_proposals"]]:
        with mcp_access.override(frozenset(grants)):
            service = server.make_server()
            names = {t.name for t in await service.list_tools() if t.name.startswith("bili_fav_")}
            for tool in await service.list_tools():
                if tool.name == "bili_fav_propose":
                    assert tool.annotations.openWorldHint is True
            assert names == (
                {"bili_fav_propose", "bili_fav_status", "bili_fav_open"}
                if len(grants) == 2
                else set()
            )
    with mcp_access.override(frozenset()), diagnostics.mcp_call():
        assert (await propose([request()]))["error"] == "ACCESS_DENIED"


async def test_review_trace_belongs_to_inbox_not_process_default(box, tmp_path, monkeypatch):
    other = tmp_path / "other-profile"
    monkeypatch.setenv("SUIBILI_HOME", str(other))
    key, view = setup_review(box, Fake())
    await view.open()
    await view.execute([0])
    assert not (other / "logs").exists()
    ends = [r for r in diagnostics.recent(tmp_path, plan=key[:8]) if r["event"] == "finish"]
    assert [r["operation"] for r in ends] == ["review_open", "review_execute"]


async def test_auto_handoff_and_reopen_only_existing_pending(box, tmp_path, monkeypatch):
    from suibili import desktop, favorites

    async def inbox():
        return box

    calls = []
    (tmp_path / "config.toml").write_text('[review]\nmode = "desktop"\n')
    monkeypatch.setattr(mcp_access, "actor", lambda: "client-" + "a" * 32, raising=False)
    monkeypatch.setattr(mcp_access, "recheck", lambda: None, raising=False)
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(favorites, "_inbox", inbox)
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True, "interactive": True})
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    with (
        mcp_access.override(frozenset({"favorites", "favorite_proposals"})),
        diagnostics.mcp_call(),
    ):
        result = await propose([request()])
        assert result["status"] == "pending" and result["window"] == "requested"
        key = result["id"]
        argv, kwargs = calls[0]
        assert argv[1:] == ["-I", "-m", "suibili.desktop.approval", key]
        assert str(argv[0]).endswith("pythonw.exe") and kwargs["env"]["SUIBILI_HOME"] == str(
            tmp_path
        )
        assert all(
            kwargs[port] == desktop.subprocess.DEVNULL for port in ("stdin", "stdout", "stderr")
        )
        other = await propose([request()])
        assert other["id"] != key and other["status"] == "pending" and len(calls) == 2
        assert (await favorites.open_proposal(key))["window"] == "requested"
        assert calls[-1][0][-1] == key
    box.advance(box.pending(key), "pending", "rejected")
    with (
        mcp_access.override(frozenset({"favorites", "favorite_proposals"})),
        diagnostics.mcp_call(),
    ):
        assert (await favorites.open_proposal(key))["status"] == "rejected"
    assert len(calls) == 3 and box.pending()["id"] == other["id"]
    traces = diagnostics.recent(tmp_path, plan=key[:8])
    assert [r["operation"] for r in traces] == ["propose", "open_proposal", "open_proposal"]
    assert all(r["source"] == "mcp" for r in traces)
    assert traces[0]["window"] == "requested" and traces[-1]["outcome"] == "rejected"
    assert key not in str(traces)


async def test_window_failure_keeps_pending_id(box, tmp_path, monkeypatch):
    from suibili import desktop, favorites

    async def inbox():
        return box

    def failed(*a, **kw):
        raise OSError("not available")

    (tmp_path / "config.toml").write_text('[review]\nmode = "desktop"\n')
    monkeypatch.setattr(mcp_access, "actor", lambda: "client-" + "a" * 32, raising=False)
    monkeypatch.setattr(mcp_access, "recheck", lambda: None, raising=False)
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(favorites, "_inbox", inbox)
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True, "interactive": True})
    monkeypatch.setattr(desktop.subprocess, "Popen", failed)
    with (
        mcp_access.override(frozenset({"favorites", "favorite_proposals"})),
        diagnostics.mcp_call(),
    ):
        result = await propose([request()])
    assert result["window"] == "unavailable" and result["id"] == box.pending()["id"]
    trace = diagnostics.recent(tmp_path, plan=result["id"][:8])[-1]
    assert trace["window"] == "unavailable" and trace["level"] == "error"
    assert trace["outcome"] == "pending"


async def test_interactive_desk_is_bound_and_consent_is_one_shot(box):
    fake = Fake()
    key, _ = setup_review(box, fake)
    other = Reviewer(box, fake, fake.lease, request_id="c" * 32, confirm=lambda *_: True)
    assert (await other.open())["status"] == "empty" and not other.plan
    answers = iter((False, True))
    view = Reviewer(box, fake, fake.lease, request_id=key, confirm=lambda *_: next(answers))
    state = await view.open()
    assert state["interactive"] and not state["enabled"] and not fake.posts
    assert (await view.execute([0]))["status"] == "pending" and not fake.posts
    assert (await view.execute([0]))["status"] == "applied"
    assert fake.posts == [(100, 11, 22, True)] and not view.enabled


async def test_pool_lifetime_and_cookie_isolation(monkeypatch):
    calls = []
    opened = []
    closed = []

    class Pool(httpx.MockTransport):
        def __init__(self, *, trust_env):
            assert not trust_env
            opened.append(self)
            super().__init__(self.respond)

        def respond(self, req):
            calls.append(req.headers.get("Cookie"))
            return httpx.Response(200, json={"code": 0}, headers={"Set-Cookie": "forbidden=1"})

        async def aclose(self):
            closed.append(self)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", Pool)
    net = Network()
    async with net.pool():
        await net.request("GET", "profile", cookies={"SESSDATA": "one"})
        await net.request("GET", "profile")
        assert len(opened) == 1 and not closed
    assert calls == ["SESSDATA=one", None] and closed == opened


async def test_preflight_merges_invalid_scan_and_survives_slow_reads(box, monkeypatch):
    fake = Fake()
    now = [1000]
    monkeypatch.setattr("suibili.favorites.time", lambda: now[0])
    pages = []
    old = fake.get

    async def get(endpoint, **kw):
        if endpoint != "favorites":
            return await old(endpoint, **kw)
        pages.append(kw["pn"])
        return {
            "medias": [
                dict(type=2, id=100 * (i + 1), bvid=b, attr=9, title="已失效视频")
                for i, b in enumerate([BV, "BVabcdefghij"])
            ]
            if kw["pn"] == 3
            else [{"id": 5}],
            "has_more": True,
        }

    fake.get = get
    key, view = setup_review(
        box, fake, [request("cleanup"), request("cleanup", bvid="BVabcdefghij")]
    )
    await view.open()
    assert pages == [1, 2, 3]
    pages.clear()

    async def slow(endpoint, **kw):
        if endpoint == "favorites":
            now[0] += 601
        return await get(endpoint, **kw)

    fake.get = slow
    assert (await view.open())["id"] == key
    assert pages == [1, 2, 3] and not fake.posts


async def test_preflight_abort_after_window_close(box):
    fake = Fake()
    old = fake.get
    pages = []
    key, view = setup_review(box, fake, [request("cleanup")])

    async def cancel(endpoint, **kw):
        if endpoint == "favorites":
            pages.append(kw["pn"])
            view.cancel()
            return {"medias": [{"id": 5}], "has_more": True}
        return await old(endpoint, **kw)

    fake.get = cancel
    with pytest.raises(SuiError):
        await view.open()
    assert pages == [1] and not fake.posts and box.status(key)["status"] == "pending"


async def test_rate_limit_reported_without_sending(box):
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()

    async def throttle(*args, **kwargs):
        raise SuiError("RATE_LIMITED")

    fake.get = throttle
    await view.execute([0])
    assert not fake.posts
    assert box.status(key)["error"] == "RATE_LIMITED"
    assert box.status(key)["status"] == "pending"
    assert not view.checked
    with pytest.raises(SuiError):
        await view.execute([0])
    assert not fake.posts
    assert view.reject()["status"] == "rejected"


async def test_limit_before_post_requires_fresh_review_and_consent_even_in_old_twin(box):
    prompts = []
    fake = Fake()
    get = fake.get
    key, view = setup_review(box, fake, confirm=lambda *_: prompts.append(1) or True)
    await view.open()
    view.save_selection([0])
    twin = Reviewer(
        box, fake, fake.lease, request_id=key, confirm=lambda *_: prompts.append(2) or True
    )
    assert (await twin.open())["selected"] == [0]

    async def throttle(*args, **kwargs):
        raise SuiError("RATE_LIMITED")

    fake.get = throttle
    assert (await view.execute([0]))["status"] == "pending"
    fake.get = get
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await twin.execute([0])
    assert prompts == [1] and not fake.posts
    assert (await twin.open())["selected"] == [0] and prompts == [1]
    assert (await twin.execute([0]))["status"] == "applied" and prompts == [1, 2]
    assert len(fake.posts) == 1


async def test_slow_inflight_post_does_not_discard_journal(box, monkeypatch):
    fake = Fake()
    now = [1000]
    monkeypatch.setattr("suibili.favorites.time", lambda: now[0])
    key, view = setup_review(box, fake)
    await view.open()
    post = fake.post

    async def slow(*a, **kw):
        now[0] += 1200
        assert box.status(key)["status"] == "running"
        assert box.status(key)["results"] == ["uncertain"]
        await post(*a, **kw)

    fake.post = slow
    assert (await view.execute([0]))["status"] == "applied" and len(fake.posts) == 1


async def test_read_only_reopens_latest_pending_without_retargeting_review(box):
    fake = Fake()
    original = box.submit([request()])["id"]
    reader = Reviewer(box, fake, fake.lease, enabled=False, confirm=lambda *_: True)
    assert (await reader.open())["id"] == original
    reader.save_selection([0])
    other = box.submit([request("copy")])["id"]
    assert (await reader.open())["id"] == original and box.pending()["id"] == other
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await reader.execute([0])
    assert reader.reject()["id"] == original and not fake.posts
    assert box.status(other)["status"] == "pending"


@pytest.mark.parametrize("mode", ["readonly", "request", "enabled"])
def test_headless_window_bridge_draft_is_not_an_approval(box, monkeypatch, mode):
    from types import SimpleNamespace

    from suibili.desktop import approval

    bridge = {}
    window = SimpleNamespace(
        events=SimpleNamespace(closing=SimpleNamespace()),
        expose=lambda *functions: bridge.update({fn.__name__: fn for fn in functions}),
    )

    class Closing:
        def __iadd__(self, callback):
            self.close = callback
            return self

    window.events.closing = Closing()
    monkeypatch.setattr(approval, "shell", lambda *_: window)
    fake = Fake()
    key = box.submit([request(), request("copy", bvid="BVabcdefghij")])["id"]
    prompts = []
    opts = {"enabled": mode == "enabled", "request_id": key if mode == "request" else None}

    def open_desk():
        bridge.clear()
        view = Reviewer(
            box, fake, fake.lease, confirm=lambda *_: prompts.append(1) or False, **opts
        )
        approval.approval_window(view, **opts)
        return bridge["proposal"]()

    assert open_desk()["selected"] == []
    assert ("execute" in bridge) == (mode != "readonly")
    assert bridge["save_selection"]([1], 2)
    bridge["save_selection"]([0], 1)  # delayed callback cannot replace a newer edit
    window.events.closing.close()
    assert open_desk()["selected"] == [1] and not fake.posts and not prompts
    if mode != "readonly":
        assert bridge["execute"]([1])["status"] == "pending"
        assert prompts == [1] and not fake.posts
    assert box.status(key)["status"] == "pending"
