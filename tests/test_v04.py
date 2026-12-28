"""Smart mode accepts text only as data and reuses one bounded video stream."""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from suibili import app, cli, diagnostics, reading
from suibili.contracts import SuiError
from suibili.media.vision import OcrPage, Pick, Sample, Selection

META = {"bvid": "BV1234567890", "cid": 441, "aid": 42, "mid": 21, "page": 2, "duration_sec": 1200}
XML = b'<i><d p="13,1,1">one</d><d p="33,1,1">out</d></i>'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.delenv("SUIBILI_MCP_ACCESS", raising=False)
    return tmp_path


async def test_subtitle_slice_is_complete_and_half_open():
    api = AsyncMock()
    api.get.return_value = {
        "cid": 441,
        "subtitle": {"subtitles": [{"lan": "zh-CN", "subtitle_url": "synthetic"}]},
    }
    api.subtitle.return_value = {
        "body": [{"from": t / 10, "to": (t + 1) / 10, "content": str(t)} for t in range(220)]
    }
    status, source, cues = await reading.window_cues(api, META, 1050, 20000)
    assert (status, source) == ("available", "manual")
    assert len(cues) == 190 and cues[0]["text"] == "10" and cues[-1]["text"] == "199"
    api.subtitle.assert_awaited_once()
    api.get.assert_awaited_once_with("player", bvid=META["bvid"], cid=441, aid=42)
    api.get.return_value["cid"] = 442
    with pytest.raises(SuiError, match="BAD_RESPONSE"):
        await reading.window_cues(api, META, 1050, 20000)
    api.subtitle.assert_awaited_once()


def test_cli_passes_options(home, monkeypatch, capsys):
    fake = AsyncMock(return_value={"timestamps_ms": [8000]})
    monkeypatch.setattr(app, "media", fake)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "suibili",
            "media",
            "av42?p=2",
            "--mode",
            "smart",
            "--term",
            "条件",
            "--term",
            "条款",
            "--query",
            "界面",
            "--start-ms",
            "5000",
            "--count",
            "4",
        ],
    )
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["timestamps_ms"] == [8000]
    assert fake.await_args.kwargs["terms"] == ["条件", "条款"]
    assert fake.await_args.kwargs["query"] == "界面" and fake.await_args.kwargs["count"] == 4


async def test_smart_grants_and_invalid_combination_before_access(home, monkeypatch):
    content = AsyncMock()
    monkeypatch.setattr(app, "_content", content)
    with diagnostics.mcp_call():
        assert await app.media("av42", mode="smart") == {"error": "ACCESS_DENIED"}
        monkeypatch.setenv("SUIBILI_MCP_ACCESS", "media")
        assert await app.media("av42", mode="smart", asr_fallback=True) == {
            "error": "ACCESS_DENIED"
        }
    for kw in (
        {"mode": "frames", "terms": ["x"]},
        {"mode": "smart", "query": " "},
        {"mode": "smart", "terms": ["t"] * 22},
        {"mode": "smart", "timestamps_ms": [0]},
        {"mode": "smart", "count": 13},
        {"mode": "smart", "duration_ms": 600001},
    ):
        assert await app.media("av42", **kw) == {"error": "INVALID_REQUEST"}
    content.assert_not_awaited()


@pytest.fixture
def staged(home, monkeypatch):
    from suibili.media import smart

    api = AsyncMock()
    api.detail.return_value = META
    api.danmaku.return_value = XML
    monkeypatch.setattr(app, "_content", AsyncMock(return_value=api))
    monkeypatch.setattr(
        reading,
        "window_cues",
        AsyncMock(
            return_value=(
                "available",
                "platform_ai",
                [{"start_ms": 12000, "end_ms": 13500, "text": "线性代数"}],
            )
        ),
    )

    async def download(api, info, directory, **kwargs):
        path = directory / "v.m4s"
        path.write_bytes(b"test")
        return {"video": path, "audio": None, "bytes_received": 123}

    fetch = AsyncMock(side_effect=download)
    monkeypatch.setattr(smart, "fetch_streams", fetch)

    async def capture(streams, output, *, mode, timestamps_ms, **options):
        assert mode == "frames" and streams["video"].is_file()
        image = output / "test.jpg"
        Image.new("RGB", (320, 180), "navy").save(image)
        return {"paths": [image], "timestamps_ms": timestamps_ms}

    monkeypatch.setattr(smart, "render", AsyncMock(side_effect=capture))
    monkeypatch.setattr(
        smart, "scan", AsyncMock(return_value=[Sample(12400, Image.new("RGB", (64, 36)))])
    )
    choose = Mock(
        return_value=Selection([Pick(12400, 12000, 22000, ("slide",))], "slides", {"samples": 1})
    )
    monkeypatch.setattr(smart, "select", choose)
    monkeypatch.setattr(smart, "recognize", AsyncMock(return_value=[OcrPage("unavailable", [])]))
    return smart, api, fetch, choose


async def test_one_track_deduplicated_count_outputs_and_no_log_leak(staged, home):
    smart, api, fetch, choose = staged
    result = await app.media(
        "av42?p=2",
        mode="smart",
        start_ms=12000,
        duration_ms=10000,
        count=6,
        query="线性",
        terms=["代数"],
    )
    assert result["timestamps_ms"] == [12400] and result["cid"] == 441 and result["page"] == 2
    assert result["bytes_received"] == 123 and result["strategy"] == "slides"
    assert result["frames"][0]["ocr_status"] == "unavailable"
    assert result["signals"]["subtitle_source"] == "platform_ai"
    assert len(result["paths"]) == 2 and all(Path(p).is_file() for p in result["paths"])
    assert choose.call_args.kwargs["hits"] == [12750]
    assert choose.call_args.kwargs["hit_spans"] == [(12000, 13500)]
    assert fetch.await_count == 1 and fetch.await_args.kwargs["audio"] is False
    assert fetch.await_args.kwargs.get("timestamps_ms") is None
    assert not fetch.await_args.args[2].exists()
    api.detail.assert_awaited_once()
    assert "线性" not in str(diagnostics.recent(home))


async def test_optional_signals_unavailable_and_asr_not_invoked_for_unknown(staged, monkeypatch):
    smart, api, fetch, _ = staged
    reading.window_cues.return_value = ("login_required", None, [])
    api.danmaku.side_effect = SuiError("BAD_RESPONSE")
    r = await app.media("av42", mode="smart", start_ms=12000, duration_ms=10000, asr_fallback=True)
    assert (
        r["signals"]["subtitle_status"] == "login_required"
        and r["signals"]["danmaku_status"] == "unavailable"
    )
    assert not fetch.await_args.kwargs["audio"] and len(r["frames"]) == 1


async def test_rate_limit_stops_and_does_not_publish(staged, home):
    smart, api, fetch, _ = staged
    reading.window_cues.side_effect = SuiError("RATE_LIMITED")
    assert await app.media("av42", mode="smart", duration_ms=40000) == {"error": "RATE_LIMITED"}
    fetch.assert_not_awaited()
    assert not list(home.rglob("*.jpg"))


async def test_optional_asr_adds_offset_once_to_same_video(staged, monkeypatch):
    from suibili import asr

    smart, _, fetch, choose = staged
    reading.window_cues.return_value = ("none", None, [])
    cfg = asr.AsrConfig.model_validate(
        {
            "enabled": True,
            "default": "original",
            "providers": {
                name: dict(type="cli", executable="/mock/program")
                for name in ("original", "fixture")
            },
        }
    )
    monkeypatch.setattr(app, "_settings", lambda: cfg)
    voice = AsyncMock(
        return_value=asr.Transcript(
            provider="fixture",
            language="zh",
            segments=[asr.Segment(start_ms=100, end_ms=900, text="示例")],
        )
    )
    monkeypatch.setattr(asr, "transcribe", voice)
    video_render = smart.render

    async def with_audio(streams, output, **options):
        if options["mode"] == "audio":
            sound = output / "test.wav"
            sound.write_bytes(b"test")
            return {"paths": [sound]}
        return await video_render(streams, output, **options)

    monkeypatch.setattr(smart, "render", with_audio)
    data = await app.media(
        "av42",
        mode="smart",
        start_ms=12000,
        duration_ms=10000,
        query="示例",
        asr_fallback=True,
        provider="fixture",
    )
    assert data["signals"]["subtitle_source"] == "asr"
    assert voice.await_args.args[0].default == data["signals"]["asr_provider"] == "fixture"
    assert cfg.default == "original"
    assert fetch.await_count == 1 and fetch.await_args.kwargs["audio"] is True
    assert choose.call_args.kwargs["hits"] == [12500]
    assert choose.call_args.kwargs["hit_spans"] == [(12100, 12900)]
    assert voice.await_args.kwargs["has_subtitles"] is False
    assert not voice.await_args.args[1].exists()
    assert all(Path(p).suffix == ".jpg" for p in data["paths"])


async def test_ocr_cancellation_does_not_publish(staged, home):
    import asyncio

    smart, _, fetch, _ = staged
    smart.recognize.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await app.media("av42", mode="smart", start_ms=12000, duration_ms=10000)
    assert not fetch.await_args.args[2].exists()
    assert not list((home / "media").iterdir())


async def test_short_cue_after_a_cut_uses_its_actual_picture_before_dedup(staged, monkeypatch):
    from suibili.media.selection import select

    smart, _, fetch, _ = staged
    monkeypatch.setattr(smart, "select", select)
    reading.window_cues.return_value = (
        "available",
        "manual",
        [{"start_ms": 1060, "end_ms": 1150, "text": "焦点"}],
    )

    def frame(ms):
        return Image.new("RGB", (352, 198), "red" if ms < 1000 else "navy")

    async def sample(video, *, start_ms, end_ms, scratch):
        return [Sample(t, frame(t)) for t in range(start_ms, end_ms, 400)]

    async def capture(streams, output, *, timestamps_ms, **options):
        paths = [output / f"{t}.jpg" for t in timestamps_ms]
        for t, path in zip(timestamps_ms, paths, strict=True):
            frame(t).save(path)
        return {"paths": paths, "timestamps_ms": timestamps_ms}

    monkeypatch.setattr(smart, "scan", AsyncMock(side_effect=sample))
    monkeypatch.setattr(smart, "render", AsyncMock(side_effect=capture))
    result = await app.media(
        "av42", mode="smart", duration_ms=2400, count=2, query="焦点", terms=["焦点"]
    )
    a, b = result["frames"]
    assert a["at_ms"] < 1000 and b["at_ms"] == 1105
    assert a["end_ms"] == b["start_ms"] == 1105 and "keyword" in b["reasons"]
    assert fetch.await_count == 1 and smart.scan.await_count == 2
    assert result["stats"]["samples"] == 7
    assert result["stats"]["refinements"] == 1
    assert not a["terms"][0]["subtitle"]
    assert b["terms"][0]["subtitle"][0]["at_frame"]
