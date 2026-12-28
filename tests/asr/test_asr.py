from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from suibili import asr
from suibili.asr import Recognition, describe, load_config
from suibili.contracts import SuiError


def test_example_and_summary_contain_no_sensitive_fields():
    example = Path(__file__).resolve().parents[2] / "config.example.toml"
    cfg = load_config(example)
    assert cfg.default == "desktop"
    assert describe(cfg) == {"enabled": False, "trigger": "when_no_subtitles", "provider_count": 2}
    assert {entry.type for entry in cfg.providers.values()} == {"cli", "http"}


def test_missing_and_syntax_errors_hide_paths_and_values(tmp_path):
    path = tmp_path / "private.toml"
    for content, code in [
        (None, "asr_config_missing"),
        ('[asr]\ndefault="private', "asr_config_syntax"),
        ('[asr]\napi_key="private"', "asr_config_invalid"),
    ]:
        if content is not None:
            path.write_text(content, encoding="utf-8")
        with pytest.raises(SuiError) as err:
            load_config(path)
        assert str(err.value) == code
        assert "private" not in str(err.value)


@pytest.mark.parametrize(
    "override",
    [
        {"executable": "relative.exe"},
        {"executable": "//server/speech.exe"},
        {"executable": "D:/script.cmd"},
        {"executable": "D:/tool.BAT"},
        {"args": "{audio}"},
        {"args": ["decode"]},
        {"args": ["{audio}", "{audio}"]},
        {"args": ["--file={audio}"]},
        {"args": ["\0", "{audio}"]},
        {"timeout_sec": 0},
        {"api_key": "secret"},
        {"adapter": "other"},
        {"device": "cpu"},
        {"model_ready": True},
    ],
)
def test_reject_untrusted_or_ambiguous_provider(override):
    with pytest.raises(ValueError):
        asr.LocalCli.model_validate({"type": "cli", "executable": "D:/program.exe", **override})


async def test_disabled_or_subtitles_never_call_provider(tmp_path, monkeypatch):
    from suibili.asr import providers

    call = AsyncMock()
    monkeypatch.setattr(providers, "_cli", call)
    active = asr.AsrConfig.model_validate(
        {
            "enabled": True,
            "default": "a",
            "providers": {"a": {"type": "cli", "executable": "D:/a.exe"}},
        }
    )
    for cfg, state in ((load_config(), False), (active, True), (active, None)):
        assert await asr.transcribe(cfg, tmp_path / "clip.wav", has_subtitles=state) is None
    call.assert_not_awaited()


@pytest.mark.parametrize(
    "row",
    [
        {"start": 0.2, "end": 0.8, "start_ms": 10, "end_ms": 800},
        {"start": 0.1, "end": 0.1001},
        {"start": False, "end": 0.8},
        {"start": 0.1, "end": "2"},
        {"start_ms": 1.5, "end_ms": 10},
    ],
)
def test_ambiguous_segment_is_rejected(row):
    with pytest.raises(ValueError):
        asr.Segment.model_validate({**row, "text": "hello"})


@pytest.mark.parametrize(
    "start,end,text",
    [
        (-1, 5, "a"),
        (1, 1, "a"),
        (0, 1.5, "a"),
        (False, 1, "a"),
        (0, 1, "  "),
        (12, 13, "乱序"),
    ],
)
def test_result_timestamps_have_valid_order_and_units(start, end, text):
    with pytest.raises(ValueError):
        Recognition(
            language="zh",
            segments=[
                dict(start_ms=start, end_ms=end, text=text),
                dict(start_ms=10, end_ms=20, text="ok"),
            ],
        )
