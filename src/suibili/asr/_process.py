"""Run a local recognizer without forwarding account state or diagnostic output."""

import asyncio
import os
import signal
import subprocess
from pathlib import Path
from typing import BinaryIO

from suibili.contracts import SuiError


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Stop only the process tree owned by this request."""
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


async def execute(
    args: list[str], directory: Path, *, stdout: BinaryIO | int = subprocess.DEVNULL
) -> None:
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
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
    except OSError:
        raise SuiError("asr_unavailable") from None
    try:
        code = await proc.wait()
    except asyncio.CancelledError:
        await _stop(proc)
        raise
    if code != 0:
        raise SuiError("asr_backend_error")
