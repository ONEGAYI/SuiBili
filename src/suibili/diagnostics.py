"""Structured, local-only operation traces. No free-form messages, URLs or payloads."""

import asyncio
import json
import re
import sys
from collections import Counter, deque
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
    "folder_info",
    "review_open",
    "review_execute",
    "review_covers",
    "propose",
    "open_proposal",
    "proposal_status",
    "player",
    "summary",
    "search",
    "search_uploaders",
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
    plan: str | None = None,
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
                    if plan and row.get("plan") != plan.upper():
                        continue
                    rows.append(row)
    except OSError:
        raise SuiError("LOG_UNAVAILABLE") from None
    return list(rows)


@dataclass
class _Call:
    stage: str
    endpoint: str
    phase: str
    method: str
    http_status: int | None = None
    api_code: int | None = None
    retry_after_sec: int | None = None


@dataclass
class _Review:
    plan: str
    requests: Counter = field(default_factory=Counter)
    reconciliation: dict[str, Counter] = field(default_factory=dict)
    writes_started: int = 0
    reading_back: bool = False
    last: _Call | None = None
    failures: dict[str, _Call] = field(default_factory=dict)
    outcome: str | None = None
    code: str = "OK"
    window: str | None = None

    def receipt(self, result: dict, *, lookup: bool = False) -> None:
        if result.get("window") in ("requested", "unavailable", "web"):
            self.window = result["window"]
            if self.window == "unavailable":
                self.code = "REVIEW_WINDOW_UNAVAILABLE"
        status = result.get("status")
        if status in (
            "empty",
            "pending",
            "running",
            "applied",
            "rejected",
            "expired",
            "stale",
            "partial",
            "uncertain",
            "failed",
        ):
            self.outcome = status
        # Opening the window or reading its previous receipt is not a new write.
        if lookup:
            return
        if result.get("error"):
            self.code = (
                "EXPIRED" if result["error"] == "EXPIRED" else SuiError(result["error"]).code
            )
        elif status in ("partial", "uncertain", "failed", "stale"):
            self.code = "REVIEW_INCOMPLETE"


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
    review: _Review | None = None
    partial_code: str | None = None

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
        if review := self.review:
            row.update(plan=review.plan, outcome=review.outcome)
            if self.operation.startswith("review_"):
                row.update(
                    source="web" if _source.get() == "web" else "desktop",
                    requests=dict(review.requests),
                    writes_started=review.writes_started,
                )
                if review.reconciliation:
                    row["reconciliation"] = review.reconciliation
            if review.window:
                row["window"] = review.window
            call = review.last if code == "OK" else review.failures.get(code)
            if call:
                row.update(
                    stage=call.stage,
                    endpoint=call.endpoint,
                    phase=call.phase,
                    method=call.method,
                    http_status=call.http_status,
                    api_code=call.api_code,
                    retry_after_sec=call.retry_after_sec,
                )
            elif code not in {"OK", "START"} and self.operation.startswith("review_"):
                row.update(stage=self.operation, http_status=None, api_code=None)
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
_call: ContextVar[_Call | None] = ContextVar("suibili_call", default=None)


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
def web_call() -> Iterator[None]:
    if is_mcp():
        raise SuiError("ACCESS_DENIED")
    token = _source.set("web")
    try:
        yield
    finally:
        _source.reset(token)


@contextmanager
def operation(home: Path, name: str, *, review: _Review | None = None) -> Iterator[None]:
    name = name if name in _STAGES else "other"
    trace = _Trace(home / "logs", name, name, review=review)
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
            trace.record(
                "finish", trace.review.code if trace.review else trace.partial_code or "OK"
            )
    finally:
        _current.reset(token)


def partial_error(code: str) -> None:
    """A usable prefix plus a resume cursor is not a fully successful read."""
    if trace := _current.get():
        trace.partial_code = SuiError(code).code


def _plan(plan_id: str) -> str:
    # Only the display prefix, never the full handoff identifier.
    return plan_id[:8].upper() if re.fullmatch("[a-fA-F0-9]{32}", plan_id) else ""


def proposal_result(result: dict) -> None:
    if trace := _current.get():
        trace.review = _Review(_plan(result["id"]))
        trace.review.receipt(result, lookup=True)


@contextmanager
def approval(home: Path, name: str, plan_id: str) -> Iterator[_Review]:
    review = _Review(_plan(plan_id))
    with operation(home, name, review=review):
        yield review


# Only literal endpoint names. No query, CDN object key, BV, folder ID or headers.
_READS = {
    "profile": "/x/web-interface/nav",
    "folders": "/x/v3/fav/folder/created/list-all",
    "favorite_membership": "/x/v3/fav/folder/created/list-all",
    "favorite_ids": "/x/v3/fav/resource/ids",
    "favorites": "/x/v3/fav/resource/list",
    "folder_info": "/x/v3/fav/folder/info",
    "video_view": "/x/web-interface/view",
    "covers": "cover_cdn",
}
_WRITES = {
    "favorite_move": "/x/v3/fav/resource/move",
    "favorite_copy": "/x/v3/fav/resource/copy",
    "favorite_deal": "/x/v3/fav/resource/deal",
    "favorite_batch_del": "/x/v3/fav/resource/batch-del",
    "favorite_edit": "/x/v3/fav/folder/edit",
    "favorite_del": "/x/v3/fav/folder/del",
}


_CHECKS = frozenset(
    """
    index_incomplete index_conflict index_missing index_refresh exact_fallback
    rename_owner rename_title rename_attr rename_intro rename_cover rename_count
    rename_type rename_lag rename_missing rename_flags
    """.split()
)


def _read_phase(trace: _Trace, review: _Review) -> str:
    if review.reading_back:
        return "readback"
    return "recheck" if trace.operation == "review_execute" else "review"


def reconcile(code: str, count: int = 1) -> None:
    """Count decisions separately from HTTP calls. Never log the compared values."""
    trace = _current.get()
    if not trace or not (review := trace.review):
        return
    if code in _CHECKS and type(count) is int and count > 0:
        phase = _read_phase(trace, review)
        review.reconciliation.setdefault(phase, Counter())[code] += count


@contextmanager
def endpoint(name: str) -> Iterator[None]:
    """Keep response and envelope together even when sibling requests finish later."""
    trace = _current.get()
    review = trace.review if trace else None
    if not review or (name not in _READS and name not in _WRITES):
        yield
        return
    write = name in _WRITES
    phase = "write" if write else _read_phase(trace, review)
    call = _Call(name, (_WRITES if write else _READS)[name], phase, "POST" if write else "GET")
    token = _call.set(call)
    try:
        yield
    except SuiError as exc:
        review.failures.setdefault(exc.code, call)
        raise
    finally:
        review.last = call
        _call.reset(token)


def begin_group() -> None:
    """A later group's preflight is not the previous POST's readback."""
    if (trace := _current.get()) and trace.review:
        trace.review.reading_back = False


def sending() -> None:
    if (call := _call.get()) and (trace := _current.get()) and trace.review:
        trace.review.requests[call.stage] += 1
        if call.method == "POST":
            trace.review.writes_started += 1
            trace.review.reading_back = True


def stage(name: str) -> None:
    if trace := _current.get():
        trace.stage = name if name in _STAGES else "other"
        trace.http_status = trace.api_code = None


def media_redirect(target: str, *, backup: bool = False) -> None:
    if trace := _current.get():
        trace.media_redirects += 1
        trace.media_redirect_target = target if target in {"trusted_cdn", "external"} else "invalid"
        trace.media_backups += int(backup)


def http_status(value: int, retry_after: str | None = None) -> None:
    if (trace := _call.get() or _current.get()) and type(value) is int and 100 <= value < 600:
        trace.http_status = value
        if isinstance(trace, _Call) and retry_after and re.fullmatch("[0-9]{1,7}", retry_after):
            trace.retry_after_sec = int(retry_after)


def api_code(value: int) -> None:
    if (
        (trace := _call.get() or _current.get())
        and type(value) is int
        and -1_000_000 < value < 1_000_000
    ):
        trace.api_code = value
