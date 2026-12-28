"""Offline fake adapters only. No installed recognizer, model or real recording is used."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from suibili.asr import (
    Recognition,
    build_backends,
    load_config,
    transcribe,
)
from suibili.contracts import SuiError


def configure(
    tmp_path,
    *,
    enabled=True,
    ready=True,
    device="cuda:0",
    model="SenseVoiceSmall",
    adapter="sensevoice_desktop",
    script="local speech.bat",
):
    exe = tmp_path / script
    if not exe.exists():
        exe.write_text("@exit /b 1\n", encoding="ascii")
    path = tmp_path / "config.toml"
    path.write_text(
        f'[asr]\nenabled={str(enabled).lower()}\npreferred="custom"\n'
        f'[asr.providers.custom]\ntype="local_cli"\nexecutable="{exe.as_posix()}"\n'
        + (f'adapter="{adapter}"\n' if adapter else "")
        + (f"model_ready={str(ready).lower()}\n" if ready is not None else "")
        + (f'device="{device}"\n' if device else "")
        + (f'model="{model}"\n' if model else ""),
        encoding="utf-8",
    )
    return load_config(path)


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "原始 & %音频.wav"
    path.write_bytes(b"fake pcm")
    return path


@pytest.fixture
def launcher(monkeypatch):
    state = SimpleNamespace(
        calls=[],
        status=0,
        output="\ufeff1\r\n00:00:00,005 --> 00:00:01,233\r\n第一\r\n行\r\n\r\n"
        "2\r\n00:01:05,010 --> 00:01:06,070\r\n第二行\r\n",
    )

    async def launch(*args, **kwargs):
        state.calls.append((args, kwargs))
        source = Path(args[2])
        target = Path(args[args.index("-o") + 1])
        assert source.read_bytes() == b"fake pcm"
        if state.output is not None:
            target.write_text(state.output, encoding="utf-8", newline="")

        async def wait():
            return state.status

        return SimpleNamespace(wait=wait)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    return state


async def run(config, audio):
    return await transcribe(config, audio, build_backends(config), has_subtitles=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "device,model", [("cuda:0", "SenseVoiceSmall"), ("cpu", "iic/SenseVoiceSmall"), (None, None)]
)
async def test_local_srt_uses_private_paths_and_preserves_milliseconds(
    tmp_path, audio, launcher, device, model
):
    result = await run(configure(tmp_path, device=device, model=model), audio)
    assert result.provider == "custom"
    assert [(s.start_ms, s.end_ms, s.text) for s in result.segments] == [
        (5, 1233, "第一\n行"),
        (65010, 66070, "第二行"),
    ]
    [(args, kwargs)] = launcher.calls
    work = Path(kwargs["cwd"])
    assert work.parent == audio.parent and not work.exists()
    assert args == (
        str(tmp_path / "local speech.bat"),
        "cli",
        str(work / "input.wav"),
        "-f",
        "srt",
        "--timestamp",
        "segment",
        "-l",
        "auto",
        "-o",
        str(work / "out.srt"),
        *(("--device", device) if device else ()),
    )
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert audio.read_bytes() == b"fake pcm"


@pytest.mark.asyncio
async def test_disabled_old_or_unconfirmed_settings_never_start_svd(tmp_path, audio, launcher):
    disabled = configure(tmp_path, enabled=False)
    assert build_backends(disabled) == {}
    assert await run(disabled, audio) is None
    for ready in (False, None):
        with pytest.raises(SuiError, match="^asr_model_not_ready$"):
            await run(configure(tmp_path, ready=ready), audio)
    for adapter in (None, "unknown"):
        with pytest.raises(SuiError, match="^asr_backend_missing$"):
            await run(configure(tmp_path, adapter=adapter, ready=None), audio)
    assert not launcher.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "override,code",
    [
        ({"device": "cuda:0 && command"}, "asr_config_invalid"),
        ({"device": "cuda:0 --foo"}, "asr_config_invalid"),
        ({"model": "ignored-other-model"}, "asr_config_invalid"),
        ({"script": "oops!name.bat"}, "asr_unsafe_path"),
        ({"script": "oops%name.bat"}, "asr_unsafe_path"),
    ],
)
async def test_reject_unsupported_or_ambiguous_arguments(tmp_path, audio, launcher, override, code):
    with pytest.raises(SuiError, match=f"^{code}$"):
        await run(configure(tmp_path, **override), audio)
    assert not launcher.calls


@pytest.mark.asyncio
async def test_reject_shell_metacharacters_in_wsl_parent(tmp_path, launcher):
    parent = tmp_path / "bad$place"
    parent.mkdir()
    source = parent / "clip.wav"
    source.write_bytes(b"fake pcm")
    with pytest.raises(SuiError, match="^asr_unsafe_path$"):
        await run(configure(tmp_path), source)
    assert not launcher.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        None,
        "",
        "sensitive diagnostic",
        "1\n00:61:00,002 --> 00:61:01,002\nBad",
        "1\n00:00:07,000 --> 00:00:06,000\nBad",
        "1\n00:00:03,000 --> 00:00:04,000\nok\n\n2\nBad",
    ],
)
async def test_output_must_be_complete_valid_srt(tmp_path, audio, launcher, output):
    launcher.output = output
    with pytest.raises(SuiError, match="^asr_result_invalid$"):
        await run(configure(tmp_path), audio)
    assert not Path(launcher.calls[0][1]["cwd"]).exists()


@pytest.mark.asyncio
async def test_svd_adjacent_and_blank_separated_blocks_keep_numeric_and_multiline_text(
    tmp_path, audio, launcher
):
    launcher.output = (
        "1\n00:00:00,000 --> 00:00:01,000\n测试\n2026\n这是下一行\n"
        "2\n00:00:01,000 --> 00:00:02,001\n123\n\n"
        "3\n00:00:02,333 --> 00:00:05,000\n内容\n"
        "4\n00:00:05,000 --> 00:00:06,500\n第 4 段\n5\n"
    )
    result = await run(configure(tmp_path), audio)
    assert [(s.start_ms, s.end_ms, s.text) for s in result.segments] == [
        (0, 1000, "测试\n2026\n这是下一行"),
        (1000, 2001, "123"),
        (2333, 5000, "内容"),
        (5000, 6500, "第 4 段\n5"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tail",
    [
        "2\n00:00:02,000 --> 00:61:01,001\n损坏",
        "2\n00:00:02,000 --> 缺失\n损坏",
        "2\n00:00:02,000 -> 00:00:03,000\n损坏",
        "2\n00:00:02,000 --> 00:00:03,000\n",
        "00:00:02,000 --> 00:00:03,000\n缺少序号",
        "2\n00:00:02,000 --> 00:00:03,000\n3\n00:00:03,000 --> 00:00:04,000\n内容",
    ],
)
async def test_svd_adjacent_broken_intervals_are_not_cue_text(tmp_path, audio, launcher, tail):
    launcher.output = "1\n00:00:00,000 --> 00:00:01,000\n正常\n" + tail
    with pytest.raises(SuiError, match="^asr_result_invalid$"):
        await run(configure(tmp_path), audio)


@pytest.mark.asyncio
async def test_process_error_is_sanitized_and_never_uses_partial_srt(tmp_path, audio, launcher):
    launcher.status = 7
    with pytest.raises(SuiError, match="^asr_backend_error$"):
        await run(configure(tmp_path), audio)
    assert not Path(launcher.calls[0][1]["cwd"]).exists()


@pytest.mark.asyncio
async def test_different_adapter_selected_by_explicit_registry_only(tmp_path, audio, launcher):
    class Other:
        async def transcribe(self, audio, *, config):
            return Recognition(language="en", segments=[dict(start_ms=0, end_ms=1, text="other")])

    conf = configure(tmp_path, adapter="other", model="another", ready=None)
    selected = build_backends(conf, factories={"other": Other})
    result = await transcribe(conf, audio, selected, has_subtitles=False)
    assert result.segments[0].text == "other"
    assert not launcher.calls


@pytest.mark.asyncio
async def test_cancel_waits_for_owned_child_before_cleaning_files(tmp_path, audio, monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    class Process:
        returncode = None
        pid = None

        async def wait(self):
            started.set()
            await stopped.wait()
            return self.returncode

        def kill(self):
            self.returncode = 1
            stopped.set()

    async def launch(*args, **kwargs):
        nonlocal work
        work = Path(kwargs["cwd"])
        return Process()

    work = None
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    task = asyncio.create_task(run(configure(tmp_path), audio))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and not work.exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="test Windows BAT quoting with a stand-in")
async def test_fake_bat_receives_srt_arguments_with_spaces(tmp_path, audio):
    parent = tmp_path / "speech test"
    parent.mkdir()
    audio = audio.rename(parent / "source.wav")
    conf = configure(parent)
    (parent / "local speech.bat").write_text(
        '@echo off\nif not "%~1"=="cli" exit /b 1\nif not exist "%~2" exit /b 2\n'
        'if not "%~9"=="-o" exit /b 3\nshift\n'
        '>"%~9" echo 1\n>>"%~9" echo 00:00:00,000 --^> 00:00:01,001\n>>"%~9" echo ok\n'
        "exit /b 0\n",
        encoding="ascii",
    )
    result = await run(conf, audio)
    assert result.segments[0].end_ms == 1001
