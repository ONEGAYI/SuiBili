"""Offline note partitioning with synthetic sessions, including pre-0.5 credentials."""

import os
import re
from contextlib import contextmanager
from unittest.mock import AsyncMock

import httpx
import pytest

from suibili.auth import Session, storage
from suibili.contracts import SuiError

_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows user DPAPI")
_OWNER = 861234567890
_P2 = {"cid": 7802, "page": 2, "owner": {"mid": 7654321}}


def _reply(data, ticket=None):
    headers = []
    if ticket:
        headers = [("set-cookie", f"SESSDATA={ticket}"), ("set-cookie", "bili_jct=test-csrf")]
    return httpx.Response(
        200,
        request=httpx.Request("GET", "https://example.invalid"),
        json={"code": 0, "data": data},
        headers=headers,
    )


async def _login(session, mid, ticket):
    session.transport.request.side_effect = [
        _reply({"url": "https://passport.bilibili.com/scan", "qrcode_key": "test"}),
        _reply({"code": 0, "refresh_token": "test-refresh"}, ticket),
        _reply({"isLogin": True, "mid": mid, **_P2}),
    ]
    await session.login(lambda _: None)
    session.transport.request.reset_mock()


def _legacy(home):
    payload = b'{"ticket":"old-ticket","csrf":"test-csrf","refresh_token":"old","checked_at":1.0}'
    (home / "session.dpapi").write_bytes(
        storage.win32crypt.CryptProtectData(payload, "SuiBili", None, None, None, 1)
    )


async def test_guest_never_gets_an_account_directory(tmp_path):
    session = Session(tmp_path, AsyncMock())
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await session.note_space(allow_lookup=True)
    session.transport.request.assert_not_called()
    assert not list(tmp_path.iterdir())


@_WINDOWS
async def test_partition_follows_reader_not_video_author_or_ticket(tmp_path):
    session = Session(tmp_path, AsyncMock())
    await _login(session, _OWNER, "reader-a")
    space = await session.note_space(expected_ticket="reader-a")
    assert re.fullmatch("account-[a-z0-9]+", space)
    assert all(value not in space for value in (str(_OWNER), "reader-a", "test-refresh"))
    assert await session.status() == {"logged_in": True, "remote_valid": None}
    session.transport.request.assert_not_called()
    session.logout()
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await session.note_space()
    await _login(session, _OWNER + 1, "reader-b")
    assert await session.note_space() != space
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await session.note_space(allow_lookup=True, expected_ticket="reader-a")
    session.transport.request.assert_not_called()
    await _login(session, _OWNER, "reader-a-again")
    assert await Session(tmp_path, AsyncMock()).note_space() == space


@_WINDOWS
async def test_logout_before_lock_reports_ticket_race(tmp_path, monkeypatch):
    _legacy(tmp_path)
    session = Session(tmp_path, AsyncMock())
    original = storage.Store.locked

    @contextmanager
    def locked_after_logout(store):
        with original(store):
            store.path.unlink()
            yield

    monkeypatch.setattr(storage.Store, "locked", locked_after_logout)
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await session.note_space(expected_ticket="old-ticket")
    session.transport.request.assert_not_called()


@_WINDOWS
async def test_bind_old_credentials_exactly_once_and_only_on_request(tmp_path):
    _legacy(tmp_path)
    session = Session(tmp_path, AsyncMock())
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await session.note_space()
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await session.note_space(allow_lookup="false")
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await session.note_space(allow_lookup=True, expected_ticket="stale")
    session.transport.request.assert_not_called()
    session.transport.request.return_value = _reply({"isLogin": True, "mid": _OWNER})
    space = await session.note_space(allow_lookup=True, expected_ticket="old-ticket")
    assert await session.note_space(allow_lookup=True) == space
    assert await Session(tmp_path, AsyncMock()).note_space() == space
    session.transport.request.assert_awaited_once_with(
        "GET", "profile", cookies={"SESSDATA": "old-ticket"}
    )
    await _login(session, _OWNER, "rotated")
    assert await session.note_space() == space


@_WINDOWS
@pytest.mark.parametrize("mid", [False, 0, -1, 1.5, str(_OWNER), None])
async def test_no_partition_for_unknown_identity(tmp_path, mid):
    _legacy(tmp_path)
    session = Session(tmp_path, AsyncMock())
    session.transport.request.return_value = _reply({"isLogin": True, "mid": mid, **_P2})
    with pytest.raises(SuiError, match="AUTH_RESPONSE_INVALID"):
        await session.note_space(allow_lookup=True)
    with pytest.raises(SuiError, match="LOGIN_REQUIRED"):
        await session.note_space()


@_WINDOWS
async def test_expired_session_cannot_read_a_known_space(tmp_path):
    session = Session(tmp_path, AsyncMock())
    await _login(session, _OWNER, "expired")
    session.transport.request.side_effect = [_reply({"isLogin": False})]
    assert (await session.status(verify=True))["remote_valid"] is False
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await session.note_space(allow_lookup=True)
    assert session.transport.request.await_count == 1


@_WINDOWS
async def test_expire_if_current_blocks_offline_notes_and_is_idempotent(tmp_path, monkeypatch):
    session = Session(tmp_path, AsyncMock())
    await _login(session, _OWNER, "reader-a")
    ticket = (await session.cookies(refresh=False))["SESSDATA"]
    assert await session.note_space()
    session.expire_if_current(ticket)
    with pytest.raises(SuiError, match="SESSION_EXPIRED"):
        await Session(tmp_path, AsyncMock()).note_space()
    monkeypatch.setattr(storage.Store, "save", lambda *_: pytest.fail("duplicate write"))
    session.expire_if_current(ticket)
    session.transport.request.assert_not_called()


@_WINDOWS
async def test_expire_if_current_ignores_late_replies_after_switch_and_logout(tmp_path):
    old = Session(tmp_path, AsyncMock())
    await _login(old, _OWNER, "reader-a")
    current = Session(tmp_path, AsyncMock())
    await _login(current, _OWNER + 1, "reader-b")
    space = await current.note_space()
    old.expire_if_current("reader-a")
    assert await current.note_space() == space
    current.logout()
    old.expire_if_current("reader-b")
    assert not (tmp_path / "session.dpapi").exists()
    old.transport.request.assert_not_called()


@_WINDOWS
async def test_refresh_preserves_partition_without_new_profile_query(tmp_path, monkeypatch):
    session = Session(tmp_path, AsyncMock())
    await _login(session, _OWNER, "before")
    space = await session.note_space()
    monkeypatch.setattr("suibili.auth.session.time", lambda: 5_000_000_000)
    session.transport.request.side_effect = [
        _reply({"refresh": True, "timestamp": 1700000000000}),
        httpx.Response(200, text='<div id="1-name">proof</div>'),
        _reply({"refresh_token": "new"}, ticket="after"),
        _reply(None),
    ]
    assert await session.cookies() == {"SESSDATA": "after"}
    assert await session.note_space(expected_ticket="after") == space
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        await session.note_space(expected_ticket="before")
    assert session.transport.request.await_count == 4
