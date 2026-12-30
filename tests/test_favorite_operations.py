"""Closed-loop synthetic membership. No real sessions or external services."""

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
        self.attr = 9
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
        if what == "favorites":
            return dict(
                medias=[dict(type=2, id=100, bvid=BV, attr=self.attr, title="已失效视频")]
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


async def test_expiry_and_pending_binding(box, monkeypatch):
    now = [1500]
    monkeypatch.setattr("suibili.favorites.time", lambda: now[0])
    fake = Fake()
    key, view = setup_review(box, fake)
    await view.open()
    with pytest.raises(SuiError):
        box.submit([request()])
    now[0] += 601
    assert box.status(key)["status"] == "expired"
    with pytest.raises(SuiError):
        await view.execute([0])
    assert not fake.posts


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
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(favorites, "_inbox", inbox)
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True})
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
        assert (await propose([request()]))["error"] == "SESSION_BUSY" and len(calls) == 1
        assert (await favorites.open_proposal(key))["window"] == "requested"
    box.advance(box.pending(), "pending", "rejected")
    with diagnostics.mcp_call():
        assert (await favorites.open_proposal(key))["status"] == "rejected"
    assert len(calls) == 2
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

    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(favorites, "_inbox", inbox)
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True})
    monkeypatch.setattr(desktop.subprocess, "Popen", failed)
    with diagnostics.mcp_call():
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


async def test_preflight_merges_invalid_scan_and_checks_deadline(box, monkeypatch):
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
                dict(type=2, id=100 + i, bvid=b, attr=9, title="已失效视频")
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
    with pytest.raises(SuiError):
        await view.open()
    assert pages == [1] and not fake.posts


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
