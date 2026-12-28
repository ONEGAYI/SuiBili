"""Local daily retention and sanitised traces, never a real account."""

import asyncio
import io
import json
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from suibili import app, cli
from suibili.network import Network


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    return tmp_path


def records(home):
    paths = list((home / "logs").glob("suibili-*.jsonl"))
    assert paths
    return [json.loads(s) for p in paths for s in p.read_text(encoding="utf-8").splitlines()]


@pytest.mark.skipif(os.name != "nt", reason="Windows login")
@pytest.mark.parametrize(
    "host,reason",
    [("account.bilibili.com", "QR_KEY_MISMATCH"), ("private.invalid", "QR_HOST_REJECTED")],
)
async def test_scan_error_has_an_actionable_but_private_trace(home, monkeypatch, host, reason):
    def generate(request):
        assert request.url.path.endswith("/generate")
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "url": f"https://{host}/h5/account-h5/auth/scan-web?qrcode_key=PRIVATE_A",
                    "qrcode_key": "PRIVATE_B",
                },
            },
        )

    monkeypatch.setattr(app, "Network", lambda: Network(transport=httpx.MockTransport(generate)))
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr(sys, "stdout", Mock(isatty=lambda: True))
    monkeypatch.setattr(cli, "_show_qr", pytest.fail)
    assert await cli.login() == {"error": "AUTH_RESPONSE_INVALID"}
    log = records(home)
    row = log[-1]
    assert (row["source"], row["operation"], row["stage"]) == ("cli", "login", "qr_start")
    assert row["level"] == "error" and row["code"] == "AUTH_RESPONSE_INVALID"
    assert row["reason"] == reason and row["http_status"] == 200 and row["api_code"] == 0
    assert row["duration_ms"] >= 0 and row["request_id"]
    assert len({x["request_id"] for x in log}) == 1
    for marker in ("PRIVATE", "qrcode_key", "https://", "private.invalid", str(home)):
        assert marker not in str(log)


async def test_interleaved_requests_no_raw_errors_or_video_identity(home, monkeypatch):
    async def fail(url):
        await asyncio.sleep(0)
        raise RuntimeError("PRIVATE_TOKEN: https://secret.invalid/?key=PRIVATE")

    monkeypatch.setattr(app.Network, "video", AsyncMock(side_effect=fail))
    await asyncio.gather(app.video("PRIVATE_VIDEO"), app.doctor())
    log = records(home)
    assert "PRIVATE" not in str(log) and "secret.invalid" not in str(log)
    ends = [r for r in log if r["event"] == "finish"]
    assert len({r["request_id"] for r in ends}) == len(ends) == 2
    assert {r["operation"]: r["code"] for r in ends} == {"video": "INTERNAL_ERROR", "doctor": "OK"}


async def test_seven_local_dates_cleanup_after_idle_and_new_day(home, monkeypatch):
    from suibili import diagnostics

    today = date(2027, 1, 2)
    folder = home / "logs"
    folder.mkdir()
    for d in (1, 6, 7, 20):
        (folder / f"suibili-{today - timedelta(days=d)}.jsonl").write_text("broken")
    for file in ("notes.jsonl", "suibili-2026-99-99.jsonl", "other-2020-01-01.jsonl"):
        (folder / file).touch()
    monkeypatch.setattr(diagnostics, "_today", lambda: today)
    await app.status()
    assert (folder / "suibili-2027-01-02.jsonl").is_file()
    assert (folder / "suibili-2026-12-27.jsonl").exists()
    assert not (folder / "suibili-2026-12-26.jsonl").exists()
    assert not (folder / "suibili-2026-12-13.jsonl").exists()
    today += timedelta(days=1)
    await app.status()
    assert not (folder / "suibili-2026-12-27.jsonl").exists()
    assert (folder / "suibili-2027-01-03.jsonl").exists()
    assert (folder / "notes.jsonl").exists()
    assert (folder / "suibili-2026-99-99.jsonl").exists()
    assert (folder / "other-2020-01-01.jsonl").exists()


async def test_logs_cli_filter_no_echo_on_corrupt_row(home):
    assert "error" in await app.video("PRIVATE_INVALID")
    await app.doctor()
    error = next(r for r in records(home) if r["level"] == "error")
    with next((home / "logs").glob("*.jsonl")).open("a") as f:
        f.write("UNTRUSTED_BROKEN_ROW\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "suibili",
            "logs",
            "--level",
            "error",
            "--limit",
            "1",
            "--request-id",
            error["request_id"],
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [error]
    assert "UNTRUSTED" not in result.stdout + result.stderr


def test_concurrent_writers_keep_complete_traces(home):
    command = [
        sys.executable,
        "-c",
        "from suibili.diagnostics import operation; from suibili.app import home\n"
        "for _ in range(10):\n    with operation(home(), 'status'): pass",
    ]

    def run(_):
        return subprocess.run(command, capture_output=True, timeout=20)

    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(run, range(3)):
            assert result.returncode == 0 and not result.stderr
    log = records(home)
    assert len(log) == 60
    assert Counter(row["event"] for row in log) == {"start": 30, "finish": 30}
    assert set(Counter(row["request_id"] for row in log).values()) == {2}


async def test_unexpected_error_text_never_reaches_trace_or_public_result(home, monkeypatch):
    from suibili.contracts import SuiError

    raw = SuiError("unexpected: PRIVATE_COOKIE", reason="https://private.invalid/?token=PRIVATE")
    monkeypatch.setattr(app.Network, "video", AsyncMock(side_effect=raw))
    assert await app.video("av42") == {"error": "INTERNAL_ERROR"}
    assert "PRIVATE" not in str(records(home))
    assert records(home)[-1]["code"] == "INTERNAL_ERROR"


async def test_unwritable_log_directory_does_not_break_reading(home, monkeypatch):
    (home / "logs").write_text("not a directory")
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    assert (await app.status())["logged_in"] is False
    assert "LOG_UNAVAILABLE" in err.getvalue() and str(home) not in err.getvalue()
