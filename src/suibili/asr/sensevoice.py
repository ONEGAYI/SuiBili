"""SenseVoiceDesktop CLI adapter. The BAT bridge forwards its arguments to WSL Bash."""

import asyncio
import os
import re
import shutil
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from suibili.contracts import SuiError

from .config import LocalCli, ProviderConfig
from .router import BackendUnavailable, Recognition, Segment

_TIMESTAMP = re.compile(r"([0-9]{2,}):([0-5][0-9]):([0-5][0-9]),([0-9]{3})")
_MAX_SRT_BYTES = 4 * 1024 * 1024


def _milliseconds(value: str) -> int:
    match = _TIMESTAMP.fullmatch(value.strip())
    if not match:
        raise ValueError
    h, m, s, ms = map(int, match.groups())
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def _segments(text: str) -> list[Segment]:
    # SVD only inserts blank lines between VAD groups. Within a group, a number
    # starts a new cue *only* if followed by a timing line. Keep numeric speech.
    def looks_like_interval(line: str) -> bool:
        return "-->" in line or bool(re.match(r"\s*[0-9]+:[0-9]+:[0-9]+[,.][0-9]+", line))

    lines = text.strip().splitlines()
    segments = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        if not lines[i].strip().isdecimal() or i + 1 >= len(lines):
            raise ValueError
        start, end = lines[i + 1].split("-->")
        i += 2
        first = i
        while i < len(lines) and lines[i].strip():
            if (
                lines[i].strip().isdecimal()
                and i + 1 < len(lines)
                and looks_like_interval(lines[i + 1])
            ):
                break
            if looks_like_interval(lines[i]):
                raise ValueError  # orphaned timing line, never return it as speech
            i += 1
        segments.append(
            Segment(
                start_ms=_milliseconds(start),
                end_ms=_milliseconds(end),
                text="\n".join(lines[first:i]),
            )
        )
    if not segments:
        raise ValueError
    return segments


def _read_srt(path: Path) -> Recognition:
    """Parse the complete output or reject it. Do not guess a language from SRT."""
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        with path.open("rb") as fh:
            raw = fh.read(_MAX_SRT_BYTES + 1)
        if len(raw) > _MAX_SRT_BYTES:
            raise ValueError
        return Recognition(language="und", segments=_segments(raw.decode("utf-8-sig")))
    except (ValueError, OSError):
        raise SuiError("asr_result_invalid") from None


def _check_path(path: Path) -> None:
    # The Windows shim uses delayed expansion, then inserts %* into bash -c.
    # Validate both the launcher and the app-owned staging paths before spawning.
    value = path.as_posix()
    if (
        not path.is_absolute()
        or value.startswith("//")
        or not re.fullmatch(r"(?:[A-Za-z]:)?/[\w ./-]+", value)
        or ".." in path.parts
    ):
        raise SuiError("asr_unsafe_path")


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Stop only the owned process tree; never shut down the user's WSL distro."""
    if proc.returncode is not None:
        return
    if proc.pid:
        try:
            if os.name == "nt":
                taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                await asyncio.to_thread(
                    subprocess.run,
                    [str(taskkill), "/pid", str(proc.pid), "/t", "/f"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def _execute(args: list[str], directory: Path) -> None:
    # No remote URLs, Bilibili login state, provider tokens or tool output in diagnostics.
    allowed = {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATH",
        "PATHEXT",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "HOME",
        "LOCALAPPDATA",
        "APPDATA",
        "TEMP",
        "TMP",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PSMODULEPATH",
        "LANG",
        "LC_ALL",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
        )
    except OSError:
        raise BackendUnavailable from None
    try:
        code = await proc.wait()
    except asyncio.CancelledError:
        await _stop(proc)
        raise
    if code != 0:
        raise SuiError("asr_backend_error")


class SenseVoiceDesktop:
    """The installed timestamp mode uses a fixed SenseVoiceSmall model."""

    async def transcribe(self, audio: Path, *, config: ProviderConfig) -> Recognition:
        if not isinstance(config, LocalCli) or config.adapter != "sensevoice_desktop":
            raise SuiError("asr_config_invalid")
        if not config.model_ready:
            raise SuiError("asr_model_not_ready")
        if config.model not in (None, "SenseVoiceSmall", "iic/SenseVoiceSmall"):
            raise SuiError("asr_config_invalid")
        if config.device is not None and not re.fullmatch(r"cpu|cuda(?::[0-9]+)?", config.device):
            raise SuiError("asr_config_invalid")

        executable = Path(config.executable)
        _check_path(executable)
        parent = audio.parent.resolve()
        _check_path(parent)
        if not executable.is_file():
            raise BackendUnavailable
        # WSL must be able to reach the working volume. Do not forward caller filenames.
        with TemporaryDirectory(prefix="asr-", dir=parent) as raw_directory:
            directory = Path(raw_directory)
            source, target = directory / "input.wav", directory / "out.srt"
            shutil.copyfile(audio, source)
            args = [
                str(executable),
                "cli",
                str(source),
                "-f",
                "srt",
                "--timestamp",
                "segment",
                "-l",
                "auto",
                "-o",
                str(target),
            ]
            if config.device:
                args.extend(["--device", config.device])
            await _execute(args, directory)
            return _read_srt(target)
