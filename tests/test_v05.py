"""Exercise notes through the public boundary with isolated libraries only."""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from suibili import app, cli, diagnostics
from suibili.contracts import SuiError
from suibili.notes import Note

META = dict(bvid="BV1234567890", page=2, cid=345, aid=123, title="课件", duration_sec=60)


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SUIBILI_MCP_ACCESS", raising=False)
    api = AsyncMock()
    api.detail.return_value = META
    api.get.return_value = {
        "cid": 345,
        "subtitle": {"subtitles": [{"lan": "ai-zh", "subtitle_url": "fixture"}]},
    }
    api.subtitle.return_value = {
        "body": [
            {"from": 0, "to": 12.5, "content": "跨界字幕"},
            {"from": 12.999, "to": 13.25, "content": "中文关键词"},
            {"from": 14.5, "to": 22, "content": "回到原片"},
            {"from": 15.999, "to": 24, "content": "边界以外"},
        ]
    }
    api.danmaku.return_value = b"<i/>"
    monkeypatch.setattr(app, "Api", Mock(return_value=api), raising=False)
    return api, str(tmp_path / "中文 样例")


def test_cli_point_and_local_path(context, monkeypatch, capsys):
    _, root = context
    handler = AsyncMock(return_value={"created": True})
    monkeypatch.setattr(app, "note", handler)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "suibili",
            "note",
            "av123?p=2",
            "--at-ms",
            "12345",
            "--point",
            "12999=检索示例",
            "--library",
            root,
        ],
    )
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["created"]
    assert handler.await_args.kwargs["points"] == ["12999=检索示例"]
    assert handler.await_args.kwargs["timestamps_ms"] == [12345]


async def test_text_only_boundaries_idempotent_hand_edits_and_offline_rebuild(context, monkeypatch):
    api, root = context
    options = dict(library=root, start_ms=11999, duration_ms=4000)
    r = await app.note("av123?p=2", **options)
    assert r.get("created") and r["indexed"] and r["frames"] == 0, r
    path = Path(r["path"])
    assert path.is_relative_to(Path(root) / "public")
    source = Note.model_validate_json(path.with_name("source.json").read_bytes())
    assert source.language == "ai-zh"
    assert source.cues[0].start_ms == 11999 and source.cues[-1].end_ms == 15999
    assert len(source.cues) == 3 and source.source == "platform_ai"
    api.danmaku.assert_not_awaited()
    original = path.read_text("utf-8") + "\n手工增补时间轴\n"
    path.write_text(original, "utf-8")
    again = await app.note("av123?p=2", lead="不许覆盖", **options)
    assert not again["created"] and again["path"] == str(path)
    assert "本次新输入未保存" in again["message"]
    assert "--new-version" in again["message"] and "new_version=true" in again["message"]
    assert path.read_text("utf-8") == original
    api.subtitle.assert_awaited_once()
    monkeypatch.setattr(app, "Network", Mock(side_effect=AssertionError("offline")))
    assert (await app.find("手工增补", library=root))["items"]
    assert not (await app.find("不许覆盖", library=root))["items"]
    assert (await app.reindex(library=root))["notes"] == 1
    hit = (await app.find("关键词", library=root))["items"][0]
    assert hit["at_ms"] == 12999 and hit["url"].endswith("/?p=2&t=12")
    assert not (await app.find("边界以外", library=root))["items"]
    assert "关键词" not in str(diagnostics.recent(app.home()))


async def test_same_window_versions_keep_old_edits_and_searchable_identities(context):
    from suibili.notes import Point, index, service, store

    api, library = context
    root = Path(library) / "account-test"
    verify = AsyncMock()

    async def export(lead, **kwargs):
        return await service.export(
            root,
            api,
            "av123?p=2",
            start_ms=0,
            duration_ms=16000,
            count=0,
            marks=None,
            lead=lead,
            points=[Point(at_ms=12999, text=f"批注：{lead}")],
            config=None,
            verify=verify,
            **kwargs,
        )

    original = await export("初稿")
    path = Path(original["path"])
    assert path.parent.name == "BV1234567890-p2-345-0-16000"
    # Existing exports predate the revision field. A retry must not rewrite their source.
    source = path.with_name("source.json")
    legacy = json.loads(source.read_bytes())
    legacy.pop("revision", None)
    source.write_text(json.dumps(legacy), encoding="utf-8")
    edited = path.read_text("utf-8") + "\n手改保留\n"
    path.write_text(edited, encoding="utf-8")
    retry = await export("未采纳")
    assert not retry["created"] and retry["path"] == str(path)
    second = await export("修订", new_version=True)
    third = await export("补图", new_version=True)
    assert original["revision"] == retry["revision"] == 1
    assert second["revision"] == 2 and third["revision"] == 3
    keys = [path.parent.name + suffix for suffix in ("", "-v2", "-v3")]
    for result, key, lead in zip((second, third), keys[1:], ("修订", "补图"), strict=True):
        assert result["created"] and result["indexed"]
        assert Path(result["path"]) == root / key / "note.md"
        doc = store.load(root, key)
        assert doc.note.lead == lead and f"批注：{lead}" in doc.markdown
        assert doc.note.key == key and doc.note.version == 1
    assert path.read_text("utf-8") == edited and json.loads(source.read_bytes()) == legacy
    assert api.subtitle.await_count == 3 and verify.await_count == 4
    assert [h["key"] for h in index.search(root, "关键词")] == keys
    assert service.rebuild(root) == {"notes": 3}
    assert list(doc.note.key for doc in store.documents(root)) == keys
    assert not index.search(root, "未采纳")
    assert index.search(root, "手改保留")[0]["key"] == keys[0]
    hits = index.search(root, "批注")
    assert [h["key"] for h in hits] == keys
    assert all(h["at_ms"] == 12999 and h["url"].endswith("/?p=2&t=12") for h in hits)


async def test_a_migrated_numbered_note_alone_still_occupies_its_window(context):
    from suibili.notes import Document, store

    api, library = context
    root = Path(library) / "public"
    moved = Note(
        bvid="BV1234567890",
        page=2,
        cid=345,
        title="课件",
        start_ms=0,
        end_ms=60000,
        revision=12,
    )
    assert store.save(root, Document(note=moved, markdown="迁入后手改"), {})
    kept = await app.note("av123?p=2", library=library, lead="不接受")
    assert not kept["created"] and kept["revision"] == 12
    assert kept["path"] == str(root / moved.key / "note.md")
    api.subtitle.assert_not_awaited()
    new = await app.note("av123?p=2", library=library, new_version=True)
    assert new["created"] and new["revision"] == 13
    assert Path(new["path"]).parent.name.endswith("-v13")
    assert (await app.find("迁入后手改", library=library))["items"][0]["key"] == moved.key
    assert (await app.reindex(library=library)) == {"notes": 2}


async def test_version_opt_in_requires_a_boolean_before_fetch_or_creating_a_partition(context):
    from suibili.notes import service

    api, library = context
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await service.export(
            Path(library),
            api,
            "av123",
            start_ms=0,
            duration_ms=None,
            count=0,
            marks=None,
            lead="",
            points=[],
            config=None,
            verify=AsyncMock(),
            new_version="false",
        )
    api.detail.assert_not_awaited()
    assert not Path(library).exists()


async def test_mcp_access_before_login_fetch_or_lookup(context, monkeypatch):
    api, root = context
    session = Mock()
    monkeypatch.setattr(app, "session", session)
    denied = {"error": "ACCESS_DENIED"}
    with diagnostics.mcp_call():
        assert await app.find("课件") == denied
        assert await app.note("av1") == denied
        monkeypatch.setenv("SUIBILI_MCP_ACCESS", "notes")
        for opts in (
            {"frames": True},
            {"timestamps_ms": [500]},
            {"asr_fallback": True},
            {"account": True},
            {"library": root},
        ):
            assert await app.note("av1", **opts) == denied
        assert await app.find("课件", account=True) == denied
        assert await app.reindex() == denied
    session.assert_not_called()
    api.detail.assert_not_awaited()


async def test_invalid_parameters_never_read_account(context, monkeypatch):
    api, root = context
    session = Mock()
    monkeypatch.setattr(app, "session", session)
    for opts in [
        {"points": ["1000"]},
        {"points": ["-1=非法"]},
        {"timestamps_ms": []},
        {"frames": True, "timestamps_ms": [100]},
        {"count": 30, "frames": True},
        {"frames": True, "duration_ms": 600001},
        {"timestamps_ms": [2, 2]},
        {"new_version": 1},
        {"duration_ms": 0},
        {"library": "relative"},
    ]:
        assert await app.note("av1", account=True, **opts) == {"error": "INVALID_REQUEST"}
    session.assert_not_called()
    api.detail.assert_not_awaited()


async def test_explicit_frames_use_real_ocr_rows_without_duplicate_media(context, monkeypatch):
    from suibili.media import smart
    from suibili.media.vision import OcrLine, OcrPage

    api, root = context

    async def render(streams, output, **kw):
        assert kw["mode"] == "frames"
        p = output / "out.jpg"
        Image.new("RGB", (256, 144), "white").save(p)
        return {"paths": [p]}

    page = OcrPage(
        "ok",
        [
            OcrLine("课件正文关键词", (0.1, 0.1, 0.4, 0.3)),
            OcrLine("口播叠字", (0.1, 0.86, 0.5, 0.91)),
        ],
    )
    fetch = AsyncMock(return_value={"video": Path("local.m4s"), "bytes_received": 30})
    monkeypatch.setattr(smart, "fetch_streams", fetch)
    monkeypatch.setattr(smart, "render", AsyncMock(side_effect=render))
    monkeypatch.setattr(smart, "recognize", AsyncMock(return_value=[page]))
    result = await app.note("av123", library=root, timestamps_ms=[13000])
    assert result.get("frames") == 1, result
    path = Path(result["path"])
    assert (path.parent / "images/13000.jpg").is_file()
    assert (await app.find("课件正文", library=root))["items"][0]["at_ms"] == 13000
    assert not (await app.find("口播叠字", library=root))["items"]
    api.detail.assert_awaited_once()
    api.subtitle.assert_awaited_once()
    assert fetch.await_count == 1 and not fetch.await_args.kwargs["audio"]
    assert not fetch.await_args.args[2].exists()
    assert not (app.home() / "media").exists()

    # A changed screenshot selection does not imply consent to another download.
    retry = await app.note("av123", library=root, timestamps_ms=[14000])
    assert not retry["created"] and retry["path"] == str(path)
    assert fetch.await_count == 1
    newer = await app.note("av123", library=root, timestamps_ms=[14000], new_version=True)
    newer_path = Path(newer["path"])
    assert newer["created"] and newer["indexed"] and newer["revision"] == 2
    assert fetch.await_count == 2
    assert [p.name for p in (path.parent / "images").iterdir()] == ["13000.jpg"]
    assert [p.name for p in (newer_path.parent / "images").iterdir()] == ["14000.jpg"]
    assert (await app.reindex(library=root)) == {"notes": 2}
    first = await app.find("课件正文", library=root, limit=1)
    last = await app.find("课件正文", library=root, cursor=first["next_cursor"])
    assert first["has_more"] and not last["has_more"]
    assert [(h["key"], h["at_ms"]) for h in first["items"] + last["items"]] == [
        (path.parent.name, 13000),
        (newer_path.parent.name, 14000),
    ]


async def test_switch_during_capture_never_publishes(context, monkeypatch):
    api, root = context
    session = Mock()
    session.cookies = AsyncMock(return_value={"SESSDATA": "placeholder"})
    session.note_space = AsyncMock(side_effect=["account-abcd", SuiError("SESSION_BUSY")])
    monkeypatch.setattr(app, "session", lambda: session)
    assert await app.note("av123", library=root, account=True) == {"error": "SESSION_BUSY"}
    assert not list(Path(root).rglob("note.md"))
    assert all(
        c.kwargs["expected_ticket"] == "placeholder" for c in session.note_space.await_args_list
    )


async def test_saved_document_survives_index_failure(context, monkeypatch):
    from suibili.notes import index

    api, root = context
    with monkeypatch.context() as patcher:
        broken = Mock(side_effect=SuiError("NOTE_INDEX_ERROR"))
        patcher.setattr(index, "update", broken)
        patcher.setattr(index, "rebuild", broken)
        r = await app.note("av123?p=2", library=root)
    assert r.get("created") and r["index_error"] == "NOTE_INDEX_ERROR" and not r["indexed"]
    assert Path(r["path"]).is_file()
    assert (await app.reindex(library=root))["notes"] == 1
    assert (await app.find("关键词", library=root))["items"]


async def test_smart_note_shares_one_track_and_complete_cues(context, monkeypatch):
    from suibili.media import smart
    from suibili.media.vision import OcrPage, Sample

    api, root = context
    image = Image.new("RGB", (352, 198), "navy")
    fetch = AsyncMock(return_value={"video": Path("track"), "bytes_received": 40})
    monkeypatch.setattr(smart, "fetch_streams", fetch)
    monkeypatch.setattr(
        smart, "scan", AsyncMock(return_value=[Sample(t, image) for t in (0, 400, 800)])
    )

    async def capture(streams, directory, *, timestamps_ms, **options):
        assert len(timestamps_ms) == 1
        image.save(directory / "pick.jpg")
        return {"paths": [directory / "pick.jpg"]}

    monkeypatch.setattr(smart, "render", AsyncMock(side_effect=capture))
    monkeypatch.setattr(smart, "recognize", AsyncMock(return_value=[OcrPage("unavailable", [])]))
    result = await app.note("av123", library=root, frames=True, count=6)
    assert result.get("frames") == 1 and result["cues"] == 4, result
    assert fetch.await_count == 1 and not fetch.await_args.kwargs["audio"]
    api.detail.assert_awaited_once()
    api.subtitle.assert_awaited_once()
    api.danmaku.assert_awaited_once()


async def test_note_passes_single_provider_only_for_asr(context, monkeypatch):
    from suibili import asr
    from suibili.notes import service

    _, root = context
    cfg = asr.AsrConfig.model_validate(
        {
            "enabled": True,
            "default": "one",
            "providers": {n: dict(type="cli", executable="D:/local.exe") for n in ("one", "two")},
        }
    )
    monkeypatch.setattr(app, "_settings", lambda: cfg)
    export = AsyncMock(return_value={"created": True})
    monkeypatch.setattr(service, "export", export)
    await app.note("av123", library=root, provider="two", asr_fallback=True)
    assert export.await_args.kwargs["config"].default == "two"
    assert cfg.default == "one"


async def test_fallback_disabled_for_login_uncertainty(context, monkeypatch):
    from suibili.media import smart

    api, root = context
    api.get.return_value = {"cid": 345, "need_login_subtitle": True}
    fetch = AsyncMock()
    monkeypatch.setattr(smart, "fetch_streams", fetch)
    r = await app.note("av123", library=root, asr_fallback=True)
    assert r == {"error": "SUBTITLE_UNAVAILABLE"}
    fetch.assert_not_awaited()
    assert not list(Path(root).rglob("source.json"))


async def test_offline_account_lookup_never_uses_anonymous_data(context, monkeypatch):
    _, root = context
    assert (await app.note("av123", library=root))["indexed"]
    auth = Mock()
    auth.cookies = AsyncMock(side_effect=AssertionError("no online refresh"))
    auth.note_space = AsyncMock(return_value="account-abc")
    monkeypatch.setattr(app, "session", lambda: auth)
    assert await app.find("课件", account=True, library=root) == {"error": "NOTE_INDEX_MISSING"}
    assert (await app.find("课件", library=root))["items"]
    auth.cookies.assert_not_awaited()
    auth.note_space.assert_awaited_once_with()


async def test_bad_query_rejected_before_library_access(context):
    _, root = context
    for query in ("", "    ", "x" * 129):
        assert (await app.find(query, library=root)) == {"error": "INVALID_REQUEST"}
    assert not Path(root).exists()


@pytest.mark.parametrize("operation", ["note", "read", "video"])
async def test_confirmed_remote_expiry_closes_offline_partition(tmp_path, monkeypatch, operation):
    import os
    import time

    from suibili.auth.storage import Credentials, Store

    if os.name != "nt":
        pytest.skip("DPAPI")
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    network = AsyncMock()
    network._view.side_effect = SuiError("SESSION_EXPIRED")
    network.video.side_effect = SuiError("SESSION_EXPIRED")
    monkeypatch.setattr(app, "Network", lambda: network)
    store = Store(tmp_path)
    with store.locked():
        store.save(
            Credentials(
                ticket="test-reader",
                csrf="csrf",
                refresh_token="test-refresh",
                checked_at=time.time(),
                note_space="account-" + "a" * 32,
            )
        )
    if operation == "read":
        network._view.side_effect = None
        network._view.return_value = {**META, "part_title": "第二讲", "mid": 789}
        # Anonymous nav key discovery precedes the authenticated player request.
        keys = {
            "img_url": f"https://i0.hdslb.com/bfs/wbi/{'a' * 32}.png",
            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{'b' * 32}.png",
        }
        network._read.side_effect = [
            json.dumps({"code": -101, "data": {"wbi_img": keys}}).encode(),
            b'{"code":-101}',
        ]
    action = {"note": app.note, "read": app.extract, "video": app.video}[operation]
    expired = {"error": "SESSION_EXPIRED"}
    assert await action("av123", account=True) == expired
    assert await app.find("课件", account=True) == expired
    assert await app.reindex(account=True) == expired
    assert not list(tmp_path.rglob("index.sqlite3"))
