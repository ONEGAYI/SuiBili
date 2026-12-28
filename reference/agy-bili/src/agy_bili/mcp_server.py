"""FastMCP Stdio server for agy-bili (Antigravity, Claude Code, Codex, Cursor)."""

from __future__ import annotations

import json
import logging
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
except ModuleNotFoundError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from agy_bili.client import BiliClient

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

mcp = MCPServer("agy-bili")
_client = BiliClient()


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
async def bili_login(
    action: str = "status",
    qrcode_key: str | None = None,
) -> str:
    """Manage local Bilibili QR login with automatic cookie refresh.

    Args:
        action: One of "start" (generate local QR PNG + ASCII), "poll" (complete login after scanning),
            "status" (inspect local/remote session), "refresh" (force check/rotate cookie), or "logout".
        qrcode_key: Optional QR key returned by action="start" (auto-loaded from pending state if omitted).
    """
    try:
        act = action.strip().lower()
        if act == "start":
            return _to_json(await _client.auth.start_qr_login())
        if act == "poll":
            return _to_json(await _client.auth.poll_qr_login(qrcode_key=qrcode_key))
        if act == "status":
            return _to_json(await _client.auth.get_status(verify_remote=True))
        if act == "refresh":
            _, info = await _client.auth.ensure_fresh_session(force=True)
            return _to_json(info)
        if act == "logout":
            return _to_json(_client.auth.logout())
        return _to_json(
            {"error": f"Unknown action: {action!r}. Use start, poll, status, refresh, or logout."}
        )
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_extract(
    url: str,
    page: int | None = None,
    lang: str | None = None,
    overview: bool = False,
    cursor: int = 0,
    max_chars: int = 4500,
    at_time: str | int | float | None = None,
    window_sec: float = 30.0,
    query: str | None = None,
    refresh_cache: bool = False,
) -> str:
    """Read Bilibili video metadata, chapters, and bounded subtitle transcript (transcript-first).

    Supports full URLs, b23.tv short links, mobile share text, BV/av IDs, and multi-part `?p=N`.
    Use `overview=True` for a quick skeleton of long videos, `cursor` to page through full transcripts,
    `at_time` (e.g. "03:25" or 205) for a local time window, `lang` (e.g. "en" or "ja") for a specific
    subtitle track, or `query` to search keywords.
    """
    try:
        res = await _client.extract_video(
            url,
            page=page,
            lang=lang,
            overview=overview,
            cursor=cursor,
            max_chars=max_chars,
            at_time=at_time,
            window_sec=window_sec,
            query=query,
            refresh_cache=refresh_cache,
        )
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_comments(
    url: str,
    sort: str = "hot",
    limit: int = 20,
    include_replies: bool = True,
    replies_per_comment: int = 3,
) -> str:
    """Fetch pinned, hot, or latest Bilibili comments and nested replies.

    Set `sort="latest"` to check recent user feedback (e.g. whether a tutorial or link still works).
    """
    try:
        res = await _client.fetch_comments(
            url,
            sort=sort,
            limit=limit,
            include_replies=include_replies,
            replies_per_comment=replies_per_comment,
        )
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_danmaku(
    url: str,
    page: int | None = None,
    limit: int = 80,
) -> str:
    """Fetch an evenly sampled timeline of on-screen danmaku for a Bilibili video part."""
    try:
        res = await _client.fetch_danmaku(url, page=page, limit=limit)
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_media(
    url: str,
    mode: str = "frames",
    timestamps: list[str | int | float] | None = None,
    start_time: str | int | float | None = None,
    duration_sec: float = 30.0,
    count: int = 6,
    page: int | None = None,
) -> str:
    """Extract on-demand keyframes, storyboard contact sheets, lightweight audio (.m4a), or short clips (.mp4).

    Args:
        url: Bilibili video URL, b23.tv link, or BV ID.
        mode: "frames" (capture sharp JPGs at `timestamps`), "storyboard" (stitch `count` evenly-spaced
            timestamped frames into one low-token contact-sheet JPG), "peaks" (detect the `count` highest
            danmaku-density moments and stitch them into one highlight contact sheet), "audio" (lightweight
            .m4a for native listening when a video lacks subtitles), or "clip" (short <=120s .mp4 segment).
        timestamps: List of timestamps (seconds or "MM:SS") when mode="frames" (max 8).
        start_time: Optional start timestamp for mode="clip", "storyboard", or segment audio.
        duration_sec: Clip, storyboard window, or audio segment length in seconds.
        count: Number of frames in storyboard / peaks contact sheet (2-9, default 6).
        page: Optional multi-part index (1-based).
    """
    try:
        res = await _client.extract_media(
            url,
            mode=mode,
            timestamps=timestamps,
            start_time=start_time,
            duration_sec=duration_sec,
            count=count,
            page=page,
        )
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_search(
    keyword: str,
    sort: str = "relevance",
    limit: int = 10,
    page: int = 1,
) -> str:
    """Search Bilibili videos by keyword (read-only, WBI-signed).

    Args:
        keyword: Search query string.
        sort: One of "relevance" (default), "latest" (pubdate), "views" (click), "danmaku", or "favorites".
        limit: Number of results to return (1-30).
        page: Result page number (1-based).
    """
    try:
        res = await _client.search_videos(keyword, sort=sort, limit=limit, page=page)
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_list(
    source: str = "toview",
    target: str | int | None = None,
    sort: str = "latest",
    limit: int = 15,
    page: int = 1,
) -> str:
    """Read-only feed reader for Watch History ("history"), Watch Later ("toview"), Favorites ("fav"), or UP uploads ("user").

    Args:
        source: "history" (recently watched videos), "toview" (Watch Later backlog), "fav" (omit `target` to list
            your favorite folders, or pass a folder `media_id` / favlist URL), or "user" (pass UP UID or space URL).
        target: Required for source="user" (UID or space URL); optional media_id for source="fav".
        sort: For source="user", one of "latest" (pubdate), "views" (click), or "favorites" (stow).
        limit: Max videos to return (1-30).
        page: Page number (1-based).
    """
    try:
        res = await _client.list_videos(
            source=source, target=target, sort=sort, limit=limit, page=page
        )
        return _to_json(res)
    except Exception as exc:
        return _to_json({"error": str(exc)})


@mcp.tool()
async def bili_doctor() -> str:
    """Check local login validity, WBI signing reachability, FFmpeg availability, and cache stats."""
    try:
        return _to_json(await _client.doctor())
    except Exception as exc:
        return _to_json({"error": str(exc)})


def run() -> None:
    """Start the FastMCP stdio server."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run()
