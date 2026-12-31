"""V0.3 application integration. Only synthetic data and isolated homes."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from suibili import app, asr, diagnostics
from suibili.contracts import SuiError


def test_media_codes_and_trace(tmp_path):
    for code in (
        "MEDIA_UNAVAILABLE",
        "MEDIA_TOO_LARGE",
        "MEDIA_SOURCE_REJECTED",
        "RESOLVER_UNAVAILABLE",
        "FFMPEG_UNAVAILABLE",
        "MEDIA_FAILED",
        "MEDIA_TIMEOUT",
        "MEDIA_OUTPUT_ERROR",
        "asr_provider_unknown",
        "asr_unsafe_path",
        "asr_disabled",
    ):
        assert SuiError(code).code == code
    with diagnostics.operation(tmp_path, "media"):
        diagnostics.stage("media_fetch")
    assert diagnostics.recent(tmp_path, limit=1)[0]["stage"] == "media_fetch"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.delenv("SUIBILI_MCP_ACCESS", raising=False)
    return tmp_path


async def test_mcp_media_and_asr_need_separate_grants(isolated):
    with diagnostics.mcp_call():
        assert await app.media("av42") == {"error": "ACCESS_DENIED"}
        assert await app.transcribe("av42") == {"error": "ACCESS_DENIED"}


@pytest.mark.parametrize("action", [app.media, app.transcribe])
async def test_conflicting_resolver_never_touches_account(isolated, monkeypatch, action):
    credentials = AsyncMock(return_value={"SESSDATA": "synthetic"})
    monkeypatch.setattr(app.Session, "cookies", credentials)
    video = AsyncMock(side_effect=AssertionError("no metadata call"))
    monkeypatch.setattr("suibili.network.Api.detail", video)
    assert await action("av42", account=True, resolver="yt-dlp") == {"error": "INVALID_REQUEST"}
    credentials.assert_not_called()
    video.assert_not_called()


async def test_disabled_asr_never_calls_video_api(isolated, monkeypatch):
    api = AsyncMock()
    monkeypatch.setattr(app, "_content", api)
    assert await app.transcribe("av42", force=True) == {"error": "asr_disabled"}
    api.assert_not_awaited()


async def test_doctor_describes_optional_tools_without_revealing_paths(isolated, monkeypatch):
    monkeypatch.setattr(
        "shutil.which", lambda key: "/private/bin/ffmpeg" if key == "ffmpeg" else None
    )
    result = await app.doctor()
    assert result["media"] == {"ffmpeg": True, "yt_dlp": False, "count": 6}
    assert "/private" not in str(result)


@pytest.fixture
def fake_pipeline(isolated, monkeypatch):
    from suibili.media import pipeline

    meta = {"bvid": "BV1234567890", "cid": 441, "page": 2, "duration_sec": 50, "mid": 12, "aid": 42}
    api = AsyncMock()
    api.detail.return_value = meta
    monkeypatch.setattr(app, "_content", AsyncMock(return_value=api))
    data = AsyncMock(return_value={"video": None, "audio": None, "bytes_received": 300})
    monkeypatch.setattr(pipeline, "fetch_streams", data)

    async def fake_render(streams, output, *, mode, timestamps_ms, **kwargs):
        path = output / ("audio.wav" if mode == "audio" else "grid.jpg")
        path.write_bytes(b"fake")
        return {"paths": [path], "timestamps_ms": timestamps_ms}

    monkeypatch.setattr(pipeline, "render", fake_render)
    settings = asr.AsrConfig.model_validate(
        {
            "enabled": True,
            "default": "fixture",
            "providers": {
                name: {"type": "cli", "executable": "/mock/engine"} for name in ("fixture", "other")
            },
        }
    )
    monkeypatch.setattr(asr, "load_config", lambda path: settings)
    backend = AsyncMock()

    async def reply(config, audio, **kwargs):
        return asr.Transcript(
            provider=config.default,
            language="zh",
            segments=(
                asr.Segment(start_ms=100, end_ms=500, text="测试"),
                asr.Segment(start_ms=900, end_ms=1020, text="末尾"),
            ),
        )

    backend.transcribe.side_effect = reply
    monkeypatch.setattr(asr, "transcribe", backend.transcribe)
    return meta, data, backend


@pytest.mark.parametrize(
    "status", ["available", "login_required", "unavailable", "forbidden", "rate_limited"]
)
async def test_automatic_asr_requires_confirmed_absence(fake_pipeline, monkeypatch, status):
    from suibili import reading

    meta, data, backend = fake_pipeline
    monkeypatch.setattr(
        reading, "extract", AsyncMock(return_value={**meta, "subtitle_status": status})
    )
    result = await app.transcribe("av42")
    assert result["skipped"] is True and result["subtitle_status"] == status
    data.assert_not_awaited()
    backend.transcribe.assert_not_awaited()


@pytest.mark.parametrize("force", [False, True])
async def test_local_timeline_offset_once_and_private_cleanup(fake_pipeline, monkeypatch, force):
    from suibili import reading

    meta, data, backend = fake_pipeline
    state = "available" if force else "none"
    check = AsyncMock(return_value={**meta, "subtitle_status": state})
    monkeypatch.setattr(reading, "extract", check)
    result = await app.transcribe("av42?p=2", force=force, start_ms=12345, duration_ms=1000)
    assert result["provider"] == "fixture" and result["source"] == "asr"
    assert result["items"] == [
        {"start_ms": 12445, "end_ms": 12845, "text": "测试"},
        {"start_ms": 13245, "end_ms": 13345, "text": "末尾"},
    ]
    assert result["page"] == 2 and "mid" not in result
    assert data.await_args.kwargs["audio"] and not data.await_args.kwargs["video"]
    assert backend.transcribe.await_count == 1
    assert not backend.transcribe.await_args.args[1].exists()
    if force:
        check.assert_not_awaited()


async def test_one_request_selection_keeps_default_and_force_gate(fake_pipeline, monkeypatch):
    from suibili import reading

    meta, _, backend = fake_pipeline
    monkeypatch.setattr(
        reading, "extract", AsyncMock(return_value={**meta, "subtitle_status": "available"})
    )
    assert (await app.transcribe("av42", provider="other"))["skipped"]
    backend.transcribe.assert_not_awaited()
    assert (await app.transcribe("av42", provider="other", force=True, duration_ms=1000))[
        "provider"
    ] == "other"
    assert (await app.transcribe("av42", force=True, duration_ms=1000))["provider"] == "fixture"


async def test_storyboard_fetches_only_video_preserves_timestamps(fake_pipeline):
    _, data, _ = fake_pipeline
    result = await app.media("av42?p=2", start_ms=12345, duration_ms=10000, count=6)
    times = result["timestamps_ms"]
    assert data.await_args.kwargs["timestamps_ms"] == times
    assert data.await_args.kwargs["start_ms"] == min(times)
    assert data.await_args.kwargs["end_ms"] == max(times) + 1
    assert len(set(times)) == 6 and 12345 <= min(times) < max(times) < 22345
    assert data.await_args.kwargs["video"] and not data.await_args.kwargs["audio"]
    assert Path(result["paths"][0]).read_bytes() == b"fake"
    assert not data.await_args.args[2].exists()
    assert result["bytes_received"] == 300


async def test_invalid_media_window_does_not_fetch(fake_pipeline):
    _, data, _ = fake_pipeline
    for params in (
        {"start_ms": 50000},
        {"count": 20},
        {"mode": "frames", "timestamps_ms": [-1]},
        {"mode": "clip", "duration_ms": 200000},
        {"mode": "audio", "duration_ms": 0},
    ):
        assert (await app.media("av42", **params))["error"] == "INVALID_REQUEST"
    data.assert_not_awaited()
