"""Management browser binding against a scripted, offline platform."""

import asyncio
import base64
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from suibili import diagnostics, mcp_access
from suibili.auth import Session
from suibili.auth.storage import Credentials, Store
from suibili.contracts import SuiError
from suibili.web.identity import Identity, browser_generation

FIRST, OTHER = "a" * 64, "b" * 64
UNBOUND = {"trusted": False, "logged_in": False}


def reply(data, *, ticket=None):
    headers = []
    if ticket:
        headers = [("set-cookie", f"SESSDATA={ticket}"), ("set-cookie", "bili_jct=fake-csrf")]
    return httpx.Response(
        200,
        json={"code": 0, "data": data},
        headers=headers,
        request=httpx.Request("GET", "https://example.invalid"),
    )


def start():
    return reply(
        {
            "url": "https://account.bilibili.com/h5/account-h5/auth/scan-web?qrcode_key=volatile",
            "qrcode_key": "volatile",
        }
    )


def approved(ticket="fake-ticket"):
    return reply({"code": 0, "refresh_token": "fake-refresh"}, ticket=ticket)


def profile(mid=123):
    return reply({"isLogin": True, "mid": mid})


@pytest.fixture
async def desk(tmp_path, monkeypatch):
    monkeypatch.setattr("suibili.auth.session._POLL_INTERVAL", 0)
    transport = AsyncMock()
    manager = Identity(tmp_path, transport=transport)
    try:
        yield manager, transport.request
    finally:
        await manager.close()


async def run(manager, request, *, device=FIRST, mid=123, switch=False, ticket="fake-ticket"):
    request.side_effect = [start(), approved(ticket), profile(mid)]
    attempt = await manager.dispatch("auth.start", {"switch": switch}, device)
    return await poll(manager, attempt, device)


async def poll(manager, attempt, device=FIRST, *, until=None):
    async with asyncio.timeout(3):
        while True:
            status = await manager.dispatch("auth.poll", attempt, device)
            if status["status"] == until or status["status"] not in {"waiting", "scanned"}:
                return status
            await asyncio.sleep(0.01)


async def test_service_polls_after_switching_apps_and_only_shows_own_pending_png(desk, tmp_path):
    manager, request = desk
    responses = asyncio.Queue()
    for_scan = asyncio.Event()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            assert kwargs == {"params": {"qrcode_key": "volatile"}}
            return await responses.get()
        assert endpoint == "profile" and kwargs["cookies"] == {"SESSDATA": "fake-ticket"}
        for_scan.set()
        return profile()

    request.side_effect = platform
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND
    attempt = await manager.dispatch("auth.start", {}, FIRST)
    assert set(attempt) == {"id"} and "volatile" not in repr(attempt)
    waiting = await manager.dispatch("auth.poll", attempt, FIRST)
    assert waiting["status"] == "waiting"
    mime, png = waiting["qr"].split(",")
    assert mime == "data:image/png;base64"
    assert base64.b64decode(png).startswith(b"\x89PNG\r\n\x1a\n")
    assert await manager.dispatch("auth.poll", attempt, OTHER) == {"status": "expired"}
    await manager.dispatch("auth.cancel", attempt, OTHER)
    assert await manager.dispatch("auth.poll", attempt, FIRST) == waiting
    responses.put_nowait(reply({"code": 86090}))
    assert await poll(manager, attempt, until="scanned") == {"status": "scanned"}
    responses.put_nowait(approved())
    # The page is not calling poll while the user is in the Bilibili app.
    await asyncio.wait_for(for_scan.wait(), 2)
    assert await manager.authorize(FIRST) == Store(tmp_path).load().note_space
    assert await poll(manager, attempt) == {"status": "verified"}
    status = await manager.dispatch("auth.status", {}, FIRST)
    assert status["trusted"] and status["logged_in"] and status["account_id"] == "123"
    assert status["session_id"] == browser_generation(tmp_path, FIRST)
    assert len(status["devices"]) == 1 and status["devices"][0]["current"] is True
    assert await manager.dispatch("auth.status", {}, OTHER) == UNBOUND
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await manager.authorize(OTHER)
    raw = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    bindings = Store._unseal(tmp_path / "web" / "trust.dpapi")
    for marker in ("volatile", "fake-ticket", "fake-refresh", FIRST, png, attempt["id"]):
        assert marker.encode() not in raw + bindings
        assert marker not in repr(status)


async def test_cli_account_needs_same_account_before_pairing_and_never_replaces_ticket(
    desk, tmp_path
):
    manager, request = desk
    cli = Session(tmp_path, AsyncMock())
    cli.transport.request.side_effect = [start(), approved("cli-only"), profile()]
    await cli.login(lambda _: None)
    original = Store(tmp_path).path.read_bytes()
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, mid=456)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await manager.dispatch("auth.start", {"switch": True}, FIRST)
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND
    assert Store(tmp_path).path.read_bytes() == original
    assert await run(manager, request) == {"status": "verified"}
    assert Store(tmp_path).path.read_bytes() == original
    assert (await manager.authorize(FIRST)) == await cli.note_space()
    restarted = Identity(tmp_path, transport=AsyncMock())
    assert await restarted.authorize(FIRST) == await cli.note_space()
    await restarted.close()


async def test_old_cli_ticket_without_partition_must_also_match(desk, tmp_path):
    manager, request = desk
    store = Store(tmp_path)
    with store.locked():
        store.save(Credentials(ticket="old", csrf="old", refresh_token="old", checked_at=1))
    original = store.path.read_bytes()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            return approved()
        assert endpoint == "profile"
        return profile(123 if kwargs["cookies"]["SESSDATA"] == "old" else 456)

    request.side_effect = platform
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await poll(manager, await manager.dispatch("auth.start", {}, FIRST))
    assert store.path.read_bytes() == original
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND


@pytest.mark.parametrize("mid", [None, False, True, 0, -4, "12", 1.5])
async def test_invalid_profile_never_grants_or_persists_a_session(desk, tmp_path, mid):
    manager, request = desk
    with pytest.raises(SuiError, match="LOGIN_FAILED"):
        await run(manager, request, mid=mid)
    assert not Store(tmp_path).path.exists()
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND


@pytest.mark.parametrize(
    "cause", ["cancel", "replace", "close", "timeout", "late", "logout", "competition"]
)
async def test_late_verified_response_cannot_commit(desk, tmp_path, cause, monkeypatch):
    manager, request = desk
    clock = Mock(return_value=1_000)
    monkeypatch.setattr("suibili.web.identity.monotonic", clock)
    if cause == "logout":
        await run(manager, request)
    entered, release, returned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            return approved("late")
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass  # Simulate a result already delivered by a non-cancellable transport.
        returned.set()
        return profile()

    request.side_effect = platform
    attempt = await manager.dispatch("auth.start", {}, FIRST)
    await asyncio.wait_for(entered.wait(), 2)
    if cause == "cancel":
        assert await manager.dispatch("auth.cancel", attempt, FIRST) == {"ok": True}
    elif cause == "replace":
        request.side_effect = [start(), reply({"code": 86038})]
        newer = await manager.dispatch("auth.start", {}, FIRST)
        assert await poll(manager, newer) == {"status": "expired"}
    elif cause == "close":
        await manager.close()
        manager = Identity(tmp_path, transport=AsyncMock())
    elif cause in {"timeout", "late"}:
        # Even when the event-loop timer has not run, the absolute cutoff wins.
        clock.return_value += manager.timeout + (0 if cause == "timeout" else 1)
    elif cause == "logout":
        Session(tmp_path, AsyncMock()).logout()
    else:
        competitor = Session(tmp_path, AsyncMock())
        competitor.transport.request.side_effect = [start(), approved("winner"), profile(456)]
        await competitor.login(lambda _: None)
    release.set()
    await asyncio.wait_for(returned.wait(), 2)
    if cause in {"competition", "logout"}:
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await poll(manager, attempt)
    else:
        assert (await poll(manager, attempt))["status"] in {"expired", "cancelled"}
    await manager.close()
    if cause == "competition":
        assert Store(tmp_path).load().ticket == "winner"
    else:
        assert not Store(tmp_path).path.exists()


@pytest.mark.parametrize("legacy", [False, True])
async def test_expired_timer_cannot_be_swallowed_by_transport(desk, tmp_path, monkeypatch, legacy):
    manager, request = desk
    store = Store(tmp_path)
    if legacy:
        with store.locked():
            store.save(Credentials(ticket="old", csrf="old", refresh_token="old", checked_at=1))
    original = store.path.read_bytes() if legacy else None
    clock = Mock(return_value=1_000)
    monkeypatch.setattr("suibili.web.identity.monotonic", clock)
    timer = asyncio.timeout(None)
    cancelled = asyncio.Event()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            return approved()
        assert endpoint == "profile"
        if legacy and kwargs["cookies"]["SESSDATA"] != "old":
            return profile()
        # Windows can dispatch a timer one clock tick early. Deliver the real
        # timeout cancellation while the independent clock still reads 2 ms short.
        clock.return_value += manager.timeout - 0.002
        timer.reschedule(asyncio.get_running_loop().time())
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            cancelled.set()
        return profile()

    request.side_effect = platform
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "timeout", lambda delay: timer)
        attempt = await manager.dispatch("auth.start", {}, FIRST)
    await asyncio.wait_for(cancelled.wait(), 2)
    assert timer.expired()
    assert await manager.dispatch("auth.poll", attempt, FIRST) == {"status": "expired"}
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND
    assert (store.path.read_bytes() if store.path.exists() else None) == original


async def test_revoke_each_browser_without_touching_other_accounts_or_shutdown(desk, tmp_path):
    manager, request = desk
    await run(manager, request)
    await run(manager, request, device=OTHER)
    current = await manager.dispatch("auth.status", {}, FIRST)
    peer = next(d for d in current["devices"] if not d["current"])
    before = await manager.generation(OTHER)
    assert await manager.dispatch("auth.revoke", {"id": peer["id"]}, FIRST) == {"ok": True}
    assert await manager.dispatch("auth.status", {}, OTHER) == UNBOUND
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await manager.dispatch("auth.logout", {"clear": True}, OTHER)
    await run(manager, request, device=OTHER)
    assert await manager.generation(OTHER) != before
    assert await manager.generation(FIRST) == current["session_id"]
    assert await run(manager, request, mid=456, switch=True) == {"status": "verified"}
    assert (await manager.dispatch("auth.status", {}, FIRST))["account_id"] == "456"
    assert await manager.dispatch("auth.status", {}, OTHER) == UNBOUND
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, mid=123, device=OTHER)


async def test_logout_expiry_relogin_and_clear_are_distinct(desk, tmp_path, monkeypatch):
    manager, request = desk
    clear = Mock()
    monkeypatch.setattr(mcp_access, "clear_account", clear, raising=False)
    await run(manager, request)
    space = await manager.authorize(FIRST)
    initial = await manager.generation(FIRST)
    Session(tmp_path, AsyncMock()).expire_if_current("fake-ticket")
    expired = await manager.dispatch("auth.status", {}, FIRST)
    assert expired["trusted"] and not expired["logged_in"] and expired["session_id"] != initial
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await manager.authorize(FIRST)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, mid=456)
    await run(manager, request, ticket="relogin")
    assert (await manager.authorize(FIRST)) == space
    assert await manager.dispatch("auth.logout", {"clear": False}, FIRST) == {"ok": True}
    left = await manager.dispatch("auth.status", {}, FIRST)
    assert left["trusted"] and not left["logged_in"]
    assert left["session_id"] not in {expired["session_id"], initial}
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await manager.authorize(FIRST)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, mid=456, device=OTHER)
    clear.assert_not_called()
    await run(manager, request)
    await run(manager, request, device=OTHER)
    assert await manager.dispatch("auth.logout", {"clear": True}, FIRST) == {"ok": True}
    clear.assert_called_once_with(tmp_path, space)
    assert not Store(tmp_path).path.exists()
    for device in (FIRST, OTHER):
        assert await manager.dispatch("auth.status", {}, device) == UNBOUND


async def test_long_execution_allows_readback_but_blocks_identity_changes(desk, tmp_path):
    manager, request = desk
    await run(manager, request)
    space = await manager.authorize(FIRST)
    with Session(tmp_path, AsyncMock()).favorite_lease(space):
        assert await manager.authorize(FIRST) == space
        assert (await manager.dispatch("auth.status", {}, FIRST))["logged_in"]
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await manager.dispatch("auth.logout", {"clear": False}, FIRST)
    assert await manager.authorize(FIRST) == space


async def test_managing_identity_is_not_a_model_or_generic_parameter_api(desk):
    manager, request = desk
    with diagnostics.mcp_call(), pytest.raises(SuiError, match="ACCESS_DENIED"):
        await manager.dispatch("auth.start", {}, FIRST)
    for invalid in ("", FIRST.upper(), FIRST + "0", 1):
        with pytest.raises(SuiError, match="INVALID_REQUEST|ACCESS_DENIED"):
            await manager.dispatch("auth.start", {}, invalid)
    for data in ({"switch": 1}, {"url": "https://example.invalid/"}, {"device": FIRST}):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            await manager.dispatch("auth.start", data, FIRST)
    request.assert_not_called()


async def test_revocation_also_invalidates_a_pending_switch(desk):
    manager, request = desk
    await run(manager, request)
    await run(manager, request, device=OTHER)
    status = await manager.dispatch("auth.status", {}, FIRST)
    peer = next(row for row in status["devices"] if not row["current"])
    waiting = asyncio.Event()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            await waiting.wait()
            return approved()
        return profile(456)

    request.side_effect = platform
    old = await manager.dispatch("auth.start", {"switch": True}, OTHER)
    await manager.dispatch("auth.revoke", {"id": peer["id"]}, FIRST)
    waiting.set()
    with pytest.raises(SuiError, match="SESSION_BUSY|ACCESS_DENIED"):
        await poll(manager, old, OTHER)
    assert (await manager.dispatch("auth.status", {}, FIRST))["account_id"] == "123"
    assert await manager.dispatch("auth.status", {}, OTHER) == UNBOUND


async def test_old_page_cannot_clear_or_switch_a_newer_account(desk, monkeypatch):
    manager, request = desk
    clear = Mock()
    monkeypatch.setattr(mcp_access, "clear_account", clear, raising=False)
    await run(manager, request)
    old = await manager.generation(FIRST)
    await run(manager, request, switch=True, mid=456)
    current = await manager.dispatch("auth.status", {}, FIRST)
    for action, data in (
        ("auth.logout", {"clear": True}),
        ("auth.start", {"switch": True}),
        ("auth.revoke", {"id": current["devices"][0]["id"]}),
    ):
        with pytest.raises(SuiError, match="SESSION_BUSY|ACCESS_DENIED"):
            await manager.dispatch(action, data, FIRST, expected_generation=old)
    assert (await manager.dispatch("auth.status", {}, FIRST))["account_id"] == "456"
    clear.assert_not_called()


async def test_missing_seed_during_verification_does_not_silently_repartition(desk, tmp_path):
    manager, request = desk
    await run(manager, request)
    seed = tmp_path / "note-seed.dpapi"
    original = Store(tmp_path).path.read_bytes()

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return start()
        if endpoint == "qr_poll":
            return approved()
        seed.unlink()
        return profile()

    request.side_effect = platform
    with pytest.raises(SuiError, match="STORE_ERROR"):
        await poll(manager, await manager.dispatch("auth.start", {}, OTHER), OTHER)
    assert not seed.exists()
    assert Store(tmp_path).path.read_bytes() == original
    assert await manager.dispatch("auth.status", {}, OTHER) == UNBOUND


async def test_revocation_during_execution_does_not_change_the_account(desk, tmp_path):
    manager, request = desk
    await run(manager, request)
    await run(manager, request, device=OTHER)
    status = await manager.dispatch("auth.status", {}, FIRST)
    peer = next(row for row in status["devices"] if not row["current"])
    space = await manager.authorize(FIRST)
    with Session(tmp_path, AsyncMock()).favorite_lease(space):
        await manager.dispatch("auth.revoke", {"id": peer["id"]}, FIRST)
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            await manager.authorize(OTHER)
        assert await manager.authorize(FIRST) == space


@pytest.mark.parametrize("switch", [True, False])
async def test_failed_trust_write_does_not_install_the_candidate(
    desk, tmp_path, monkeypatch, switch
):
    manager, request = desk
    if switch:
        await run(manager, request)
    original = Store._seal

    def fail(path, data):
        if path.name == "trust.dpapi":
            raise SuiError("STORE_ERROR")
        original(path, data)

    monkeypatch.setattr(Store, "_seal", staticmethod(fail))
    with pytest.raises(SuiError, match="STORE_ERROR"):
        await run(manager, request, mid=456, switch=switch, ticket="rejected")
    if switch:
        assert Store(tmp_path).load().ticket == "fake-ticket"
        assert (await manager.dispatch("auth.status", {}, FIRST))["account_id"] == "123"
    else:
        assert not Store(tmp_path).path.exists()
        assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND


async def test_linux_vault_parallel_browser_onboarding_allows_only_one_winner(
    desk, tmp_path, monkeypatch
):
    monkeypatch.setattr("suibili.auth.storage._PLATFORM", "linux")
    manager, request = desk
    count = 0
    resume_first = asyncio.Event()

    async def platform(method, endpoint, **kwargs):
        nonlocal count
        if endpoint == "qr_start":
            count += 1
            return reply({"url": "https://passport.bilibili.com/scan", "qrcode_key": str(count)})
        if endpoint == "qr_poll":
            if kwargs["params"]["qrcode_key"] == "1":
                await resume_first.wait()
                return approved("late")
            return approved("winner")
        return profile(123 if kwargs["cookies"]["SESSDATA"] == "late" else 456)

    request.side_effect = platform
    first = await manager.dispatch("auth.start", {}, FIRST)
    second = await manager.dispatch("auth.start", {}, OTHER)
    assert await poll(manager, second, OTHER) == {"status": "verified"}
    resume_first.set()
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await poll(manager, first, FIRST)
    assert await manager.dispatch("auth.status", {}, FIRST) == UNBOUND
    restarted = Identity(tmp_path, transport=AsyncMock())
    assert (await restarted.dispatch("auth.status", {}, OTHER))["account_id"] == "456"
    assert Store(tmp_path).load().ticket == "winner"
    await restarted.close()


@pytest.mark.parametrize("switch", [False, True])
async def test_completed_scan_is_not_expired_just_because_owner_returns_late(
    desk, monkeypatch, switch
):
    manager, request = desk
    clock = Mock(return_value=1_000)
    monkeypatch.setattr("suibili.web.identity.monotonic", clock)
    if switch:
        await run(manager, request)
    request.side_effect = [start(), approved("on-time"), profile(456)]
    attempt = await manager.dispatch("auth.start", {"switch": switch}, FIRST)
    # The tab remained suspended until well after the QR deadline.
    clock.return_value += 300
    assert await manager.dispatch("auth.poll", attempt, OTHER) == {"status": "expired"}
    # Starting another browser's challenge must not discard our completed result.
    assert await run(manager, request, device=OTHER, mid=456) == {"status": "verified"}
    assert await manager.dispatch("auth.poll", attempt, FIRST) == {"status": "verified"}
    assert (await manager.dispatch("auth.status", {}, FIRST))["account_id"] == "456"


@pytest.mark.parametrize("cause", ["revoke", "logout", "relogin", "replace", "restart"])
async def test_completed_scan_receipt_matches_only_the_login_that_was_bound(desk, tmp_path, cause):
    manager, request = desk
    request.side_effect = [start(), approved(), profile()]
    attempt = await manager.dispatch("auth.start", {}, FIRST)
    assert await poll(manager, attempt) == {"status": "verified"}
    if cause == "revoke":
        own = (await manager.dispatch("auth.status", {}, FIRST))["devices"][0]
        await manager.dispatch("auth.revoke", {"id": own["id"]}, FIRST)
    elif cause == "logout":
        await manager.dispatch("auth.logout", {"clear": False}, FIRST)
    elif cause == "relogin":
        cli = Session(tmp_path, AsyncMock())
        cli.transport.request.side_effect = [start(), approved("another"), profile()]
        await cli.login(lambda _: None)
    elif cause == "replace":
        request.side_effect = [start(), reply({"code": 86038})]
        await manager.dispatch("auth.start", {}, FIRST)
    else:
        await manager.close()
        manager = Identity(tmp_path, transport=AsyncMock())
    assert await manager.dispatch("auth.poll", attempt, FIRST) == {"status": "expired"}
    await manager.close()


async def test_only_owner_clear_releases_account_for_fresh_onboarding(desk, tmp_path, monkeypatch):
    manager, request = desk
    clear = Mock()
    monkeypatch.setattr(mcp_access, "clear_account", clear)
    await run(manager, request)
    original = await manager.authorize(FIRST)
    generation = await manager.generation(FIRST)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await manager.dispatch(
            "auth.logout", {"clear": True}, OTHER, expected_generation=generation
        )
    clear.assert_not_called()
    await manager.dispatch("auth.logout", {"clear": False}, FIRST)
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await manager.dispatch("auth.logout", {"clear": True}, FIRST)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, device=OTHER, mid=456)
    await run(manager, request)
    await run(manager, request, device=OTHER)
    await manager.dispatch(
        "auth.logout", {"clear": True}, FIRST, expected_generation=await manager.generation(FIRST)
    )
    clear.assert_called_once_with(tmp_path, original)
    await manager.close()

    network = AsyncMock()
    fresh = Identity(tmp_path, transport=network)
    try:
        for device in (FIRST, OTHER):
            assert await fresh.dispatch("auth.status", {}, device) == UNBOUND
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            await fresh.dispatch("auth.start", {"switch": True}, FIRST)
        # No old identity to switch: normal owner-verified login is sufficient.
        assert await run(fresh, network.request, mid=456) == {"status": "verified"}
        assert await fresh.authorize(FIRST) != original
        with pytest.raises(SuiError, match="ACCESS_DENIED"):
            await run(fresh, network.request, device=OTHER)
        await run(fresh, network.request, switch=True)
        assert await fresh.authorize(FIRST) == original  # Original note partition preserved.
        assert await fresh.dispatch("auth.status", {}, OTHER) == UNBOUND
        clear.assert_called_once_with(tmp_path, original)
    finally:
        await fresh.close()


async def test_failed_clear_does_not_release_account(desk, monkeypatch):
    manager, request = desk
    await run(manager, request)
    original = await manager.authorize(FIRST)
    monkeypatch.setattr(mcp_access, "clear_account", Mock(side_effect=SuiError("STORE_ERROR")))
    with pytest.raises(SuiError, match="STORE_ERROR"):
        await manager.dispatch("auth.logout", {"clear": True}, FIRST)
    with pytest.raises(SuiError, match="ACCESS_DENIED"):
        await run(manager, request, device=OTHER, mid=456)
    assert await manager.authorize(FIRST) == original
