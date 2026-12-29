"""The fork must expose only SuiBili's opt-in, local interfaces."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_package_entrypoints_and_scope():
    from suibili import __version__

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "suibili"
    assert data["project"]["version"] == __version__
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert [p["version"] for p in lock["package"] if p["name"] == "suibili"] == [__version__]
    assert "pillow>=10.1" in data["project"]["dependencies"]
    assert any(
        dep.startswith("pywebview") and "win32" in dep for dep in data["project"]["dependencies"]
    )
    assert set(data["tool"]["setuptools"]["package-data"]["suibili.desktop"]) == {
        "index.html",
        "THIRD_PARTY.md",
    }
    assert data["project"]["scripts"] == {
        "suibili": "suibili.cli:main",
        "suibili-mcp": "suibili.server:main",
    }
    assert data["tool"]["setuptools"]["packages"]["find"]["include"] == ["suibili*"]


def test_quickstart_installs_this_release():
    from suibili import __version__

    wheel = f"suibili-{__version__}-py3-none-any.whl"
    url = f"https://github.com/ONEGAYI/SuiBili/releases/download/v{__version__}/{wheel}"
    assert f"uv tool install {url}" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_agent_install_path_covers_the_entire_desktop_flow():
    for name in ("README.md", "AGENTS.md"):
        assert "INSTALL.md" in (ROOT / name).read_text("utf-8")
    how = (ROOT / "INSTALL.md").read_text("utf-8")
    for token in (
        "git+https://github.com/ONEGAYI/SuiBili.git@main",
        "desk check",
        "desk shortcuts",
        "bili_fav_propose",
        "favorite_proposals",
        "bili_doctor",
        "WebView2",
    ):
        assert token in how
