"""The bridge owns the frozen receipt. No webview, real account or desktop required."""

import time

import pytest

from suibili.desktop.plans import SAMPLE, Store, seed
from suibili.desktop.window import Review


@pytest.fixture
def review(tmp_path):
    store = Store(tmp_path / "desk.db")
    session = Review(store, None)
    assert session.snapshot()["plan"] is None
    key = store.create(SAMPLE)["id"]
    store.submit(key)
    assert session.snapshot()["plan"]["id"] == key
    return session, store, key


def pick(i=0, **overrides):
    s = SAMPLE[i]
    return dict(video=s.video, action=s.action, target=s.target) | overrides


def test_frozen_receipt_only_and_reapproval_of_undo(review, monkeypatch):
    view, store, key = review
    clock = [50.0]
    monkeypatch.setattr("suibili.desktop.window.monotonic", lambda: clock[0])
    with pytest.raises(ValueError):
        view.approve(True)
    selection = [pick(action="copy", target="待复习")]
    assert view.prepare(selection)["receipt"][0]["video"] == "V01"
    selection.clear()
    with pytest.raises(ValueError):
        view.approve(False)  # 防连击
    assert store.status(key)["status"] == "pending"
    clock[0] += 1
    result = view.approve(False)["plan"]
    assert result["status"] == "applied" and len(result["applied"]) == 1
    assert "V01" in result["library"]["默认收藏夹"]
    assert "V01" in result["library"]["待复习"]
    assert result["applied"][0]["action"] == "copy"
    assert view.undo()["plan"]["original"] == key
    assert store.status(key)["status"] == "applied"
    clock[0] += 1
    assert view.approve(False)["plan"]["library"] == seed()
    assert store.status(key)["status"] == "undone"


def test_no_expansion_of_original_plan_or_bulk_remove(review, monkeypatch):
    view, store, key = review
    clock = [1.0]
    monkeypatch.setattr("suibili.desktop.window.monotonic", lambda: clock[0])
    for bad in [
        [],
        [pick(), pick()],
        [pick(video="V99")],
        [pick(action="remove", target=None)],
        [pick(5, action="move", target="嵌入式")],
        [pick(target="外部")],
        [pick(extra="untrusted")],
    ]:
        with pytest.raises(ValueError):
            view.prepare(bad)
    view.prepare([pick(5)])
    clock[0] += 1
    for ack in [False, 1, "true"]:
        with pytest.raises(ValueError):
            view.approve(ack)
    assert store.status(key)["library"] == seed()
    view.back()
    with pytest.raises(ValueError):
        view.approve(True)
    view.prepare([pick(), pick(5)])
    clock[0] += 1
    result = view.approve(True)["plan"]
    assert "V06" not in result["library"]["默认收藏夹"]


def test_closing_and_expiry_do_not_approve(review, monkeypatch):
    view, store, key = review
    view.prepare([pick()])
    view.close()
    assert store.status(key)["status"] == "rejected"
    k = store.create(SAMPLE)["id"]
    deadline = store.submit(k)["deadline"]
    view = Review(store, k)
    view.prepare([pick()])
    monkeypatch.setattr(time, "time", lambda: deadline + 1)
    snapshot = view.snapshot()
    assert snapshot["plan"]["status"] == "expired"
    assert snapshot["receipt"] is None and snapshot["plan"]["library"] == seed()


def test_original_keys_only_even_with_valid_demo_videos(tmp_path):
    store = Store(tmp_path / "demo.db")
    key = store.create([SAMPLE[1]])["id"]
    store.submit(key)
    view = Review(store, key)
    with pytest.raises(ValueError):
        view.prepare([pick(0)])
    assert view.reject()["plan"]["status"] == "rejected"
    assert store.status(key)["library"] == seed()
