"""Structured, local-only operation traces. No free-form messages, URLs or payloads."""

import asyncio
import json
import re
import sys
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic
from uuid import uuid4

from filelock import FileLock

from . import __version__
from .contracts import SuiError

RETENTION_DAYS = 7
_NAME = re.compile(r"suibili-(\d{4}-\d{2}-\d{2})\.jsonl")
_STAGES = {
    "login",
    "logout",
    "status",
    "doctor",
    "video",
    "qr_start",
    "qr_poll",
    "qr_display",
    "profile",
    "cookie_info",
    "correspond",
    "refresh",
    "confirm",
    "fingerprint",
    "session_load",
    "session_save",
    "session_clear",
    "short_link",
    "video_view",
    "covers",
    "video_covers",
    "asr_config",
    "list_videos",
    "history",
    "toview",
    "folders",
    "favorites",
    "favorite_membership",
    "favorite_ids",
    "propose",
    "open_proposal",
    "proposal_status",
    "player",
    "summary",
    "search",
    "uploads",
    "popular",
    "discover",
    "comments",
    "replies",
    "danmaku",
    "subtitle",
    "wbi",
    "extract",
    "media",
    "playurl",
    "media_fetch",
    "frame_scan",
    "frame_select",
    "ocr",
    "correlate",
    "ffmpeg",
    "asr",
    "transcribe",
    "note",
    "note_save",
    "note_index",
    "reindex",
    "find",
}
_source = ContextVar("suibili_source", default="cli")


def _today() -> date:
    return date.today()


def _files(folder: Path, today: date) -> Iterator[tuple[date, Path]]:
    """Called under the writer lock. Never remove unrelated files or follow links."""
    oldest = today - timedelta(days=RETENTION_DAYS - 1)
    for path in folder.glob("suibili-*.jsonl"):
        match = _NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            day = date.fromisoformat(match[1])
        except ValueError:
            continue
        if day < oldest:
            path.unlink(missing_ok=True)
        elif day <= today:
            yield day, path


@contextmanager
def _locked(folder: Path) -> Iterator[None]:
    if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
        raise OSError("Unsafe log directory")
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    with FileLock(folder / ".writer.lock", timeout=1):
        yield


def recent(
    home: Path,
    *,
    limit: int = 30,
    level: str | None = None,
    request_id: str | None = None,
) -> list[dict]:
    folder = home / "logs"
    if not folder.exists():
        return []
    rows: deque[dict] = deque(maxlen=limit)
    try:
        with _locked(folder):
            files = sorted(_files(folder, _today()))
        for _, path in files:
            with path.open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(row, dict) or row.get("event") not in ("start", "finish"):
                        continue
                    if level and row.get("level") != level:
                        continue
                    if request_id and row.get("request_id") != request_id:
                        continue
                    rows.append(row)
    except OSError:
        raise SuiError("LOG_UNAVAILABLE") from None
    return list(rows)


@dataclass
class _Trace:
    folder: Path
    operation: str
    stage: str
    request_id: str = field(default_factory=lambda: uuid4().hex[:16])
    started: float = field(default_factory=monotonic)
    http_status: int | None = None
    api_code: int | None = None
    warned: bool = False
    media_redirects: int = 0
    media_backups: int = 0
    media_redirect_target: str | None = None

    def record(self, event: str, code: str, reason: str | None = None) -> None:
        row = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "version": __version__,
            "request_id": self.request_id,
            "source": _source.get(),
            "operation": self.operation,
            "stage": self.stage,
            "event": event,
            "level": "info" if code in ("START", "OK") else "error",
            "code": code,
            "duration_ms": round(1000 * (monotonic() - self.started)),
            "reason": reason,
            "http_status": self.http_status,
            "api_code": self.api_code,
        }
        if self.media_redirects:
            row.update(
                media_redirects=self.media_redirects,
                media_redirect_target=self.media_redirect_target,
                media_backups=self.media_backups,
            )
        try:
            day = _today()
            with _locked(self.folder):
                list(_files(self.folder, day))
                path = self.folder / f"suibili-{day}.jsonl"
                if path.is_symlink():
                    raise OSError("Unsafe log file")
                with path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
        except OSError:
            # Never turn a successful login into a reported failure or break stdio framing.
            if not self.warned:
                self.warned = True
                print("SuiBili: LOG_UNAVAILABLE", file=sys.stderr)


_current: ContextVar[_Trace | None] = ContextVar("suibili_trace", default=None)


@contextmanager
def mcp_call() -> Iterator[None]:
    token = _source.set("mcp")
    try:
        yield
    finally:
        _source.reset(token)


def is_mcp() -> bool:
    return _source.get() == "mcp"


@contextmanager
def operation(home: Path, name: str) -> Iterator[None]:
    name = name if name in _STAGES else "other"
    trace = _Trace(home / "logs", name, name)
    token = _current.set(trace)
    try:
        trace.record("start", "START")
        try:
            yield
        except SuiError as exc:
            trace.record("finish", exc.code, exc.reason)
            raise
        except (asyncio.CancelledError, KeyboardInterrupt):
            trace.record("finish", "CANCELLED")
            raise
        except Exception:
            trace.record("finish", "INTERNAL_ERROR")
            raise
        else:
            trace.record("finish", "OK")
    finally:
        _current.reset(token)


def stage(name: str) -> None:
    if trace := _current.get():
        trace.stage = name if name in _STAGES else "other"
        trace.http_status = trace.api_code = None


def media_redirect(target: str, *, backup: bool = False) -> None:
    if trace := _current.get():
        trace.media_redirects += 1
        trace.media_redirect_target = target if target in {"trusted_cdn", "external"} else "invalid"
        trace.media_backups += int(backup)


def http_status(value: int) -> None:
    if (trace := _current.get()) and type(value) is int and 100 <= value < 600:
        trace.http_status = value


def api_code(value: int) -> None:
    if (trace := _current.get()) and type(value) is int and -1_000_000 < value < 1_000_000:
        trace.api_code = value
