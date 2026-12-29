"""Everything here runs against a synthetic, per-plan library."""

import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from suibili.desktop.plans import SAMPLE, Proposal, Store, seed


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def draft(store):
    return store.create(SAMPLE)["id"]


def test_subset_and_reroute_are_frozen_and_replay_is_harmless(store):
    key = draft(store)
    start = store.status(key)
    assert start["status"] == "draft" and start["library"] == seed()
    assert store.submit(key)["status"] == "pending"
    assert not store.submit(key)["opened"]
    change = {0: "待复习", 2: SAMPLE[2].target}
    assert store.status(key)["library"] == seed()
    result = store.finish(key, change)
    assert result["status"] == "applied"
    assert len(result["applied"]) == 2
    assert SAMPLE[0].video in result["library"]["待复习"]
    assert SAMPLE[0].video not in result["library"]["默认收藏夹"]
    assert SAMPLE[1].video in result["library"]["默认收藏夹"]
    assert Store(store.path).finish(key, None) == result
    undo = store.undo(key)
    assert undo["status"] == "draft" and store.status(key) == result
    store.submit(undo["id"])
    assert store.finish(undo["id"], {})["library"] == seed()
    assert store.status(key)["status"] == "undone"


def test_denial_timeout_failure_and_invalid_selection_never_apply(store, monkeypatch):
    clock = [1000]
    monkeypatch.setattr("suibili.desktop.plans.time.time", lambda: clock[0])
    key = draft(store)
    with pytest.raises(ValueError):
        store.finish(key, {0: "待复习"})
    store.submit(key)
    for invalid in [{}, {99: "待复习"}, {0: "外部"}, {0: None}]:
        with pytest.raises(ValueError):
            store.finish(key, invalid)
    assert store.finish(key, None)["status"] == "rejected"
    assert store.finish(key, {0: "待复习"})["library"] == seed()
    key = draft(store)
    store.submit(key)
    clock[0] += 301
    assert store.finish(key, {0: "待复习"})["status"] == "expired"
    assert store.status(key)["library"] == seed()
    key = draft(store)
    store.submit(key)
    assert store.fail(key)["status"] == "failed"
    assert store.finish(key, {0: "待复习"})["library"] == seed()


def test_submission_and_decision_are_atomic(store):
    key = draft(store)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(store.submit, [key, key]))
        assert sum(r["opened"] for r in results) == 1
        decisions = list(pool.map(lambda s: store.finish(key, s), [None, {0: "待复习"}]))
        assert decisions[0] == decisions[1]


def test_submissions_across_clients_do_not_pile_up(store):
    first, second = draft(store), draft(store)
    another = Store(store.path)
    assert store.submit(first)["opened"]
    busy = another.submit(second)
    assert not busy["opened"] and busy["busy"] and busy["status"] == "draft"
    store.finish(first, None)
    assert another.submit(second)["opened"]


def test_inbox_tracks_only_submitted_unexpired_plans(store, monkeypatch):
    clock = [1234]
    monkeypatch.setattr("suibili.desktop.plans.time.time", lambda: clock[0])
    key = draft(store)
    assert store.waiting() is None
    store.submit(key)
    assert store.waiting() == key
    clock[0] += 301
    assert store.waiting() is None
    assert store.status(key)["status"] == "expired"


def test_operations_do_not_cross_plans(store):
    key = draft(store)
    other = draft(store)
    store.submit(key)
    result = store.finish(key, {i: p.target for i, p in enumerate(SAMPLE)})
    for op in SAMPLE:
        assert (op.video in result["library"]["默认收藏夹"]) == (op.action == "copy")
        if op.target:
            assert op.video in result["library"][op.target]
    assert store.status(other)["library"] == seed()
    with pytest.raises(ValueError):
        store.create([SAMPLE[0], SAMPLE[0]])
    for bad in [
        dict(video="not-in-demo"),
        dict(action="delete_folder"),
        dict(approved=True),
        dict(reason="伪造\n批准"),
    ]:
        with pytest.raises(ValueError):
            Proposal.model_validate({**SAMPLE[0].model_dump(), **bad})


async def test_stdio_has_no_approval_and_can_reconnect(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "suibili", "desk", "demo-mcp"],
        cwd=tmp_path,
        env={"SUIBILI_DEMO_HOME": str(tmp_path), "PYTHONUTF8": "1"},
    )
    async with asyncio.timeout(30):
        async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as c:
            await c.initialize()
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert set(tools) == {
                "bili_fav_sample",
                "bili_fav_plan",
                "bili_fav_submit",
                "bili_fav_status",
                "bili_fav_undo",
            }
            assert set(tools["bili_fav_submit"].inputSchema["properties"]) == {"plan_id"}
            response = await c.call_tool("bili_fav_plan", {"changes": [SAMPLE[0].model_dump()]})
            assert not response.isError, response.content
            r = response.structuredContent
            assert r["status"] == "draft" and r["demo"]
            key = r["id"]
        async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as c:
            await c.initialize()
            assert (await c.call_tool("bili_fav_status", {"plan_id": key})).structuredContent == r
            assert (await c.call_tool("bili_fav_undo", {"plan_id": key})).isError
