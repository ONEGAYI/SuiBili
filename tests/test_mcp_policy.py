"""Exercise the model-visible boundary with independent hosts and synthetic accounts."""

import asyncio
import sys
from types import ModuleType
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from suibili import app, favorites, mcp_access, server
from suibili.auth.storage import Credentials, Store
from suibili.contracts import SuiError

ACCOUNT = "account-" + "3" * 32
OTHER = "account-" + "4" * 32
HOST = "a" * 64
FAV = "favorites"
PRIVATE = "favorites_private"
PROPOSE = "favorite_proposals"
REQUEST = dict(scope=PRIVATE, reason="查本人指定的课程收藏", consent=True)


def login(path, account=ACCOUNT, *, expired=False):
    session = Credentials(
        ticket="fixture-" + uuid4().hex,
        csrf="test-only",
        refresh_token="test-only",
        checked_at=1,
        note_space=account,
        expired=expired,
    )
    Store(path).save(session)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    for key in ("CLIENT", "NAME", "ACCESS", "LIMIT"):
        monkeypatch.delenv("SUIBILI_MCP_" + key, raising=False)
    login(tmp_path)
    monkeypatch.setattr(app.Api, "get", AsyncMock(side_effect=AssertionError("no network")))
    return tmp_path


def connect(key=HOST, scopes=(FAV,), *, limit=None):
    # An MCP host supplies these at process start; the model cannot change them.
    with pytest.MonkeyPatch.context() as env, mcp_access.override(frozenset(scopes)):
        env.setenv("SUIBILI_MCP_CLIENT", key)
        env.setenv("SUIBILI_MCP_NAME", "同名宿主")
        if limit is not None:
            env.setenv("SUIBILI_MCP_LIMIT", limit)
        return server.make_server()


async def web(action="list", account=ACCOUNT, **data):
    from suibili.web.access import dispatch

    return await dispatch("access." + action, data, account)


async def call(service, name, **args):
    response = await service.call_tool("bili_" + name, args)
    if isinstance(response, tuple):
        blocks, structured = response
    else:
        blocks, structured = response.content, response.structuredContent
    assert HOST not in str(blocks) and ACCOUNT not in str(structured)
    return structured


async def enroll(*grants, limit=None):
    client = connect(limit=limit)
    row = (await web())["clients"][0]
    assert (await web("update", id=row["id"], grants=list(grants))) == {"ok": True}
    return client, row["id"]


async def test_binding_is_host_only_and_invalid_identity_never_inherits_startup(home, monkeypatch):
    monkeypatch.setenv("SUIBILI_MCP_ACCESS", "favorites,history")
    legacy = server.make_server()
    tools = {t.name for t in await legacy.list_tools()}
    assert not any(t.startswith(("bili_fav_", "bili_access_")) for t in tools)
    assert (await call(legacy, "doctor"))["mcp_access"] == ["history", FAV]
    anonymous = connect()
    schema = {t.name: t.inputSchema for t in await anonymous.list_tools()}
    assert {"bili_access_request", "bili_access_status", "bili_fav_propose"} <= set(schema)
    for tool in schema.values():
        assert {"actor", "client_id", "binding", "grants", "approve"}.isdisjoint(tool["properties"])
    assert (await call(anonymous, "doctor"))["mcp_access"] == []
    row = (await web())["clients"][0]
    assert row["grants"] == [FAV] and row["effective"] == [] and not row["registered"]
    assert HOST not in str(row)
    await web("update", id=row["id"], grants=[FAV, PROPOSE])
    info = await call(anonymous, "doctor")
    assert info["mcp_access"] == [FAV, PROPOSE] and row["id"] not in str(info)
    for bad in ("", "invalid", row["id"], "f" * 64):
        assert (await call(connect(bad), "doctor"))["mcp_access"] == []
    monkeypatch.setenv("SUIBILI_MCP_NAME", row["name"])
    assert (await call(server.make_server(), "doctor"))["mcp_access"] == []
    assert mcp_access.effective() == []


async def test_direct_grants_and_clear_survive_restart_without_reimport_or_account_leak(home):
    primary, cid = await enroll(FAV, PRIVATE, PROPOSE)
    other = connect("b" * 64, [FAV, PRIVATE, PROPOSE])
    assert (await call(other, "doctor"))["mcp_access"] == []
    same = connect(scopes=("history",))
    assert (await call(same, "doctor"))["mcp_access"] == [FAV, PRIVATE, PROPOSE]
    login(home, OTHER)
    assert (await call(primary, "doctor"))["mcp_access"] == []
    await web("update", OTHER, id=cid, grants=["notes"])
    login(home)
    assert (await call(primary, "doctor"))["mcp_access"] == [FAV, PRIVATE, PROPOSE]
    await call(primary, "access_request", scope="notes", reason="读笔记", consent=True)
    mcp_access.clear_account(home, ACCOUNT)
    assert (await call(primary, "doctor"))["mcp_access"] == []
    assert (await call(connect(scopes=[FAV, PRIVATE]), "doctor"))["mcp_access"] == []
    result = await web()
    assert result["clients"][0]["registered"] and not result["requests"]
    login(home, OTHER)
    assert (await call(primary, "doctor"))["mcp_access"] == ["notes"]
    login(home, OTHER, expired=True)
    assert (await call(primary, "list", source=FAV))["error"] == "SESSION_EXPIRED"
    Store(home).clear()
    assert (await call(primary, "list", source=FAV))["error"] == "LOGIN_REQUIRED"
    assert (await call(primary, "help"))["topic"] == "start"


async def test_request_owned_deduped_and_observed_in_same_connection(home):
    service, cid = await enroll(FAV)
    assert (await call(service, "access_request", **dict(REQUEST, consent=False)))["error"]
    assert not (await web())["requests"]
    first, second = await asyncio.gather(
        *(call(service, "access_request", **REQUEST) for _ in range(2))
    )
    assert first["status"] == "pending" and first["id"] == second["id"]
    rid = first["id"]
    rows = (await web())["requests"]
    assert len(rows) == 1 and rows[0]["client_id"] == cid
    assert rows[0]["scope"] == PRIVATE and rows[0]["reason"] == REQUEST["reason"]
    twin = connect("b" * 64)
    await web("update", id=(await web())["clients"][1]["id"], grants=[FAV])
    unknown = await call(twin, "access_status", request_id=rid)
    assert unknown == await call(twin, "access_status", request_id=uuid4().hex)
    assert unknown["error"] == "INVALID_REQUEST"
    assert (await call(connect(), "access_status", request_id=rid))["status"] == "pending"
    assert (await call(service, "access_status", request_id=rid, wait_ms=5))["status"] == "pending"
    waiting = asyncio.create_task(call(service, "access_status", request_id=rid, wait_ms=2500))
    await asyncio.sleep(0.02)
    assert await web("decide", id=rid, approve=True) == {"ok": True}
    reply = await waiting
    assert reply["status"] == "approved" and reply["effective"]
    assert (await call(service, "doctor"))["mcp_access"] == [FAV, PRIVATE]
    assert (await call(twin, "doctor"))["mcp_access"] == [FAV]
    await web("update", id=cid, grants=[FAV])
    reply = await call(service, "access_status", request_id=rid)
    assert reply["status"] == "approved" and not reply["effective"]
    assert "error" in await call(service, "access_status", request_id=rid, wait_ms=30001)


async def test_private_hint_once_per_status_and_connection_then_silent_after_denial(
    home, monkeypatch
):
    client, cid = await enroll(FAV)

    async def empty(**args):
        scope = "including_private" if PRIVATE in mcp_access.effective() else "public_only"
        return {"items": [], "favorites_scope": scope}

    lookup = AsyncMock(side_effect=empty)
    monkeypatch.setattr(app, "list_videos", lookup)
    monkeypatch.setattr(app, "discover", lookup)
    pages = await asyncio.gather(
        call(client, "list", source=FAV),
        call(client, "search", scopes=[FAV]),
    )
    assert all(p["favorites_scope"] == "public_only" for p in pages)
    assert sum("hint" in p for p in pages) == 1
    assert "hint" in await call(connect(), "list", source=FAV)
    assert "hint" not in await call(connect(), "search", scopes=[FAV], public_only=True)
    assert lookup.await_args.kwargs["public_only"] is True
    await call(client, "list", source=FAV, public_only=True)
    assert lookup.await_args.kwargs["public_only"] is True
    await web("update", id=cid, grants=[FAV, PRIVATE])
    assert await call(client, "list", source=FAV) == {
        "items": [],
        "favorites_scope": "including_private",
    }
    await web("update", id=cid, grants=[FAV])
    assert "hint" in await call(client, "list", source=FAV)
    rid = (await call(client, "access_request", **REQUEST))["id"]
    assert "hint" not in await call(connect(), "list", source=FAV)
    await web("decide", id=rid, approve=False)
    assert (await call(client, "access_request", **REQUEST))["status"] == "rejected"
    assert len((await web())["requests"]) == 1
    assert "hint" not in await call(connect(), "list", source=FAV)


async def test_revoke_and_regrant_during_read_discards_result_and_rotates_generation(
    home, monkeypatch
):
    client, cid = await enroll(FAV, PRIVATE)
    started, finish = asyncio.Event(), asyncio.Event()
    observed = []

    async def slow(**args):
        observed.append((mcp_access.actor(), mcp_access.generation()))
        started.set()
        await finish.wait()
        return {"items": [{"title": "private-title"}]}

    monkeypatch.setattr(app, "list_videos", slow)
    in_flight = asyncio.create_task(call(client, "list", source=FAV))
    await asyncio.wait_for(started.wait(), 1)
    await web("update", id=cid, grants=[FAV])
    await web("update", id=cid, grants=[FAV, PRIVATE])
    finish.set()
    response = await in_flight
    assert response["error"] == "ACCESS_DENIED" and "private-title" not in str(response)
    await call(client, "list", source=FAV)
    login(home)
    await call(connect(), "list", source=FAV)
    assert len({a for a, _ in observed}) == 1 and len({g for _, g in observed}) == 3
    assert mcp_access.actor() is None


async def test_unregistered_actor_not_upgraded_and_cannot_submit_out_of_scope(home, monkeypatch):
    guard = ModuleType("suibili.favorite_access")
    guard.check_changes = AsyncMock()
    monkeypatch.setitem(sys.modules, guard.__name__, guard)
    seen = []

    async def submit(*args, **kwargs):
        assert guard.check_changes.await_count
        seen.append(mcp_access.actor())
        return {"id": uuid4().hex, "status": "pending"}

    enqueue = AsyncMock(side_effect=submit)
    monkeypatch.setattr(favorites, "propose", enqueue)
    change = dict(bvid="BV0000000001", target=15, action="add", reason="课程归档")
    with mcp_access.override(frozenset({FAV, PROPOSE})):
        a, b = server.make_server(), server.make_server()
        for s in (a, b, a):
            result = await call(s, "fav_propose", changes=[change], open_review=False)
            assert result["status"] == "pending" and "断线" in result["message"]
        assert seen[0] == seen[2] and seen[0] != seen[1]
    managed, cid = await enroll(FAV, PROPOSE)
    await call(managed, "fav_propose", changes=[change])
    await call(connect(), "fav_propose", changes=[change])
    assert seen[-1] == seen[-2] and seen[-1] != seen[0]
    guard.check_changes.side_effect = SuiError("ACCESS_DENIED")
    assert (await call(managed, "fav_propose", changes=[change]))["error"] == "ACCESS_DENIED"
    await web("update", id=cid, grants=[FAV])
    assert (await call(managed, "fav_propose", changes=[change]))["error"] == "ACCESS_DENIED"
    assert guard.check_changes.await_count == 6 and enqueue.await_count == 5


async def test_wait_is_bounded_cancel_safe_and_rechecks_permission(home, monkeypatch):
    pid = uuid4().hex
    poll = AsyncMock(return_value={"id": pid, "status": "pending"})
    monkeypatch.setattr(favorites, "proposal_status", poll)
    service, cid = await enroll(FAV, PROPOSE)
    for value in (-1, 30001):
        assert (await call(service, "fav_status", plan_id=pid, wait_ms=value))[
            "error"
        ] == "INVALID_REQUEST"
    poll.assert_not_awaited()
    assert await call(service, "fav_status", plan_id=pid) == poll.return_value
    waiting = asyncio.create_task(call(service, "fav_status", plan_id=pid, wait_ms=2000))
    await asyncio.sleep(0.02)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert (await call(service, "fav_status", plan_id=pid, wait_ms=5)) == poll.return_value
    waiting = asyncio.create_task(call(service, "fav_status", plan_id=pid, wait_ms=2000))
    await asyncio.sleep(0.02)
    await web("update", id=cid, grants=[])
    poll.return_value = {"id": pid, "status": "applied", "results": ["private-title"]}
    result = await waiting
    assert result["error"] == "ACCESS_DENIED" and "private-title" not in str(result)


async def test_hard_ceiling_invalidates_pending_and_never_offers_blocked_scope(home):
    unrestricted, _ = await enroll(FAV)
    key = (await call(unrestricted, "access_request", **REQUEST))["id"]
    limited = connect(limit=FAV)
    row = (await web())["clients"][0]
    assert PRIVATE in row["restricted"] and row["effective"] == [FAV]
    assert (await call(limited, "access_status", request_id=key))["status"] == "expired"
    reply = await call(limited, "access_request", **REQUEST)
    assert reply["error"] == "ACCESS_DENIED" and "宿主" in reply["message"]
    schema = {t.name: t.inputSchema["properties"] for t in await limited.list_tools()}
    assert "bili_fav_propose" not in schema
    assert schema["bili_access_request"]["scope"]["enum"] == [FAV]
    assert (await call(connect(limit="unknown"), "doctor"))["mcp_access"] == []
    assert (await call(connect(limit=""), "doctor"))["mcp_access"] == []
    with mcp_access.override(frozenset({PROPOSE, PRIVATE})):
        assert mcp_access.effective() == []


async def test_web_updates_are_current_validated_and_do_not_restore_stale_permissions(home):
    _, cid = await enroll(FAV)
    old = (await web())["clients"][0]["revision"]
    await web("update", id=cid, grants=[])
    for args in [
        dict(id=cid, grants=[FAV], revision=old),
        dict(id=cid, grants=[FAV, "unknown"]),
        dict(id=cid, grants=FAV),
        dict(id="missing", grants=[FAV]),
    ]:
        with pytest.raises(SuiError):
            await web("update", **args)
    with pytest.raises(SuiError):
        await web("update", OTHER, id=cid, grants=[FAV])
    assert (await web())["clients"][0]["grants"] == []


async def test_serve_alone_bootstraps_web_and_media_uses_configured_default(home, monkeypatch):
    host = ModuleType("suibili.web.host")
    host.ensure_running = Mock(return_value={"error": "WEB_UNAVAILABLE"})
    monkeypatch.setitem(sys.modules, host.__name__, host)
    run = Mock()
    monkeypatch.setattr(server.FastMCP, "run", run)
    media = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(app, "media", media)
    service = server.make_server()
    host.ensure_running.assert_not_called()
    with mcp_access.override(frozenset({"media"})):
        await call(service, "media", mode="smart", url="av1")
    assert media.await_args.kwargs["count"] is None
    server.serve(None)
    host.ensure_running.assert_called_once()
    run.assert_called_once_with(transport="stdio")


@pytest.mark.parametrize(
    "boot, expected",
    [
        ({"url": "http://127.0.0.1:18888/"}, {"available": True, "url": "http://127.0.0.1:18888/"}),
        ({"error": "WEB_PORT_IN_USE"}, {"available": False, "error": "WEB_PORT_IN_USE"}),
        (
            {"url": "http://127.0.0.1:18888/?token=private"},
            {"available": False, "error": "WEB_UNAVAILABLE"},
        ),
        ({"error": "PRIVATE_MARKER"}, {"available": False, "error": "WEB_UNAVAILABLE"}),
    ],
)
async def test_doctor_reports_only_safe_console_startup_information(home, boot, expected):
    mcp = server.make_server(web=boot)
    info = await call(mcp, "doctor")
    assert expected.items() <= info["web"].items()
    assert "PRIVATE_MARKER" not in str(info) and "token=private" not in str(info)
    if not expected["available"]:
        assert "suibili desk web" in info["web"]["next_action"]


async def test_missing_grant_guidance_is_deduped_but_explicit_denial_remains(home):
    client, _ = await enroll()
    first = await call(client, "list", source="history")
    repeat = await call(client, "list", source="history")
    assert first["error"] == repeat["error"] == "ACCESS_DENIED"
    assert first["requestable"] and repeat["requestable"]
    assert "bili_access_request" in first["hint"] and "hint" not in repeat


async def test_regranting_only_public_access_cannot_revive_dependent_grants(home):
    client, key = await enroll(FAV, PRIVATE, PROPOSE)
    await web("update", id=key, grants=[PRIVATE, PROPOSE])
    request = await call(client, "access_request", scope=FAV, reason="查公开收藏", consent=True)
    await web("decide", id=request["id"], approve=True)
    assert (await call(client, "doctor"))["mcp_access"] == [FAV]


async def test_corrupt_policy_never_restores_bootstrap_or_changes_original(home, monkeypatch):
    client, _ = await enroll(FAV)
    path = home / "access" / "policy.dpapi"
    assert HOST.encode() not in path.read_bytes()
    path.write_bytes(b"broken-fixture")
    for service in (client, connect()):
        info = await call(service, "doctor")
        assert info["mcp_access"] == [] and info["mcp_policy"]["inactive"] == "STORE_ERROR"
        reply = await call(service, "list", source=FAV)
        assert reply["error"] == "STORE_ERROR"
        assert (await call(service, "help"))["topic"] == "start"
    assert path.read_bytes() == b"broken-fixture"


async def test_expired_mixed_search_preserves_public_hits_without_offer_to_apply(home, monkeypatch):
    service, _ = await enroll(FAV)
    login(home, expired=True)
    mock = AsyncMock(
        return_value={
            "items": [{"title": "公开命中"}],
            "coverage": {
                "site": {"complete": True},
                "favorites": {"complete": False, "error": "ACCESS_DENIED"},
            },
            "partial_error": "ACCESS_DENIED",
        }
    )
    monkeypatch.setattr(app, "discover", mock)
    result = await call(service, "search", scopes=["site", FAV], query="课程")
    assert result["items"] == [{"title": "公开命中"}]
    assert result["partial_error"] == result["coverage"][FAV]["error"] == "SESSION_EXPIRED"
    assert "hint" not in result and "登录" in result["next_action"]


async def test_wait_cannot_be_extended_by_a_stalled_second_poll(home, monkeypatch):
    calls = []
    key = uuid4().hex

    async def stalled(plan_id):
        calls.append(plan_id)
        if len(calls) > 1:
            await asyncio.Event().wait()
        return {"id": plan_id, "status": "pending"}

    monkeypatch.setattr(favorites, "proposal_status", stalled)
    client, _ = await enroll(FAV, PROPOSE)
    result = await asyncio.wait_for(call(client, "fav_status", plan_id=key, wait_ms=320), 1.5)
    assert result == {"id": key, "status": "pending"}
    assert calls == [key, key]


async def test_revoked_first_delivery_remains_a_single_queue_entry_and_never_retries(
    home, monkeypatch
):
    guard = ModuleType("suibili.favorite_access")
    guard.check_changes = AsyncMock()
    monkeypatch.setitem(sys.modules, guard.__name__, guard)
    queued = []
    submitted = asyncio.Event()
    release = asyncio.Event()

    async def submit(*args, **kwargs):
        queued.append(uuid4().hex)
        submitted.set()
        await release.wait()
        return {"id": queued[-1], "status": "pending"}

    monkeypatch.setattr(favorites, "propose", submit)
    client, cid = await enroll(FAV, PROPOSE)
    change = dict(bvid="BV0000000001", target=15, action="add", reason="课程归档")
    submitting = asyncio.create_task(
        call(client, "fav_propose", changes=[change], open_review=False)
    )
    await asyncio.wait_for(submitted.wait(), 1)
    await web("update", id=cid, grants=[])
    release.set()
    result = await submitting
    assert len(queued) == 1 and queued[0] not in str(result)
    assert result["acceptance"] == "unknown" and not result["retry_allowed"]


async def test_invalid_cursor_correction_remains_visible_on_repeat(home, monkeypatch):
    client, _ = await enroll(FAV)
    read = AsyncMock(side_effect=lambda **kw: {"error": "INVALID_CURSOR"})
    monkeypatch.setattr(app, "list_videos", read)
    for _ in range(2):
        result = await call(client, "list", source=FAV, cursor="old")
        assert result["error"] == "INVALID_CURSOR" and "首页" in result["next_action"]


async def test_registration_across_real_stdio_restart_and_immediate_grant(home):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    # The console process belongs to separate lifecycle tests. The protocol, host
    # environment, storage, and the concurrent console-side policy writer are real.
    entry = """
import sys, types
host = types.ModuleType('suibili.web.host')
host.ensure_running = lambda: {'error': 'WEB_UNAVAILABLE'}
sys.modules[host.__name__] = host
from suibili.server import main
main()
"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-c", entry, "--access", FAV],
        cwd=home,
        env={
            "PYTHONUTF8": "1",
            "SUIBILI_HOME": str(home),
            "SUIBILI_MCP_CLIENT": HOST,
            "SUIBILI_MCP_ACCESS": "history",
        },
    )
    async with stdio_client(params) as io, ClientSession(*io) as client:
        await client.initialize()
        row = (await web())["clients"][0]
        assert row["grants"] == [FAV] and not row["registered"]
        await web("update", id=row["id"], grants=[FAV])
        request = await client.call_tool("bili_access_request", REQUEST)
        rid = request.structuredContent["id"]
        await web("decide", id=rid, approve=True)
        info = await client.call_tool("bili_doctor", {})
        assert info.structuredContent["mcp_access"] == [FAV, PRIVATE]
        assert info.structuredContent["web"]["error"] == "WEB_UNAVAILABLE"
        assert HOST not in str(info) and ACCOUNT not in str(info)
        bad = await client.call_tool("bili_access_request", dict(REQUEST, consent="MUST_NOT_ECHO"))
        assert "MUST_NOT_ECHO" not in str(bad) and bad.structuredContent == {
            "error": "INVALID_REQUEST"
        }
    async with stdio_client(params) as io, ClientSession(*io) as client:
        await client.initialize()
        old = await client.call_tool("bili_access_status", {"request_id": rid})
        assert old.structuredContent["status"] == "approved" and old.structuredContent["effective"]
        await web("update", id=row["id"], grants=[])
        old = await client.call_tool("bili_access_status", {"request_id": rid})
        assert (
            old.structuredContent["status"] == "approved" and not old.structuredContent["effective"]
        )


async def test_during_long_execution_revocations_and_status_stay_open_not_new_grants(home):
    client, cid = await enroll(FAV, PRIVATE)
    rid = (await call(client, "access_request", reason="笔记", scope="notes", consent=True))["id"]
    with Store(home).locked():
        assert (await call(client, "access_status", request_id=rid))["status"] == "pending"
        await web("update", id=cid, grants=[FAV])
        assert (await call(client, "doctor"))["mcp_access"] == [FAV]
        with pytest.raises(SuiError, match="SESSION_BUSY"):
            await web("decide", id=rid, approve=True)
    assert (await call(client, "access_status", request_id=rid))["status"] == "pending"


async def test_images_are_removed_from_both_content_channels_on_revoke(home, monkeypatch):
    client, cid = await enroll("media")
    started, resume = asyncio.Event(), asyncio.Event()

    async def load(*args):
        started.set()
        await resume.wait()
        return {"jpeg": b"fixture", "items": [{"title": "do-not-leak"}]}

    monkeypatch.setattr(app, "video_covers", load)
    in_flight = asyncio.create_task(client.call_tool("bili_covers", {"bvids": ["BV0000000001"]}))
    await asyncio.wait_for(started.wait(), 1)
    await web("update", id=cid, grants=[])
    resume.set()
    response = await in_flight
    assert response.structuredContent["error"] == "ACCESS_DENIED"
    assert "do-not-leak" not in str(response) and [b.type for b in response.content] == ["text"]
