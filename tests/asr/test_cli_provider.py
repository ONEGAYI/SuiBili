"""Generic command transport: WAV staging, argument boundaries and timed JSON."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from suibili.asr import load_config, transcribe
from suibili.contracts import SuiError


@pytest.fixture
def fixture_cli(tmp_path, monkeypatch):
    exe = tmp_path / "语音 网关" / "program.exe"
    exe.parent.mkdir()
    exe.touch()
    settings = tmp_path / "config.toml"
    settings.write_text(
        '[asr]\nenabled=true\ndefault="speech"\n'
        '[asr.providers.speech]\ntype="cli"\nargs=["run", "{audio}", "--json"]\nexpect={scope="private"}\n'
        f'executable="{exe.as_posix()}"\n',
        encoding="utf-8",
    )
    audio = tmp_path / "视频 & 账号.wav"
    audio.write_bytes(b"fake audio")
    state = SimpleNamespace(
        exe=exe,
        config=load_config(settings),
        audio=audio,
        calls=[],
        raw=None,
        status=0,
        result={
            "scope": "private",
            "language": "auto",
            "model": "ignored-model",
            "device": "cuda",
            "precision": "fp16",
            "text": "第一句\n第二句",
            "duration_ms": 1700,
            "segments": [
                {"start_ms": 5, "end_ms": 900, "text": "第一句"},
                {"start_ms": 1000, "end_ms": 1700, "text": "第二句"},
            ],
        },
    )
    spawn = asyncio.create_subprocess_exec

    async def launch(*args, **kwargs):
        state.source = Path(args[2])
        state.calls.append((args, kwargs, state.source.read_bytes()))
        if state.raw is not None:
            kwargs["stdout"].write(state.raw)

            async def wait():
                return state.status

            return SimpleNamespace(wait=wait)
        return await spawn(
            sys.executable, "-I", "-B", "-c", f"print({json.dumps(state.result)!r})", **kwargs
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    return state


async def run(fixture_cli):
    cfg = fixture_cli.config
    return await transcribe(cfg, fixture_cli.audio, has_subtitles=False)


async def test_local_command_isolated_and_only_relative_cues_are_returned(fixture_cli, monkeypatch):
    for name in (
        "SUIBILI_HOME",
        "SUIBILI_MCP_ACCESS",
        "COOKIE",
        "PROVIDER_API_KEY",
        "MEDIA_URL",
    ):
        monkeypatch.setenv(name, "private")
    result = await run(fixture_cli)
    assert result.model_dump(mode="json") == {
        "source": "asr",
        "provider": "speech",
        "language": "und",
        "segments": fixture_cli.result["segments"],
    }
    [(args, options, copied)] = fixture_cli.calls
    work = fixture_cli.source.parent
    assert options["cwd"] == fixture_cli.exe.parent != work
    assert work.is_absolute() and not work.exists()
    assert copied == fixture_cli.audio.read_bytes() == b"fake audio"
    assert args == (
        str(fixture_cli.exe),
        "run",
        str(work / "input.wav"),
        "--json",
    )
    assert options["stdin"] == options["stderr"] == asyncio.subprocess.DEVNULL
    assert "private" not in options["env"].values()
    assert options["env"]["PATH"] == os.environ["PATH"]
    if os.name == "nt":
        assert options["creationflags"] & subprocess.CREATE_NO_WINDOW


@pytest.mark.skipif(os.name != "nt", reason="Windows locks a running process's cwd")
async def test_fixture_cli_worker_still_exiting_does_not_block_wav_cleanup(
    fixture_cli, monkeypatch
):
    # Keep a worker in the same cwd as the fixture_cli until after the result is returned.
    spawn = asyncio.create_subprocess_exec
    worker = None

    async def launch(*args, **kwargs):
        nonlocal worker
        worker = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.buffer.read(1)"],
            cwd=kwargs["cwd"],
            env=kwargs["env"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    cfg = fixture_cli.config
    try:
        result = await transcribe(cfg, fixture_cli.audio, has_subtitles=False)
        assert worker.poll() is None and result.segments[0].text == "第一句"
        assert not fixture_cli.source.parent.exists()
    finally:
        if worker is not None:
            worker.communicate(timeout=5)


async def test_unrelated_cleanup_failure_is_not_silenced(fixture_cli, monkeypatch):
    cleanup = tempfile.TemporaryDirectory.cleanup

    def fail_cleanup(directory):
        cleanup(directory)
        raise PermissionError("private path")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", fail_cleanup)
    with pytest.raises(SuiError, match="^asr_backend_error$"):
        await run(fixture_cli)


async def test_silent_local_result_is_not_a_fixture_cli_failure(fixture_cli):
    fixture_cli.result.update(segments=[], text="", language="zh")
    result = await run(fixture_cli)
    assert result.language == "zh" and result.segments == ()


@pytest.mark.parametrize(
    "bad",
    [
        {"scope": "other"},
        {"scope": "auto"},
        {"language": "private message"},
        {"duration_ms": 1699},
        {"duration_ms": "1700"},
        {"text": "不同的内容"},
        {"text": ""},
        {"segments": []},
        {"segments": [{"start_ms": False, "end_ms": 5, "text": "第一句第二句"}]},
        {"segments": [{"start_ms": 1, "end_ms": 1, "text": "第一句第二句"}]},
        {"segments": [{"start_ms": 2, "end_ms": 9, "text": "  "}]},
        {
            "segments": [
                {"start_ms": 0, "end_ms": 900, "text": "第一句"},
                {"start_ms": 899, "end_ms": 1000, "text": "第二句"},
            ]
        },
    ],
)
async def test_refuse_wrong_metadata_or_inconsistent_transcript(fixture_cli, bad):
    fixture_cli.result.update(bad)
    with pytest.raises(SuiError, match="^asr_result_invalid$"):
        await run(fixture_cli)
    assert not fixture_cli.source.parent.exists()


@pytest.mark.parametrize("bad", [b"private diagnostic", b"\xff", b"{}", b"[]", b"oversized"])
async def test_result_must_be_one_bounded_utf8_json_object(fixture_cli, bad):
    if bad == b"oversized":
        bad = json.dumps(fixture_cli.result).encode() + b" " * (4 * 1024 * 1024)
    fixture_cli.raw = bad
    with pytest.raises(SuiError, match="^asr_result_invalid$"):
        await run(fixture_cli)


@pytest.mark.parametrize(
    "key,duplicate",
    [
        ('"scope":', '"scope":"other",'),
        ('"scope":', r'"sc\u006fpe":"other",'),
        ('"duration_ms":', '"duration_ms":1,'),
        ('"segments":', '"segments":[],'),
        ('"start_ms":', '"start_ms":-1,'),
        ('"text":', '"text":"conflicting",'),
    ],
)
async def test_reject_duplicate_keys_before_any_value_can_be_overwritten(
    fixture_cli, key, duplicate
):
    fixture_cli.raw = json.dumps(fixture_cli.result).replace(key, duplicate + key, 1).encode()
    with pytest.raises(SuiError, match="^asr_result_invalid$"):
        await run(fixture_cli)


async def test_never_stage_audio_in_a_network_temp_directory(fixture_cli, monkeypatch):
    def unexpected_directory(*args, **kwargs):
        raise AssertionError("attempted to create a non-local directory")

    monkeypatch.setattr(tempfile, "gettempdir", lambda: "//server/share")
    monkeypatch.setattr(tempfile, "mkdtemp", unexpected_directory)
    with pytest.raises(SuiError, match="^asr_unsafe_path$"):
        await run(fixture_cli)
    assert not fixture_cli.calls


async def test_missing_executable_and_nonzero_exit_do_not_use_partial_output(fixture_cli):
    fixture_cli.raw = json.dumps(fixture_cli.result).encode()
    fixture_cli.status = 1
    with pytest.raises(SuiError, match="^asr_backend_error$"):
        await run(fixture_cli)
    assert not fixture_cli.source.parent.exists()
    fixture_cli.exe.unlink()
    with pytest.raises(SuiError, match="^asr_unavailable$"):
        await run(fixture_cli)
    assert len(fixture_cli.calls) == 1


async def test_cancel_stops_owned_process_before_discarding_wav(fixture_cli, monkeypatch):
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
            assert (self.directory / "input.wav").is_file()
            self.returncode = 1
            stopped.set()

    process = Process()

    async def launch(*args, **options):
        process.directory = Path(args[2]).parent
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    task = asyncio.create_task(run(fixture_cli))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and not process.directory.exists()
