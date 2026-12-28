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
