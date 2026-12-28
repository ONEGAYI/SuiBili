"""Bounded local OCR of already-rendered frames. No user commands or cloud fallback."""

import asyncio
import json
import os
import re
import stat
import subprocess
from contextlib import suppress
from pathlib import Path

from .vision import OcrLine, OcrPage

_SCRIPT = Path(__file__).with_name("ocr_win.ps1")
_CJK_GAP = re.compile(
    r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])|(?<=[，。！？：；、（])\s+|\s+(?=[，。！？：；、）])"
)


def _host() -> Path | None:
    if os.name != "nt" or not _SCRIPT.is_file():
        return None
    import win32api

    path = Path(win32api.GetSystemDirectory()) / "WindowsPowerShell/v1.0/powershell.exe"
    return path if path.is_file() else None


def _local(path: Path) -> bool:
    if not path.is_absolute() or path.as_posix().startswith("//"):
        return False
    try:
        if os.name == "nt":
            import win32file

            if win32file.GetDriveType(path.anchor) != win32file.DRIVE_FIXED:
                return False
            # Do not let a parent link/junction perform remote I/O during resolve().
            if any(
                parent.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                for parent in reversed(path.parents)
            ):
                return False
        return (
            path.suffix.lower() in {".png", ".jpg", ".jpeg"}
            and not path.is_symlink()
            and path.is_file()
            and path.resolve(strict=True) == path
        )
    except (OSError, ValueError, RuntimeError):
        return False


def _page(row: object) -> OcrPage:
    if not isinstance(row, dict) or not isinstance(row.get("lines"), list):
        return OcrPage("failed", [])
    lines = []
    for raw in row["lines"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
            continue
        box = raw.get("box")
        if not (
            isinstance(box, list)
            and len(box) == 4
            and all(type(n) in (int, float) for n in box)
            and 0 <= box[0] < box[2] <= 1
            and 0 <= box[1] < box[3] <= 1
        ):
            continue
        text = _CJK_GAP.sub("", raw["text"].strip())
        if text:
            lines.append(OcrLine(text, tuple(box)))
    if lines:
        return OcrPage("ok", lines)
    return OcrPage("failed" if row["lines"] else "empty", [])


async def recognize(paths: list[Path]) -> list[OcrPage]:
    """Preserve page order and isolate unreadable images; never log image text or paths."""
    if not paths:
        return []
    host = _host()
    if not host:
        return [OcrPage("unavailable", []) for _ in paths]
    pages = [OcrPage("failed", []) for _ in paths]
    if len(paths) > 12:
        return pages
    valid = [i for i, path in enumerate(paths) if _local(path)]
    if not valid:
        return pages

    # WinRT expands %SystemDrive%\ProgramData for its cache. Without the drive
    # Windows treats the placeholder as a literal directory in the caller's cwd.
    env = {
        k: os.environ[k]
        for k in ("SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP")
        if k in os.environ
    }
    if not env.get("SystemDrive"):
        env["SystemDrive"] = host.drive
    try:
        proc = await asyncio.create_subprocess_exec(
            str(host),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(_SCRIPT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return [OcrPage("unavailable", []) for _ in paths]
    payload = json.dumps([str(paths[i]) for i in valid], ensure_ascii=True).encode("ascii")
    try:
        async with asyncio.timeout(10 + 5 * len(valid)):
            output, _ = await proc.communicate(payload)
        if proc.returncode == 3:
            return [OcrPage("unavailable", []) for _ in paths]
        if proc.returncode:
            return pages
        results = json.loads(output)
    except (OSError, TimeoutError, ValueError, RecursionError):
        return pages
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    if isinstance(results, list) and len(results) == len(valid):
        for i, row in zip(valid, results, strict=True):
            pages[i] = _page(row)
    return pages
