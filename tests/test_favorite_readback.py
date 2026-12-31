"""A live approval journal with only Bilibili HTTP replaced by an in-memory transport."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from test_favorite_batches import Library, moves
from test_favorite_expiry import DEVICE, ORIGIN

from suibili import favorite_reconcile, favorites
from suibili.auth.browsers import Trust, device_key
from suibili.auth.storage import Credentials, Store
from suibili.contracts import SuiError
from suibili.favorite_drafts import Change, Inbox
from suibili.network import Network
from suibili.web.http import create_app


class Interrupted(Library):
    def __init__(self):
        super().__init__()
        self.checks = []
        self.on_last = None
        self.expire = None

    async def respond(self, request):
        if self.posts and request.url.path.endswith("/list-all"):
            if "rid" not in request.url.params:
                # The move was committed; its first (directory) readback failed.
                return httpx.Response(429)
            aid = int(request.url.params["rid"])
            self.checks.append(aid)
            if aid == 106 and self.on_last:
                self.on_last()
            if aid == self.expire:
                return httpx.Response(200, json={"code": -101})
        return await super().respond(request)


@pytest.fixture
async def recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    mock = Interrupted()
    init = Network.__init__
    monkeypatch.setattr(
        Network,
        "__init__",
        lambda self, **kw: init(self, transport=httpx.MockTransport(mock.respond)),
    )
    store = Store(tmp_path)
    with store.locked():
        space = store.partition(20)
        store.save(
            Credentials(
                ticket="fake", csrf="mock", refresh_token="fixture", checked_at=1, note_space=space
            )
        )
    with Trust.locked(tmp_path):
        trust = Trust.load(tmp_path)
        trust.bind(space, 20, device_key(DEVICE))
        trust.save(tmp_path)
    inbox = Inbox(tmp_path, space)
    key = inbox.submit([Change(**row) for row in moves(range(100, 107))])["id"]
    view = await favorites.local_reviewer(False, lambda _: True, request_id=key)
    await view.open()
    receipt = await view.execute(list(range(7)))
    assert receipt["results"] == ["uncertain"] * 7 and len(mock.posts) == 1
    return mock, store, inbox, key


@pytest.mark.parametrize("expired_aid", [106, 103])
async def test_expiry_keeps_verified_memberships_and_relogin_only_reads_unresolved(
    tmp_path, recovery, expired_aid
):
    mock, store, inbox, key = recovery
    mock.expire = expired_aid
    page = create_app(tmp_path, 18351)
    headers = {"Origin": ORIGIN, "X-SuiBili-Device": DEVICE}
    async with (
        page.router.lifespan_context(page),
        httpx.AsyncClient(base_url=ORIGIN, transport=httpx.ASGITransport(app=page)) as client,
    ):

        async def call(action, **kwargs):
            return (await client.post("/api/" + action, headers=headers, json=kwargs)).json()

        headers["X-SuiBili-Session"] = (await call("auth.status"))["session_id"]
        failed = await call("review.reconcile", id=key)
        assert failed["error"] == "SESSION_EXPIRED" and "results" not in failed
        assert store.load().expired and (await call("review.list"))["error"] == "SESSION_EXPIRED"
        checked = [aid for aid in mock.checks if aid != expired_aid]
        expected = ["applied" if aid in checked else "uncertain" for aid in range(100, 107)]
        assert len(checked) == (6 if expired_aid == 106 else 5)
        assert Inbox(tmp_path, inbox.space).status(key)["results"] == expected

        with store.locked():
            state = store.load()
            state.expired = False
            state.session_id = uuid4().hex
            store.save(state)
        assert (await call("review.reconcile", id=key))["error"] == "SESSION_EXPIRED"
        headers["X-SuiBili-Session"] = (await call("auth.status"))["session_id"]
        mock.expire = None
        mock.checks.clear()
        final = await call("review.reconcile", id=key)
        assert final["status"] == "applied" and final["results"] == ["applied"] * 7
        assert sorted(mock.checks) == [aid for aid in range(100, 107) if aid not in checked]
        assert len(mock.posts) == 1


async def test_recovery_checkpoints_a_complete_wave_before_next_request(recovery):
    mock, _, inbox, key = recovery
    seen = []
    mock.on_last = lambda: seen.extend(inbox.status(key)["results"])
    checker = await favorites.local_reviewer(False, None)
    assert (await checker.reconcile(key))["status"] == "applied"
    assert seen == ["applied"] * 6 + ["uncertain"]
    assert len(mock.posts) == 1


async def test_recovery_never_returns_a_receipt_to_a_switched_account(tmp_path, recovery):
    mock, store, inbox, key = recovery
    with store.locked():
        other = Inbox(tmp_path, store.partition(21))

    def switch():
        with store.locked():
            state = store.load()
            state.note_space = other.space
            state.session_id = uuid4().hex
            store.save(state)

    mock.on_last = switch
    checker = await favorites.local_reviewer(False, None)
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await checker.reconcile(key)
    assert not other.list_records() and len(mock.posts) == 1
    assert inbox.status(key)["results"][:6] == ["applied"] * 6


async def test_stale_recovery_cannot_overwrite_newer_revision(recovery):
    mock, _, inbox, key = recovery

    def change_revision():
        with inbox._edit() as rows:
            rows[0]["revision"] += 1
            rows[0]["results"][-1] = "copied"

    mock.on_last = change_revision
    checker = await favorites.local_reviewer(False, None)
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await checker.reconcile(key)
    assert inbox.status(key)["results"][-1] == "copied" and len(mock.posts) == 1


async def test_cancelled_inflight_wave_preserves_only_completed_reads(recovery, monkeypatch):
    mock, _, inbox, key = recovery
    confirmed = asyncio.Event()
    observed = []
    outcome = favorite_reconcile.video_outcome
    respond = Library.respond

    async def pause_last(self, request):
        if request.url.params.get("rid") == "105":
            await asyncio.Event().wait()
        return await respond(self, request)

    def watch(*args):
        result = outcome(*args)
        observed.append(result)
        if len(observed) == 5:
            confirmed.set()
        return result

    monkeypatch.setattr(Library, "respond", pause_last)
    monkeypatch.setattr(favorite_reconcile, "video_outcome", watch)
    checker = await favorites.local_reviewer(False, None)
    task = asyncio.create_task(checker.reconcile(key))
    try:
        await asyncio.wait_for(confirmed.wait(), 2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert inbox.status(key)["results"] == ["applied"] * 5 + ["uncertain"] * 2
    assert len(mock.posts) == 1


async def test_revalidates_before_returning_an_already_completed_receipt(recovery, monkeypatch):
    mock, store, _, key = recovery
    checker = await favorites.local_reviewer(False, None)
    assert (await checker.reconcile(key))["status"] == "applied"
    status = checker.inbox.status

    def while_reading(proposal_id):
        result = status(proposal_id)
        with store.locked():
            state = store.load()
            state.expire()
            store.save(state)
        return result

    monkeypatch.setattr(checker.inbox, "status", while_reading)
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await checker.reconcile(key)
    assert len(mock.posts) == 1
