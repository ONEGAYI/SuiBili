"""Stable error codes, no leakage into personal data, no unintended refresh from MCP."""

import json
import sys
from unittest.mock import AsyncMock

import pytest

from suibili import app, cli, diagnostics
from suibili.contracts import SuiError


@pytest.mark.parametrize("code", ["INVALID_CURSOR", "ACCESS_DENIED", "SUBTITLE_UNAVAILABLE"])
def test_reading_error_vocabulary(code):
    assert SuiError(code).code == code


def test_scoped_diagnostics(tmp_path):
    for name in ("history", "extract", "summary", "comments", "subtitle", "wbi"):
        with diagnostics.operation(tmp_path, "extract"):
            diagnostics.stage(name)
        assert diagnostics.recent(tmp_path, limit=1)[0]["stage"] == name


def test_private_cursor_is_opaque_and_bound_to_source_and_session():
    from suibili.cursors import PrivateCursors

    history = PrivateCursors("mock-ticket-a", "history")
    token = history.seal("test-only-inner-marker")
    assert "test-only" not in token and "mock-ticket" not in token
    assert history.open(token) == "test-only-inner-marker"
    for other in (
        PrivateCursors("mock-ticket-b", "history"),
        PrivateCursors("mock-ticket-a", "toview"),
    ):
        with pytest.raises(SuiError, match="INVALID_CURSOR"):
            other.open(token)
    with pytest.raises(SuiError, match="INVALID_CURSOR"):
        history.open("invalid")


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.delenv("SUIBILI_MCP_ACCESS", raising=False)
    return tmp_path


def test_anonymous_library_is_not_an_empty_list(isolated, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["suibili", "list", "history", "--limit", "3"])
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().err) == {"error": "LOGIN_REQUIRED"}


def test_cli_passes_read_filters_and_preserves_milliseconds(isolated, monkeypatch, capsys):
    read = AsyncMock(return_value={"items": [{"start_ms": 1400, "text": "示例"}]})
    monkeypatch.setattr(app, "extract", read)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "suibili",
            "read",
            "av42?p=3",
            "--at-ms",
            "1650",
            "--window-ms",
            "500",
            "--query",
            "示例",
            "--limit",
            "2",
            "--lang",
            "zh-CN",
            "--cursor",
            "next",
            "--account",
            "--mode",
            "page",
        ],
    )
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["start_ms"] == 1400
    assert read.await_args.kwargs == dict(
        url="av42?p=3",
        at_ms=1650,
        window_ms=500,
        query="示例",
        limit=2,
        lang="zh-CN",
        cursor="next",
        account=True,
        mode="page",
    )


async def test_mcp_grants_are_independent_and_never_refresh_credentials(isolated, monkeypatch):
    monkeypatch.setenv("SUIBILI_MCP_ACCESS", "history")
    access = AsyncMock(return_value={"SESSDATA": "test-only"})
    monkeypatch.setattr(app.Session, "cookies", access)
    from suibili import library

    fake = AsyncMock(return_value={"items": [], "next_cursor": None})
    monkeypatch.setattr(library, "list_videos", fake)
    with diagnostics.mcp_call():
        assert await app.list_videos(source="history") == {"items": [], "next_cursor": None}
        for source in ("toview", "favorites", "other"):
            assert "error" in await app.list_videos(source=source)
        assert await app.extract("av42", account=True) == {"error": "ACCESS_DENIED"}
    access.assert_awaited_once_with(refresh=False)
    fake.assert_awaited_once()


@pytest.mark.parametrize("name", ["search", "uploads", "popular"])
def test_anonymous_discovery_never_advertises_unused_tickets(isolated, monkeypatch, capsys, name):
    monkeypatch.setattr(sys, "argv", ["suibili", name, "--help"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    assert "--account" not in capsys.readouterr().out


async def test_read_only_credentials_do_not_start_renewal(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock

    transport = Mock(request=AsyncMock())
    session = app.Session(tmp_path, transport)
    store = Mock()
    store.path.exists.return_value = True
    store.locked.return_value = nullcontext()
    store.load.return_value = Mock(
        expired=False, pending_confirmation="test", checked_at=0, ticket="test-only"
    )
    monkeypatch.setattr(session, "_store", store)
    assert await session.cookies(refresh=False) == {"SESSDATA": "test-only"}
    transport.request.assert_not_called()
    store.save.assert_not_called()


@pytest.mark.parametrize(
    "args,action,expected",
    [
        (["search", "教程"], "discover", {"source": "search", "query": "教程"}),
        (["uploads", "8721"], "discover", {"source": "uploads", "uid": 8721}),
        (["popular"], "discover", {"source": "popular"}),
        (["comments", "av42", "--sort", "latest"], "comments", {"url": "av42", "sort": "latest"}),
        (["danmaku", "av42", "--at-ms", "9000"], "danmaku", {"url": "av42", "at_ms": 9000}),
        (
            ["list", "favorites", "--target", "51"],
            "list_videos",
            {"source": "favorites", "target": 51},
        ),
    ],
)
def test_cli_commands(isolated, monkeypatch, capsys, args, action, expected):
    fake = AsyncMock(return_value={"items": []})
    monkeypatch.setattr(app, action, fake)
    monkeypatch.setattr(sys, "argv", ["suibili", *args, "--cursor", "next", "--limit", "5"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == {"items": []}
    assert {**expected, "cursor": "next", "limit": 5}.items() <= fake.await_args.kwargs.items()
