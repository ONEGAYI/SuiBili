"""Integration boundaries: no real credentials, Bilibili calls or cloud services."""

import io
import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    return tmp_path


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "suibili", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def test_cli_offline_and_no_login_into_pipes(home):
    result = cli("status")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"logged_in": False, "remote_valid": None}
    result = cli("login")
    assert result.returncode != 0 and "INTERACTIVE_REQUIRED" in result.stderr
    assert not (home / "session.dpapi").exists()


def test_doctor_rejects_bad_config_without_echoing_it(home):
    (home / "config.toml").write_text("unknown = 'PRIVATE_MARKER'", encoding="utf-8")
    result = cli("doctor")
    assert result.returncode != 0
    assert "PRIVATE_MARKER" not in result.stderr + result.stdout


@pytest.fixture
def stripped_windows_env(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows profile lookup")
    for key in (
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "HOME",
        "APPDATA",
        "SUIBILI_HOME",
        "SUIBILI_MCP_ACCESS",
    ):
        monkeypatch.delenv(key, raising=False)


async def test_mcp_without_profile_env_reuses_existing_home(
    stripped_windows_env, tmp_path, monkeypatch
):
    from win32com.shell import shell

    from suibili import __version__, app, diagnostics

    profile = tmp_path / "用户名"
    data = profile / ".suibili"
    data.mkdir(parents=True)
    native = Mock(return_value=str(profile))
    monkeypatch.setattr(shell, "SHGetKnownFolderPath", native)
    video = AsyncMock(return_value={"title": "公开内容"})
    monkeypatch.setattr(app.Network, "video", video)
    with diagnostics.mcp_call():
        assert (await app.doctor()).get("version") == __version__
        assert await app.video("av42") == {"title": "公开内容"}
        assert await app.list_videos(source="history") == {"error": "ACCESS_DENIED"}
    native.assert_called_with(shell.FOLDERID_Profile)
    video.assert_awaited_once_with("av42")
    assert app.home() == data
    assert {r["operation"] for r in diagnostics.recent(data)} == {"doctor", "video", "list_videos"}


async def test_invalid_profile_fails_closed(stripped_windows_env, tmp_path, monkeypatch):
    from win32com.shell import shell

    from suibili import app

    monkeypatch.chdir(tmp_path)
    native = Mock(side_effect=OSError("PRIVATE_MARKER"))
    monkeypatch.setattr(shell, "SHGetKnownFolderPath", native)
    assert await app.doctor() == {"error": "INVALID_HOME"}
    native.side_effect = None
    native.return_value = "relative"
    assert await app.doctor() == {"error": "INVALID_HOME"}
    assert not list(tmp_path.iterdir())


def test_profile_precedence(stripped_windows_env, tmp_path, monkeypatch):
    from win32com.shell import shell

    from suibili import app
    from suibili.contracts import SuiError

    monkeypatch.setattr(shell, "SHGetKnownFolderPath", pytest.fail)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert app.home() == tmp_path / ".suibili"
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path / "custom"))
    assert app.home() == tmp_path / "custom"
    monkeypatch.setenv("SUIBILI_HOME", "relative")
    with pytest.raises(SuiError, match="INVALID_HOME"):
        app.home()


async def test_reading_is_anonymous_and_failures_are_sanitized(home, monkeypatch):
    from suibili import app
    from suibili.contracts import SuiError

    fake = Mock()
    fake.video = AsyncMock(return_value={"title": "教程", "page": 2})
    monkeypatch.setattr(app, "Network", lambda: fake)
    assert (await app.video("BV1234567890"))["page"] == 2
    fake.video.assert_awaited_once_with("BV1234567890")
    fake.video.side_effect = TimeoutError("PRIVATE_MARKER")
    assert await app.video("anything") == {"error": "INTERNAL_ERROR"}
    fake.video.side_effect = SuiError("INVALID_VIDEO")
    assert await app.video("anything") == {"error": "INVALID_VIDEO"}


def mcp_launcher():
    name = "suibili-mcp.exe" if os.name == "nt" else "suibili-mcp"
    return str(Path(sysconfig.get_path("scripts")) / name)


@pytest.fixture
def stdio_home(home, unused_tcp_port):
    from suibili.web import host

    (home / "config.toml").write_text(f"[review]\nport={unused_tcp_port}\n", "utf-8")
    try:
        yield home
    finally:
        host.ensure_running(stop=True)


@pytest.mark.parametrize(
    "direct,arguments,environment,expected",
    [
        (True, ["--access", "asr, favorites,asr"], None, ["favorites", "asr"]),
        (False, ["--access=asr,favorites"], "history,notes", ["favorites", "asr"]),
        (True, ["--access", "favorites"], "asr,history", ["favorites"]),
        (False, [], "asr, PRIVATE_MARKER, asr", ["asr"]),
    ],
)
async def test_mcp_access_is_effective_not_additive(
    stdio_home, direct, arguments, environment, expected
):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {"SUIBILI_HOME": str(stdio_home), "PYTHONUTF8": "1"}
    if environment is not None:
        env["SUIBILI_MCP_ACCESS"] = environment
    server = StdioServerParameters(
        command=mcp_launcher() if direct else sys.executable,
        args=arguments if direct else ["-m", "suibili", "mcp", *arguments],
        env=env,
        cwd=stdio_home,
    )
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        info = (await client.call_tool("bili_doctor", {})).structuredContent
        assert info["mcp_access"] == expected
        assert "PRIVATE_MARKER" not in str(info)
        assert ("providers" in info["asr"]) == ("asr" in expected)
        # Empty home: an authorized call reaches the local login check, never Bilibili.
        for source in ("history", "favorites"):
            reply = await client.call_tool("bili_list", {"source": source})
            code = "LOGIN_REQUIRED" if source in expected else "ACCESS_DENIED"
            assert reply.structuredContent == {"error": code}


@pytest.mark.parametrize(
    "args",
    [
        ["--access", ""],
        ["--access", "history,,notes"],
        ["--access", "asr,PRIVATE_MARKER"],
        ["--access", "asr", "--access", "history"],
        ["--acc", "history"],
    ],
)
def test_bad_mcp_access_never_starts_or_falls_back(home, args):
    result = subprocess.run(
        [mcp_launcher(), *args],
        env={**os.environ, "SUIBILI_MCP_ACCESS": "history"},
        input=b"",
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 2 and not result.stdout
    assert b"PRIVATE_MARKER" not in result.stderr


async def test_stdio_contract(stdio_home):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from suibili import __version__

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "suibili", "mcp"],
        env={"SUIBILI_HOME": str(stdio_home), "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        hello = await client.initialize()
        assert "layout" in hello.instructions
        tools = {t.name: t for t in (await client.list_tools()).tools}
        uri = "suibili://guide/tutorial"
        resources = {str(r.uri): r for r in (await client.list_resources()).resources}
        assert resources[uri].mimeType == "text/markdown"
        full = (await client.read_resource(resources[uri].uri)).contents[0].text
        assert full == cli("help", "all").stdout
        assert all(name in full for name in tools)
        assert not tools["bili_help"].annotations.openWorldHint
        assert set(tools["bili_help"].inputSchema["properties"]) == {"topic"}
        guide = (await client.call_tool("bili_help", {})).structuredContent
        assert guide["resource"] == uri and "workflow" in guide["topics"]
        chapter = (await client.call_tool("bili_help", {"topic": "workflow"})).structuredContent
        assert chapter["markdown"] == cli("help", "workflow").stdout
        layout_uri = "suibili://guide/layout"
        assert resources[layout_uri].mimeType == "text/markdown"
        layout = (await client.read_resource(resources[layout_uri].uri)).contents[0].text
        assert layout in full and layout == cli("help", "layout").stdout
        assert "layout" in guide["topics"] and layout_uri in chapter["markdown"]
        assert "layout" in tools["bili_help"].description
        by_topic = (await client.call_tool("bili_help", {"topic": "layout"})).structuredContent
        assert by_topic["resource"] == layout_uri and by_topic["markdown"] == layout
        assert chapter["resource"] == uri
        assert (await client.call_tool("bili_help", {"topic": "all"})).structuredContent[
            "markdown"
        ] == full
        bad_topic = (
            await client.call_tool("bili_help", {"topic": "../../private"})
        ).structuredContent
        assert bad_topic["error"] == "INVALID_REQUEST" and "private" not in str(bad_topic)
        assert set(tools) == {
            "bili_help",
            "bili_status",
            "bili_video",
            "bili_doctor",
            "bili_list",
            "bili_extract",
            "bili_search",
            "bili_search_uploaders",
            "bili_covers",
            "bili_comments",
            "bili_danmaku",
            "bili_media",
            "bili_transcribe",
            "bili_note",
            "bili_find",
        }
        writes = {"bili_media", "bili_note"}
        assert all(t.annotations.readOnlyHint for n, t in tools.items() if n not in writes)
        assert not tools["bili_note"].annotations.readOnlyHint
        assert set(tools["bili_covers"].inputSchema["properties"]) == {"bvids"}
        denied_covers = await client.call_tool("bili_covers", {"bvids": ["BV0123456789"]})
        assert denied_covers.structuredContent == {"error": "ACCESS_DENIED"}
        assert not tools["bili_note"].annotations.destructiveHint
        for n in ("bili_find", "bili_note"):
            assert not {"output", "library", "path"} & set(tools[n].inputSchema["properties"])
        denied = await client.call_tool("bili_find", {"query": "例子"})
        assert denied.structuredContent == {"error": "ACCESS_DENIED"}
        assert tools["bili_media"].annotations.destructiveHint is False
        options = tools["bili_media"].inputSchema["properties"]
        assert "smart" in options["mode"]["enum"]
        assert {"query", "terms", "asr_fallback"} <= set(options)
        for name in ("bili_media", "bili_transcribe", "bili_note"):
            assert "provider" in tools[name].inputSchema["properties"]
            assert not {
                "args",
                "endpoint",
                "path",
                "executable",
                "force",
                "output",
                "config",
                "resolver",
            } & set(tools[name].inputSchema["properties"])
            denied = await client.call_tool(name, {"url": "av42"})
            assert denied.structuredContent == {"error": "ACCESS_DENIED"}
        assert set(tools["bili_video"].inputSchema["properties"]) == {"url"}
        for tool in tools.values():
            assert not {"access", "mcp_access"} & set(tool.inputSchema["properties"])
        assert "account" not in tools["bili_search"].inputSchema["properties"]
        denied = await client.call_tool("bili_list", {"source": "history"})
        assert denied.structuredContent == {"error": "ACCESS_DENIED"}
        denied = await client.call_tool("bili_extract", {"url": "av42", "account": True})
        assert denied.structuredContent == {"error": "ACCESS_DENIED"}
        invalid = await client.call_tool("bili_extract", {"url": "not_a_video"})
        assert invalid.structuredContent == {"error": "INVALID_VIDEO"}
        info = await client.call_tool("bili_doctor", {})
        assert not info.isError and info.structuredContent["version"] == __version__
        assert info.structuredContent["mcp_access"] == []
        assert not info.structuredContent["asr"]["enabled"]
        assert "providers" not in info.structuredContent["asr"]
        assert str(stdio_home) not in str(info)
        status = await client.call_tool("bili_status", {})
        assert status.structuredContent == {"logged_in": False, "remote_valid": None}
        bad = await client.call_tool("bili_video", {"url": "not_a_video"})
        assert "error" in bad.structuredContent and "not_a_video" not in str(bad)
    text = "".join(f.read_text(encoding="utf-8") for f in (stdio_home / "logs").glob("*.jsonl"))
    assert "not_a_video" not in text
    assert {json.loads(line)["source"] for line in text.splitlines()} == {"mcp"}


def test_redirected_gbk_preserves_unicode_title(home, monkeypatch):
    from suibili import app, cli

    title = "教程 🍦"
    output = io.TextIOWrapper(io.BytesIO(), encoding="gbk")
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "argv", ["suibili", "video", "av42"])
    monkeypatch.setattr(app, "video", AsyncMock(return_value={"title": title}))
    assert cli.main() == 0
    output.flush()
    assert json.loads(output.buffer.getvalue())["title"] == title


def test_account_cli_reports_expiry(home, monkeypatch, capsys):
    import httpx

    from suibili import app, cli
    from suibili.network import Network

    def expired(request):
        assert request.headers.get("Cookie") == "SESSDATA=test-only"
        return httpx.Response(200, json={"code": -101})

    network = Network(transport=httpx.MockTransport(expired))
    monkeypatch.setattr(app, "Network", lambda: network)
    cookies = AsyncMock(return_value={"SESSDATA": "test-only"})
    monkeypatch.setattr(app.Session, "cookies", cookies)
    monkeypatch.setattr(sys, "argv", ["suibili", "video", "--account", "av42"])
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().err) == {"error": "SESSION_EXPIRED"}
