"""Exercise the release gate offline, without building or installing during pytest."""

import subprocess
import sys
import sysconfig
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
INFO = f"suibili-{VERSION}.dist-info"
SCRIPT = ROOT / "scripts" / "check_wheel.py"


@pytest.fixture
def wheel(tmp_path):
    def make(change=None, content=None):
        files = {
            path.relative_to(SRC).as_posix(): path.read_bytes().replace(b"\r\n", b"\n")
            for path in (SRC / "suibili").rglob("*")
            if path.suffix in {".py", ".ps1", ".md", ".html"}
        }
        files.update(
            {
                f"{INFO}/licenses/LICENSE": (ROOT / "LICENSE").read_bytes(),
                f"{INFO}/METADATA": f"Name: suibili\nVersion: {VERSION}\nRequires-Python: >=3.11\n",
                f"{INFO}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                f"{INFO}/entry_points.txt": (
                    "[console_scripts]\nsuibili = suibili.cli:main\nsuibili-mcp = suibili.server:main\n"
                ),
                f"{INFO}/top_level.txt": "suibili\n",
            }
        )
        if change is not None:
            if content is None:
                del files[change]
            else:
                files[change] = content
        record = f"{INFO}/RECORD"
        files[record] = "".join(f"{name},,\n" for name in [*files, record])
        path = tmp_path / f"suibili-{VERSION}-py3-none-any.whl"
        with ZipFile(path, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return path

    return make


def check(path):
    # No site-packages, no editable checkout, and -O must not turn off release checks.
    return subprocess.run(
        [sys.executable, "-IBSO", SCRIPT, path],
        cwd=path.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )


def test_static_gate_needs_only_stdlib_and_handles_checkout_line_endings(wheel):
    result = check(wheel())
    assert result.returncode == 0, result.stderr
    assert VERSION in result.stdout


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("suibili/tutorial.md", None),
        ("suibili/media/ocr_win.ps1", None),
        ("suibili/desktop/index.html", None),
        ("suibili/desktop/index.html", "<html>old</html>"),
        ("suibili/desktop/THIRD_PARTY.md", None),
        ("suibili/server.py", "# stale"),
        (f"{INFO}/licenses/LICENSE", None),
        (f"{INFO}/METADATA", "Name: suibili\nVersion: 1.2.3.4\nRequires-Python: >=3.11\n"),
        (f"{INFO}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-win32\n"),
        (f"{INFO}/entry_points.txt", "[console_scripts]\nsuibili = suibili.cli:main\n"),
        ("suibili/session.dpapi", "unexpected"),
        ("reference/agy-bili/cli.py", "unexpected"),
        ("../config.toml", "unexpected"),
    ],
)
def test_static_gate_rejects_invalid_packages(wheel, name, data):
    result = check(wheel(name, data))
    assert result.returncode != 0
    assert name in result.stderr


@pytest.fixture
def checker(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import check_wheel

    return check_wheel


def test_smoke_rejects_source_only_or_stale_install(checker, monkeypatch, tmp_path, wheel):
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path))
    with pytest.raises(ValueError, match="install"):
        checker.check_archive(wheel(), installed=True)


@pytest.mark.parametrize("after_error", [False, True])
def test_real_offline_launchers_ignore_parent_configuration(
    checker, monkeypatch, tmp_path, after_error
):
    # Exercise the command probe with the dev venv, not the release install check.
    (tmp_path / "config.toml").write_text("invalid config", "utf-8")
    (tmp_path / "suibili.py").write_text("raise RuntimeError('wrong import')", "utf-8")
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setenv("SUIBILI_MCP_ACCESS", "asr,history")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    cwd = tmp_path / "isolated"
    cwd.mkdir()
    from suibili.web import host

    profile = cwd / "home"
    guide = (SRC / "suibili/tutorial.md").read_text("utf-8")
    original = checker.check_stdio

    async def fail_after_start(*args):
        await original(*args)
        assert host.running_url(profile)
        raise ValueError("probe interrupted")

    try:
        if after_error:
            monkeypatch.setattr(checker, "check_stdio", fail_after_start)
            with pytest.raises(ValueError, match="probe interrupted"):
                checker.run_commands(cwd, VERSION, guide)
        else:
            checker.run_commands(cwd, VERSION, guide)
        assert not (profile / "web" / "instance.json").exists()
        assert not host.running_url(profile)
    finally:
        if host.running_url(profile):
            monkeypatch.setenv("SUIBILI_HOME", str(profile))
            host.ensure_running(stop=True)
    assert not (tmp_path / "logs").exists()
