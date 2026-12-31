"""No accounts: scripted transport, fake secrets, per-test temporary profiles."""

import asyncio
import os
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from suibili.auth import Session, storage
from suibili.contracts import SuiError


def response(data=None, *, code=0, ticket=None):
    headers = []
    if ticket:
        headers = [("set-cookie", f"SESSDATA={ticket}"), ("set-cookie", f"bili_jct=jct-{ticket}")]
    return httpx.Response(
        200,
        request=httpx.Request("GET", "https://example.invalid"),
        json={"code": code, "data": data},
        headers=headers,
    )


QR = "https://passport.bilibili.com/h5-app/passport/login/scan?key=test-only"
ACCOUNT_QR = (
    "https://account.bilibili.com/h5/account-h5/auth/scan-web"
    "?navhide=1&callback=close&qrcode_key=volatile&from=main-fe-header"
)


def login_responses():
    return [
        response({"url": QR, "qrcode_key": "volatile"}),
        response({"code": 0, "refresh_token": "test-refresh"}, ticket="test-ticket"),
        response({"isLogin": True, "mid": 42, "uname": "private-name"}),
    ]


@pytest.fixture
def session(tmp_path):
    transport = AsyncMock()
    return Session(tmp_path, transport), transport.request


@pytest.mark.asyncio
async def test_guests_create_nothing_and_never_contact_the_account_api(session, tmp_path):
    auth, request = session
    assert await auth.status(verify=True) == {"logged_in": False, "remote_valid": None}
    assert await auth.cookies() == {}
    auth.logout()
    request.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_no_plaintext_fallback(monkeypatch, session, tmp_path):
    auth, request = session
    monkeypatch.setattr(storage, "_PLATFORM", "win32")
    monkeypatch.setattr(storage, "win32crypt", None)
    with pytest.raises(SuiError, match="STORE_UNAVAILABLE"):
        await auth.login(pytest.fail)
    request.assert_not_called()
    assert not list(tmp_path.iterdir())


windows = pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")


@windows
@pytest.mark.asyncio
@pytest.mark.parametrize("login_url", [QR, ACCOUNT_QR])
async def test_dpapi_session_roundtrip_login_verify_and_logout(
    session, tmp_path, monkeypatch, login_url
):
    auth, request = session
    _, accepted, profile = login_responses()
    start = response({"url": login_url, "qrcode_key": "volatile"})
    request.side_effect = [
        start,
        response({"code": 86101}),
        response({"code": 86090}),
        accepted,
        profile,
        profile,
    ]
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    seen = []
    scanned = []
    assert (
        await auth.login(seen.append, on_scanned=lambda: scanned.append(request.await_count))
        is None
    )
    assert scanned == [3]
    assert seen == [login_url]
    assert request.await_args_list[1].kwargs["params"] == {"qrcode_key": "volatile"}
    assert request.await_args_list[4].kwargs["cookies"] == {"SESSDATA": "test-ticket"}
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "note-seed.dpapi",
        "session.dpapi",
        "session.lock",
    ]
    sealed = (tmp_path / "session.dpapi").read_bytes()
    for marker in (b"test-ticket", b"test-refresh", b"volatile", b"private-name"):
        assert marker not in sealed
    reopened = Session(tmp_path, auth.transport)
    assert await reopened.status() == {"logged_in": True, "remote_valid": None}
    assert await reopened.status(verify=True) == {"logged_in": True, "remote_valid": True}
    assert await reopened.cookies() == {"SESSDATA": "test-ticket"}
    reopened.logout()
    assert await auth.cookies() == {}
    assert request.await_count == 6
    assert not (tmp_path / "session.dpapi").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        ACCOUNT_QR.replace("https:", "http:"),
        ACCOUNT_QR.replace(".com/", ".com.example.org/"),
        ACCOUNT_QR.replace("account.", "user@account."),
        ACCOUNT_QR.replace("scan-web", "other"),
        ACCOUNT_QR.replace("volatile", "different"),
        ACCOUNT_QR + "&qrcode_key=volatile",
        ACCOUNT_QR.replace("qrcode_key", "not_a_key"),
    ],
)
async def test_untrusted_qr_never_displayed_or_polled(session, url):
    auth, request = session
    request.return_value = response({"url": url, "qrcode_key": "volatile"})
    with pytest.raises(SuiError, match="AUTH_RESPONSE_INVALID"):
        await auth.login(pytest.fail)
    assert request.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad,expected",
    [
        (
            [response({"url": "https://example.org/", "qrcode_key": "private"})],
            "AUTH_RESPONSE_INVALID",
        ),
        ([login_responses()[0], response({"code": 86038})], "LOGIN_EXPIRED"),
        ([login_responses()[0], response({"code": 0, "refresh_token": "private"})], "LOGIN_FAILED"),
        ([*login_responses()[:2], response({"isLogin": False})], "LOGIN_FAILED"),
        ([*login_responses()[:2], response(None, code=-101)], "LOGIN_FAILED"),
    ],
)
async def test_invalid_login_does_not_replace_session(session, bad, expected):
    auth, request = session
    request.side_effect = login_responses() + bad
    await auth.login(lambda _: None)
    with pytest.raises(SuiError) as exc:
        await auth.login(lambda _: None)
    assert str(exc.value) == expected
    assert await auth.cookies() == {"SESSDATA": "test-ticket"}


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [False, 0.0, 86038.0])
async def test_non_integer_poll_code_is_never_a_login_result(session, code):
    auth, request = session
    start, _, profile = login_responses()
    request.side_effect = [
        start,
        response({"code": code, "refresh_token": "test-refresh"}, ticket="test-ticket"),
        profile,
    ]
    with pytest.raises(SuiError, match="LOGIN_FAILED"):
        await auth.login(lambda _: None)
    assert request.await_count == 2
    assert await auth.cookies() == {}


@pytest.mark.asyncio
async def test_malformed_auth_code_cannot_mark_session_expired(session):
    auth, request = session
    request.side_effect = login_responses() + [response(None, code=-101.0)]
    await auth.login(lambda _: None)
    with pytest.raises(SuiError, match="AUTH_RESPONSE_INVALID"):
        await auth.status(verify=True)
    assert await auth.cookies() == {"SESSDATA": "test-ticket"}


@pytest.mark.asyncio
async def test_login_timeout_releases_lock_without_persisting_pending_key(session, tmp_path):
    auth, request = session
    request.side_effect = [login_responses()[0], response({"code": 86101})]
    with pytest.raises(SuiError, match="LOGIN_TIMEOUT"):
        await auth.login(lambda _: None, timeout=0.02)
    auth.logout()
    assert not (tmp_path / "session.dpapi").exists()


@pytest.mark.parametrize("cause", ["timer", "deadline", "window"])
async def test_late_cli_scan_cannot_replace_the_old_login(session, tmp_path, monkeypatch, cause):
    auth, request = session
    request.side_effect = login_responses()
    await auth.login(lambda _: None)
    original = storage.Store(tmp_path).path.read_bytes()

    clock = Mock(return_value=1_000)
    monkeypatch.setattr("suibili.auth.session.monotonic", clock)
    timer = asyncio.timeout(None)

    async def platform(method, endpoint, **kwargs):
        if endpoint == "qr_start":
            return login_responses()[0]
        if endpoint == "qr_poll":
            return response({"code": 0, "refresh_token": "refresh"}, ticket="late")
        assert endpoint == "profile"
        if cause == "deadline":
            clock.return_value += 180
        else:
            if cause == "timer":
                timer.reschedule(asyncio.get_running_loop().time())
            else:
                asyncio.current_task().cancel()
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                pass  # The transport returns a valid profile despite cancellation.
        return response({"isLogin": True, "mid": 456})

    request.side_effect = platform
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "timeout", lambda delay: timer)
        login = asyncio.create_task(auth.login(lambda _: None))
        if cause == "window":
            with pytest.raises(asyncio.CancelledError):
                await login
        else:
            with pytest.raises(SuiError, match="^LOGIN_TIMEOUT$"):
                await login
    assert storage.Store(tmp_path).path.read_bytes() == original


@pytest.mark.asyncio
async def test_busy_session_does_not_allow_second_writer(session, tmp_path):
    auth, request = session
    request.side_effect = login_responses() + login_responses()
    await auth.login(lambda _: None)
    other = Session(tmp_path, auth.transport)

    def logout_during_scan(_):
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            other.logout()

    await auth.login(logout_during_scan)
    other.logout()
    assert await auth.cookies() == {}


@pytest.mark.asyncio
async def test_corrupt_store_preserved_even_on_logout_or_new_login(session, tmp_path):
    auth, request = session
    (tmp_path / "session.dpapi").write_bytes(b"not a protected secret")
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        await auth.cookies()
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        auth.logout()
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        await auth.login(pytest.fail)
    request.assert_not_called()
    assert (tmp_path / "session.dpapi").read_bytes() == b"not a protected secret"


@pytest.mark.parametrize("mid", [None, False, True, 0, -1, "42", 1.0])
async def test_login_requires_a_verified_positive_integer_mid(session, mid):
    auth, request = session
    request.side_effect = [*login_responses()[:2], response({"isLogin": True, "mid": mid})]
    with pytest.raises(SuiError, match="AUTH_RESPONSE_INVALID"):
        await auth.login(lambda _: None)
    assert await auth.cookies() == {}


async def test_acknowledged_account_change_invalidates_old_lease_but_not_readers(session, tmp_path):
    auth, request = session
    request.side_effect = login_responses() + login_responses()
    await auth.login(lambda _: None)
    original = storage.Store(tmp_path).load()
    assert original.session_id and original.note_space
    with auth.favorite_lease(original.note_space, session_id=original.session_id):
        assert await auth.note_space() == original.note_space
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            Session(tmp_path, request).logout()
    auth.logout()
    await auth.login(lambda _: None)
    assert storage.Store(tmp_path).load().session_id != original.session_id
    with (
        pytest.raises(SuiError, match="SESSION_BUSY"),
        auth.favorite_lease(original.note_space, session_id=original.session_id),
    ):
        pytest.fail("stale lease")


@pytest.mark.asyncio
async def test_explicit_negative_profile_blocks_followup_use(session):
    auth, request = session
    request.side_effect = login_responses() + [response(None, code=-101)]
    await auth.login(lambda _: None)
    assert await auth.status(verify=True) == {"logged_in": False, "remote_valid": False}
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await auth.cookies()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [-400, False, 0.0])
async def test_refresh_rotates_atomically_and_retries_confirmation(session, monkeypatch, code):
    auth, request = session
    request.side_effect = login_responses() + [
        response({"refresh": True, "timestamp": 1700000000000}),
        httpx.Response(200, text='<div id="1-name">refresh-proof</div>'),
        response({"refresh_token": "new-token"}, ticket="new-ticket"),
        response(None, code=code),
        response(None),
    ]
    await auth.login(lambda _: None)
    original = auth._store.load()
    monkeypatch.setattr("suibili.auth.session.time", lambda: 5_000_000_000)
    with pytest.raises(SuiError, match="CONFIRM_FAILED"):
        await auth.cookies()
    reopened = Session(auth._store.path.parent, auth.transport)
    auth.expire_if_current("test-ticket")
    assert await reopened.cookies() == {"SESSDATA": "new-ticket"}
    assert original.session_id and reopened._store.load().session_id == original.session_id
    calls = request.await_args_list
    assert [c.args[1].split(":")[0] for c in calls[3:]] == [
        "cookie_info",
        "correspond",
        "refresh",
        "confirm",
        "confirm",
    ]
    assert len(calls[4].args[1].split(":")[1]) == 256
    assert calls[5].kwargs["data"]["refresh_csrf"] == "refresh-proof"
    assert calls[6].kwargs["cookies"]["SESSDATA"] == "new-ticket"
    assert calls[7].kwargs["data"] == {"csrf": "jct-new-ticket", "refresh_token": "test-refresh"}


@pytest.mark.asyncio
async def test_unsuccessful_check_is_not_cached_as_fresh(session, monkeypatch):
    auth, request = session
    request.side_effect = login_responses() + [
        response(None, code=-352),
        response({"refresh": False}),
    ]
    await auth.login(lambda _: None)
    monkeypatch.setattr("suibili.auth.session.time", lambda: 5_000_000_000)
    with pytest.raises(SuiError, match="REFRESH_FAILED"):
        await auth.cookies()
    assert await auth.cookies() == {"SESSDATA": "test-ticket"}
    assert await auth.cookies() == {"SESSDATA": "test-ticket"}
    assert request.await_count == 5


async def test_recovery_after_a_long_outage_only_confirms(session, tmp_path):
    auth, request = session
    request.side_effect = login_responses()
    await auth.login(lambda _: None)
    store = storage.Store(tmp_path)
    with store.locked():
        state = store.load()
        state.pending_confirmation = "fake-old-refresh"
        state.checked_at = 1
        store.save(state)
    reopened = Session(tmp_path, AsyncMock())
    reopened.transport.request.side_effect = [response(None)]
    assert await reopened.cookies() == {"SESSDATA": "test-ticket"}
    assert reopened.transport.request.await_count == 1
    assert reopened.transport.request.await_args.args == ("POST", "confirm")
    assert store.load().pending_confirmation is None


async def test_account_check_cannot_silently_accept_a_different_mid(session):
    auth, request = session
    request.side_effect = login_responses() + [response({"isLogin": True, "mid": 456})]
    await auth.login(lambda _: None)
    original = await auth.note_space()
    with pytest.raises(SuiError, match="AUTH_RESPONSE_INVALID"):
        await auth.status(verify=True)
    assert await auth.note_space() == original


async def test_old_reader_cannot_expire_a_later_login_even_when_the_ticket_matches(
    session, tmp_path
):
    auth, request = session
    request.side_effect = login_responses() + login_responses()
    await auth.login(lambda _: None)
    old_reader = Session(tmp_path, AsyncMock())
    ticket = (await old_reader.cookies(refresh=False))["SESSDATA"]
    auth.logout()
    await auth.login(lambda _: None)
    old_reader.expire_if_current(ticket)
    assert await auth.cookies(refresh=False) == {"SESSDATA": ticket}


async def test_stale_favorite_confirmation_after_logout_has_no_lease(session):
    auth, request = session
    request.side_effect = login_responses()
    await auth.login(lambda _: None)
    space = await auth.note_space()
    auth.logout()
    with pytest.raises(SuiError, match="SESSION_BUSY"), auth.favorite_lease(space):
        pytest.fail("logged out")
