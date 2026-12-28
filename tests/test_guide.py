"""The installed tutorial is one offline, UTF-8 source across all entry points."""

import os
import subprocess
import sys

import pytest


@pytest.fixture
def invoke(tmp_path):
    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "suibili", *args],
            env={**os.environ, "SUIBILI_HOME": "not-an-absolute-path", "PYTHONIOENCODING": "utf-8"},
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=12,
        )

    return cli


def test_workflow_is_discoverable_without_an_account(invoke):
    start = invoke("help")
    assert start.returncode == 0 and "suibili help workflow" in start.stdout
    chapter = invoke("help", "workflow")
    assert chapter.returncode == 0
    for token in (
        "bili_extract",
        "bili_media",
        "bili_note",
        "bili_find",
        "lead",
        "points",
        "timestamps_ms",
        "--at-ms",
        "created=false",
    ):
        assert token in chapter.stdout
    assert "## troubleshooting" not in chapter.stdout
    bad = invoke("help", "../../config.toml")
    assert bad.returncode != 0 and "workflow" in bad.stderr


def test_layout_is_a_standalone_offline_chapter(invoke, tmp_path):
    layout = invoke("help", "layout")
    assert layout.returncode == 0, layout.stderr
    assert layout.stdout.startswith("## layout · ")
    assert layout.stdout in invoke("help", "all").stdout
    assert "suibili help layout" in invoke("help").stdout
    workflow = invoke("help", "workflow").stdout
    assert "suibili://guide/layout" in workflow
    assert 'bili_help(topic="layout")' in workflow
    assert "## layout · " not in workflow
    dest = tmp_path / "精排 指南.md"
    assert invoke("help", "layout", "--export", str(dest)).returncode == 0
    assert dest.read_bytes() == layout.stdout.encode("utf-8")
    assert invoke("help", "layout", "--export", str(dest)).returncode != 0


def test_export_is_complete_and_does_not_overwrite(invoke, tmp_path):
    target = tmp_path / "我的 教程.md"
    result = invoke("help", "--export", str(target))
    assert result.returncode == 0, result.stderr
    from suibili.guide import read

    data = target.read_bytes()
    assert data == read("all").encode("utf-8")
    assert data.decode("utf-8") == invoke("help", "all").stdout
    target.write_text("手写说明", encoding="utf-8")
    again = invoke("help", "--export", str(target))
    assert again.returncode and "HELP_OUTPUT_EXISTS" in again.stderr
    assert target.read_text("utf-8") == "手写说明"
    assert invoke("help", "--export", str(tmp_path / "missing" / "note.md")).returncode != 0


def test_guide_covers_real_commands_and_sections():
    from suibili.guide import read, topics

    text = read("all")
    assert text.startswith("# SuiBili") and "\r" not in text
    for name in (
        "start",
        "workflow",
        "layout",
        "account",
        "reading",
        "media",
        "notes",
        "asr",
        "codex",
        "troubleshooting",
    ):
        assert name in topics() and read(name).startswith(f"## {name} ")
        assert read(name).strip() in text
    for token in (
        "--asr-fallback",
        "--account",
        "--library",
        "SUIBILI_MCP_ACCESS",
        "--point",
        "bili_note",
        "suibili reindex",
        "suibili logs",
        "suibili help --export",
    ):
        assert token in text
    assert "SESSDATA=" not in text
    for token in ("--provider", "[asr.providers.", "default = ", "{audio}"):
        assert token in read("asr")
