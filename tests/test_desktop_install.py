"""The wheel owns every runtime file. Never open a window or use a real account here."""

import json
import os
import subprocess
import sys

import pytest


def cli(cwd, *args):
    return subprocess.run(
        [sys.executable, "-I", "-m", "suibili", "desk", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        env={**os.environ, "PYTHONUTF8": "1", "SUIBILI_HOME": str(cwd / "unused")},
    )


def test_installed_probe_is_headless_and_works_from_unrelated_cwd(tmp_path):
    result = cli(tmp_path, "check")
    data = json.loads(result.stdout)
    assert data["ui_bundled"] and data["writes_enabled"] is False
    assert data["supported"] == (os.name == "nt")
    assert not (tmp_path / "unused").exists()
    if os.name == "nt":
        assert data["pywebview"] and data["pythonw"]
        assert (result.returncode == 0) == data["ready"]


@pytest.mark.parametrize("mode", ["preview", "inbox", "demo-mcp", "sample", "shortcuts", "check"])
def test_no_other_mode_accepts_write_switch(tmp_path, mode):
    result = cli(tmp_path, mode, "--enable-writes")
    assert result.returncode == 2 and "review" in result.stderr
    assert not (tmp_path / "unused").exists()


def test_shortcuts_are_install_relative_and_cannot_enable_writes(tmp_path):
    from suibili.desktop import shortcut_specs

    specs = shortcut_specs(tmp_path / "Scripts" / "python.exe")
    assert {args[-1] for exe, args in specs.values()} == {"sample", "inbox", "preview", "review"}
    for exe, args in specs.values():
        assert exe == tmp_path / "Scripts" / "pythonw.exe"
        assert args[:-1] == ["-I", "-m", "suibili", "desk"]


def test_no_worktree_storage_for_demo(tmp_path, monkeypatch):
    from suibili.desktop.demo import desk

    monkeypatch.delenv("SUIBILI_DEMO_HOME", raising=False)
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    assert desk().path == tmp_path / "demo" / "simulation.sqlite3"
