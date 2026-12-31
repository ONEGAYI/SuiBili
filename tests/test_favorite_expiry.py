"""A rejected approval must retire the exact login, not just the visible window."""

from uuid import uuid4

import httpx
import pytest
from test_management_flow import BV, ORIGIN, OWNER, Catalog

from suibili import app, favorites
from suibili.auth.browsers import Trust, device_key
from suibili.auth.storage import Credentials, Store
from suibili.contracts import SuiError
from suibili.favorite_drafts import Change, Inbox
from suibili.network import Api, Network
from suibili.web.http import create_app

DEVICE = "c" * 64


class Platform(Catalog):
    def __init__(self):
        super().__init__()
        self.fail = None
        self.calls = []
        self.on_reject = None
        self.ticket = "unit-review"

    def respond(self, request):
        route = request.url.path.rsplit("/", 1)[-1]
        if route == "list-all":
            route = "membership" if "rid" in request.url.params else "targets"
        if route == "membership" and self.writes:
            route = "readback"
        assert f"SESSDATA={self.ticket}" in request.headers["cookie"]
        self.calls.append(route)
        if self.fail == route or (
            self.fail == "second_readback" and route == "readback" and len(self.writes) == 2
        ):
            if self.on_reject:
                self.on_reject()
            return httpx.Response(200, json={"code": -101})
        if route == "nav":
            if self.fail == "logged_out":
                return httpx.Response(200, json={"code": 0, "data": {"isLogin": False}})
            if self.fail == "malformed":
                return httpx.Response(200, json={"code": 0, "data": {"isLogin": 0}})
            if self.fail == "limited":
                return httpx.Response(429)
        if route == "ids":
            fid = int(request.url.params["media_id"])
            if self.fail == "mixed" and fid in (22, 33):
                if fid == 22:
                    return httpx.Response(429)
                return httpx.Response(200, json={"code": -101})
            ids = [dict(type=2, id=101, bvid=BV)] if fid in self.in_folders else []
            return httpx.Response(200, json={"code": 0, "data": ids})
        return self(request)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    mock = Platform()
    init = Network.__init__
    monkeypatch.setattr(
        Network,
        "__init__",
        lambda self, **kw: init(self, transport=httpx.MockTransport(mock.respond)),
    )
    store = Store(tmp_path)
    with store.locked():
        space = store.partition(OWNER)
        store.save(
            Credentials(
                ticket=mock.ticket,
                csrf="fixture",
                refresh_token="fixture",
                checked_at=1,
                note_space=space,
            )
        )
    with Trust.locked(tmp_path):
        trust = Trust.load(tmp_path)
        trust.bind(space, OWNER, device_key(DEVICE))
        trust.save(tmp_path)
    return mock, store, Inbox(tmp_path, space)


def enqueue(inbox, *targets):
    changes = [
        Change(action="copy", source=11, target=target, bvid=BV, reason="测试")
        for target in targets
    ]
    return inbox.submit(changes)["id"]


@pytest.mark.parametrize("failure", ["nav", "logged_out", "view", "membership", "targets"])
async def test_web_open_retires_login_and_rejects_old_history_and_grants(tmp_path, desk, failure):
    mock, store, inbox = desk
    key = enqueue(inbox, 22)
    page = create_app(tmp_path, 18351)
    headers = {"Origin": ORIGIN, "X-SuiBili-Device": DEVICE}
    async with (
        page.router.lifespan_context(page),
        httpx.AsyncClient(base_url=ORIGIN, transport=httpx.ASGITransport(app=page)) as client,
    ):

        async def call(action, **kwargs):
            return (await client.post("/api/" + action, headers=headers, json=kwargs)).json()

        initial = await call("auth.status")
        assert initial["logged_in"] and initial["trusted"]
        headers["X-SuiBili-Session"] = initial["session_id"]
        mock.fail = failure
        opened = await call("review.open", id=key)
        assert opened.get("error", opened.get("code")) == "SESSION_EXPIRED"
        assert store.load().expired and not (await call("auth.status"))["logged_in"]
        for action in ("review.list", "access.list", "review.clear"):
            assert (await call(action))["error"] == "SESSION_EXPIRED"
    assert not mock.writes and inbox.status(key)["status"] == "pending"


@pytest.mark.parametrize(
    ("failure", "status", "result", "sent"),
    [
        ("logged_out", "pending", "not_sent", 0),
        ("nav", "pending", "not_sent", 0),
        ("membership", "pending", "not_sent", 0),
        ("deal", "uncertain", "uncertain", 1),
        ("readback", "uncertain", "uncertain", 1),
    ],
)
async def test_execution_uses_actual_rotated_ticket_without_relocking(
    desk, failure, status, result, sent
):
    mock, store, inbox = desk
    key = enqueue(inbox, 22)
    reviewer = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await reviewer.open()
    with store.locked():
        state = store.load()
        generation = state.session_id
        mock.ticket = state.ticket = "lease-ticket"
        store.save(state)
    mock.fail = failure
    receipt = await reviewer.execute([0])
    assert receipt["error"] == "SESSION_EXPIRED" and receipt["status"] == status
    assert receipt["results"] == [result] and mock.calls.count("deal") == sent
    assert store.load().expired and store.load().session_id != generation
    assert inbox.status(key)["results"] == [result]
    with pytest.raises(SuiError):
        reviewer.guard()
    assert not (await app.session().status())["logged_in"]


async def test_expired_same_wave_as_throttle_stops_and_retires_login(desk):
    mock, store, inbox = desk
    key = enqueue(inbox, 22, 33)
    reviewer = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await reviewer.open()
    mock.calls.clear()
    mock.fail = "mixed"
    receipt = await reviewer.execute([0, 1])
    assert receipt["error"] == "SESSION_EXPIRED" and store.load().expired
    assert receipt["results"] == ["not_sent", "not_sent"] and not mock.writes
    assert mock.calls == ["nav", "targets", "ids", "ids", "ids"]


async def test_rejection_after_verified_route_preserves_earlier_result(desk):
    mock, store, inbox = desk
    key = enqueue(inbox, 22, 33)
    reviewer = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await reviewer.open()
    mock.fail = "second_readback"
    result = await reviewer.execute([0, 1])
    assert result["results"] == ["applied", "uncertain"] and result["error"] == "SESSION_EXPIRED"
    assert store.load().expired and mock.writes == [22, 33]
    assert inbox.status(key)["results"] == ["applied", "uncertain"]


async def test_legacy_confirmation_cannot_use_same_ticket_relogin_before_lease(desk, monkeypatch):
    mock, store, inbox = desk
    with store.locked():
        state = store.load()
        state.session_id = None
        Store._seal(store.path, state.model_dump_json(exclude_none=True).encode())
    key = enqueue(inbox, 22)
    view = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await view.open()
    advance = view.inbox.advance

    def relogin(plan, previous, status, *args, **kwargs):
        result = advance(plan, previous, status, *args, **kwargs)
        if previous == "pending" and status == "running":
            with store.locked():
                store.save(store.load())  # New generation, same ticket and account.
        return result

    monkeypatch.setattr(view.inbox, "advance", relogin)
    mock.calls.clear()
    mock.fail = "nav"
    result = await view.execute([0])
    assert result["error"] == "SESSION_BUSY" and result["results"] == ["not_sent"]
    assert not store.load().expired and not mock.calls


@pytest.mark.parametrize("mode", ["rotation", "same_ticket_relogin", "legacy_relogin"])
async def test_late_rejection_does_not_poison_new_login_or_rotation(desk, mode):
    mock, store, inbox = desk
    if mode == "legacy_relogin":
        with store.locked():
            state = store.load()
            state.session_id = None
            Store._seal(store.path, state.model_dump_json(exclude_none=True).encode())
    key = enqueue(inbox, 22)
    reviewer = await favorites.local_reviewer(False, None, request_id=key)

    def replace():
        with store.locked():
            state = store.load()
            if mode == "rotation":
                state.ticket = "new-fixture"
            else:
                state.session_id = uuid4().hex
            store.save(state)

    mock.on_reject = replace
    mock.fail = "membership"
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await reviewer.open()
    assert not store.load().expired and not mock.writes


@pytest.mark.parametrize(
    "failure,code", [("limited", "RATE_LIMITED"), ("malformed", "INVALID_REQUEST")]
)
async def test_no_expiry_on_unconfirmed_login_failures(desk, failure, code):
    mock, store, inbox = desk
    key = enqueue(inbox, 22)
    reviewer = await favorites.local_reviewer(False, None, request_id=key)
    mock.fail = failure
    with pytest.raises(SuiError, match=code):
        await reviewer.open()
    assert not store.load().expired and not mock.writes


async def test_untracked_profile_keeps_original_response(desk):
    mock, store, _ = desk
    mock.fail = "logged_out"
    api = Api(Network(), {"SESSDATA": mock.ticket})
    assert (await api.get("profile"))["isLogin"] is False and not store.load().expired


async def test_expired_recovery_is_read_only_and_can_be_checked_after_relogin(desk):
    mock, store, inbox = desk
    key = enqueue(inbox, 22)
    view = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await view.open()
    mock.fail = "readback"
    assert (await view.execute([0]))["results"] == ["uncertain"]

    def relogin():
        with store.locked():
            state = store.load()
            state.expired = False
            state.session_id = uuid4().hex
            store.save(state)

    relogin()
    checker = await favorites.local_reviewer(False, None)
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await checker.reconcile(key)
    assert store.load().expired and inbox.status(key)["results"] == ["uncertain"]
    relogin()
    mock.fail = None
    fresh = await favorites.local_reviewer(False, None)
    assert (await fresh.reconcile(key))["results"] == ["applied"]
    assert mock.calls.count("deal") == 1 and mock.writes == [22]
