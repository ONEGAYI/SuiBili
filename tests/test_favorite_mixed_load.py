"""Offline, 304-row approval. Use pytest -s to see costs for preview and execution."""

import random
from collections import Counter
from urllib.parse import parse_qs

import httpx
import pytest
from test_favorite_folders import catalog as catalog
from test_favorite_folders import delete, rename

from suibili import diagnostics
from suibili.auth.storage import Store

# Only sizes and routes, using synthetic folder IDs 1..26. Moves: (source, target, count).
# fmt: off
SIZES = (90, 2, 0, 26, 2, 21, 0, 0, 16, 39, 0, 92, 4, 12, 22, 8, 3, 73, 1, 13, 8, 88, 80, 64, 165, 85)
MOVES = (
    (12, 4, 6), (23, 4, 1), (15, 12, 7), (12, 15, 6), (1, 15, 4), (12, 6, 3),
    (1, 6, 10), (2, 6, 2), (5, 6, 2), (17, 6, 3), (22, 6, 8), (16, 21, 8),
    (24, 21, 11), (20, 18, 10), (13, 26, 3), (13, 18, 1), (24, 18, 1),
    (1, 21, 7), (1, 24, 7), (1, 23, 2), (1, 22, 1), (1, 18, 8), (1, 14, 1),
    (1, 25, 11), (24, 25, 1), (10, 9, 1), (25, 9, 2), (1, 26, 14), (25, 26, 22),
)
REMOVE = {1: 5, 10: 1, 23: 1, 25: 4}
CLEANUP = {1: 13, 6: 3, 9: 1, 10: 1, 12: 6, 15: 2, 18: 12, 19: 1, 20: 3, 22: 12, 25: 40, 26: 15}
RENAME = (4, 6, 9, 10, 12, 15, 21, 22, 23, 24)
DELETE = (2, 3, 5, 7, 8, 11, 13, 16, 17, 19, 20)
# fmt: on


def _proposal(db):
    ids = {f: list(range(f * 1000, f * 1000 + n)) for f, n in enumerate(SIZES, 1)}
    available = {f: iter(items) for f, items in ids.items()}
    changes, duplicates, invalid = [], [], set()
    routes = [("move", *route) for route in MOVES]
    routes.extend(("remove", f, None, n) for f, n in REMOVE.items())
    routes.extend(("cleanup", f, None, n) for f, n in CLEANUP.items())
    for action, source, target, count in routes:
        for _ in range(count):
            aid = next(available[source])
            if action == "cleanup":
                invalid.add(aid)
            elif action == "remove":
                duplicates.append(aid)
            changes.append(
                dict(
                    action=action, source=source, target=target, bvid=f"BV{aid:010}", reason="整理"
                )
            )

    ids[18][-len(duplicates) :] = duplicates  # Keep one copy outside the removed memberships.
    rng = random.Random(0)
    db.rows.clear()
    db.contents.clear()
    for f, items in ids.items():
        rng.shuffle(items)  # Spread the cleanup candidates across pages, not one dense prefix.
        db.rows[f] = dict(db.folder(f, 0 if f == 1 else 2, f"夹{f}", len(items)), cover_type=0)
        db.contents[f] = [
            dict(
                id=a,
                type=2,
                bvid=f"BV{a:010}",
                attr=9 if a in invalid else 0,
                title="已失效视频" if a in invalid else f"视频{a}",
                cover=f"https://i1.hdslb.com/bfs/archive/{a:040x}.jpg",
            )
            for a in items
        ]

    expected = {f: set(items) for f, items in ids.items()}
    for c in changes:
        aid = int(c["bvid"][2:])
        expected[c["source"]].remove(aid)
        if c["target"]:
            expected[c["target"]].add(aid)
    changes.extend(rename(f, f"新夹{f}") for f in RENAME)
    changes.extend(delete(f) for f in DELETE)
    return changes, expected


def _transport(db, lag, full_directory, calls, checks):
    respond = db.respond
    old_counts, old_info = {}, {}
    reads = set()

    def send(req):
        op = req.url.path.rsplit("/", 1)[-1]
        exact = op == "list-all" and "rid" in req.url.params
        calls["membership" if exact else op] += 1
        if exact:
            checks.append((len(db.posts), req.url.params["rid"]))
        if op == "nav" or req.method == "POST":
            reads.clear()  # The confirmation and every mutation require fresh evidence.
        if req.method == "GET":
            if not lag:
                assert req.url not in reads, "duplicate read with no intervening write"
                reads.add(req.url)
            reply = respond(req)
            if op == "list-all" and (old_counts or not full_directory):
                # First directory read after a write is one mutation behind. /ids stays fresh.
                body = reply.json()
                for row in body["data"]["list"]:
                    if old_counts:
                        row["media_count"] = old_counts[row["id"]]
                    if not full_directory:
                        row.pop("intro")
                        row.pop("cover_type")
                old_counts.clear()
                return httpx.Response(200, json=body)
            if op == "info" and (fid := int(req.url.params["media_id"])) in old_info:
                return httpx.Response(200, json={"code": 0, "data": old_info.pop(fid)})
            return reply

        form = {k: v[0] for k, v in parse_qs(req.content.decode(), keep_blank_values=True).items()}
        if lag:
            old_counts.update({f: r["media_count"] for f, r in db.rows.items()})
        if op in ("batch-del", "deal"):
            assert form.pop("csrf") == "mock"
            db.posts.append((req.url.path, form))
            if op == "deal":
                fid, aids = int(form["del_media_ids"]), [int(form["rid"])]
            else:
                fid = int(form["media_id"])
                aids = [int(r.split(":")[0]) for r in form["resources"].split(",")]
            for aid in aids:
                db.contents[fid].remove(next(m for m in db.contents[fid] if m["id"] == aid))
            db.rows[fid]["media_count"] = len(db.contents[fid])
            return httpx.Response(200, json={"code": 0, "data": 0})
        if op == "del":
            assert all(not db.contents[int(f)] for f in form["media_ids"].split(","))
        if op == "edit":
            fid = int(form["media_id"])
            assert form["intro"] == db.rows[fid]["intro"] and form["privacy"] == "0"
            assert form["cover"] == db.rows[fid]["cover"]
            if lag and fid == RENAME[3]:
                # Same outgoing folder, even when the three earlier renames now succeed.
                old_info[fid] = dict(db.rows[fid])
        reply = respond(req)
        if op == "move" and lag:
            # Model a derived cover changing on arrival, not a platform field guarantee.
            target = int(form["tar_media_id"])
            db.rows[target]["cover"] = db.contents[target][-1]["cover"]
        return reply

    return send


@pytest.mark.parametrize(
    "lag,full_directory",
    [(False, True), (True, True), (True, False)],
    ids=["synchronous-full", "delayed-full", "delayed-sparse"],
)
async def test_full_approval_uses_folder_indexes(
    catalog, monkeypatch, tmp_path, lag, full_directory
):
    monkeypatch.setattr(Store, "_seal", staticmethod(lambda path, raw: path.write_bytes(raw)))
    monkeypatch.setattr(Store, "_unseal", staticmethod(lambda path: path.read_bytes()))
    changes, expected = _proposal(catalog)
    positions = {
        (fid, row["bvid"]): (fid, index // 20)
        for fid, members in catalog.contents.items()
        for index, row in enumerate(members)
    }
    pages = {positions[c["source"], c["bvid"]] for c in changes if "bvid" in c}
    cleanup_pages = {positions[c["source"], c["bvid"]] for c in changes if c["action"] == "cleanup"}
    calls, prompts, checks = Counter(), [], []
    catalog.respond = _transport(catalog, lag, full_directory, calls, checks)
    review = await catalog.reviewer(
        *changes, confirm=lambda rows: prompts.append(len(rows)) or True
    )
    preview = await review.open()
    assert len(preview["rows"]) == 304 and not catalog.posts
    opened, details = calls.total(), calls["info"]
    preview_pages = calls["list"]
    receipt = await review.execute(list(range(304)))

    reported = 0
    for row in diagnostics.recent(tmp_path):
        if row["event"] == "finish" and "requests" in row:
            count = sum(row["requests"].values())
            reasons = row.get("reconciliation", {})
            print(row["operation"], count, row["requests"], reasons)
            assert not any(phase.get("exact_fallback") for phase in reasons.values())
            reported += count
    print("results", Counter(receipt["results"]))
    assert prompts == [304]
    assert reported == calls.total()
    # A singleton POST can be checked by one direct query. Never expand a multi-item
    # POST, preview or preflight into per-video reads, even for groups of two.
    singles = []
    for number, (path, form) in enumerate(catalog.posts, 1):
        if path.endswith("/deal"):
            singles.append((number, form["rid"]))
        elif path.endswith("/move") and "," not in form["resources"]:
            singles.append((number, form["resources"].split(":")[0]))
    assert len(singles) == 10 and checks == singles
    assert calls["view"] == 0
    assert details == (0 if full_directory else len(RENAME))
    # The former baseline refreshed only cleanup pages. Charge each newly
    # required validity check once; all other reads retain the old budget.
    assert calls["list"] - preview_pages == len(pages)
    comparable = calls.total() - opened - len(pages - cleanup_pages)
    assert comparable < 283 if lag else comparable <= 245
    assert receipt["status"] == "applied"
    assert receipt["results"] == ["applied"] * 304
    assert (calls["move"], calls["batch-del"], calls["deal"]) == (29, 10, 3)
    assert (calls["edit"], calls["del"]) == (10, 1)
    assert set(catalog.rows) == expected.keys() - set(DELETE)
    assert all(catalog.rows[f]["title"] == f"新夹{f}" for f in RENAME)
    for f, items in catalog.contents.items():
        assert sorted(m["id"] for m in items) == sorted(expected[f])
