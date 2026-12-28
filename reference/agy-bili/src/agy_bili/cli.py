"""Command-line interface for agy-bili."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

from agy_bili import __version__
from agy_bili.client import BiliClient
from agy_bili.mcp_server import run as run_mcp

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

app = typer.Typer(
    name="agy-bili",
    help="agy-bili: Transcript-first Bilibili reader CLI & Antigravity MCP plugin.",
    add_completion=False,
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"agy-bili v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True, help="Show version."),
    ] = None,
) -> None:
    """agy-bili CLI entrypoint."""


@app.command("login")
def login_cmd(
    open_image: Annotated[bool, typer.Option("--open/--no-open", help="Open the QR PNG automatically.")] = True,
    timeout_sec: Annotated[int, typer.Option("--timeout", help="Max seconds to wait for phone scan.")] = 180,
) -> None:
    """Sign in once via Bilibili mobile QR scan (saves persistent local session with auto-refresh)."""
    client = BiliClient()

    async def _flow() -> None:
        started = await client.auth.start_qr_login()
        typer.echo(started["qr_ascii"])
        qr_path = started["qr_image_path"]
        typer.secho(f"\nQR image saved to: {qr_path}", fg=typer.colors.CYAN)
        typer.echo("Scan with the Bilibili mobile app and tap Confirm...")

        if open_image and sys.platform == "win32":
            try:
                os.startfile(qr_path)  # type: ignore[attr-defined]
            except OSError:
                pass

        deadline = time.time() + timeout_sec
        last_status = ""
        while time.time() < deadline:
            res = await client.auth.poll_qr_login(qrcode_key=started["qrcode_key"])
            st = res.get("status", "")
            if st != last_status:
                typer.echo(f"  [{st}] {res.get('message', '')}")
                last_status = st
            if st == "logged_in":
                typer.secho(
                    f"Signed in as {res.get('uname') or res.get('mid')} "
                    f"(auto-refresh token: {res.get('has_refresh_token')}).",
                    fg=typer.colors.GREEN,
                )
                return
            if st in ("expired", "error"):
                raise typer.Exit(code=1)
            await asyncio.sleep(2.0)

        typer.secho("Login timed out before confirmation.", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    asyncio.run(_flow())


@app.command("status")
def status_cmd() -> None:
    """Show local login status and verify remote session validity."""
    client = BiliClient()
    res = asyncio.run(client.auth.get_status(verify_remote=True))
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("logout")
def logout_cmd() -> None:
    """Remove local Bilibili session credentials."""
    client = BiliClient()
    res = client.auth.logout()
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("extract")
def extract_cmd(
    url: Annotated[str, typer.Argument(help="Bilibili video URL, b23.tv link, or BV ID.")],
    page: Annotated[int | None, typer.Option("--page", "-p", help="Part number (1-based).")] = None,
    lang: Annotated[str | None, typer.Option("--lang", "-l", help="Preferred subtitle language (e.g. zh, en, ja).")] = None,
    overview: Annotated[bool, typer.Option("--overview", help="Sample an overview of long subtitles.")] = False,
    cursor: Annotated[int, typer.Option("--cursor", help="Starting cue cursor for paging.")] = 0,
    at_time: Annotated[str | None, typer.Option("--at", help="Center timestamp (seconds or MM:SS).")] = None,
    query: Annotated[str | None, typer.Option("--query", "-q", help="Search keyword in transcript.")] = None,
    refresh: Annotated[bool, typer.Option("--refresh", help="Bypass local video cache.")] = False,
) -> None:
    """Extract metadata, chapters, and bounded subtitle transcript."""
    client = BiliClient()
    res = asyncio.run(
        client.extract_video(
            url,
            page=page,
            lang=lang,
            overview=overview,
            cursor=cursor,
            at_time=at_time,
            query=query,
            refresh_cache=refresh,
        )
    )
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("comments")
def comments_cmd(
    url: Annotated[str, typer.Argument(help="Bilibili video URL, b23.tv link, or BV ID.")],
    sort: Annotated[str, typer.Option("--sort", "-s", help="hot or latest.")] = "hot",
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max comments (1-50).")] = 20,
) -> None:
    """Fetch pinned, hot, or latest comments and nested replies."""
    client = BiliClient()
    res = asyncio.run(client.fetch_comments(url, sort=sort, limit=limit))
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("media")
def media_cmd(
    url: Annotated[str, typer.Argument(help="Bilibili video URL, b23.tv link, or BV ID.")],
    mode: Annotated[str, typer.Option("--mode", "-m", help="frames, storyboard, peaks, audio, or clip.")] = "frames",
    at: Annotated[list[str] | None, typer.Option("--at", help="Timestamp(s) for frames or start time.")] = None,
    duration: Annotated[float, typer.Option("--duration", "-d", help="Segment length in seconds.")] = 30.0,
    count: Annotated[int, typer.Option("--count", "-c", help="Frame count for storyboard grid (2-9).")] = 6,
    page: Annotated[int | None, typer.Option("--page", "-p", help="Part number (1-based).")] = None,
) -> None:
    """Extract keyframes, storyboard grids, lightweight audio (.m4a), or short clips (.mp4) via FFmpeg."""
    client = BiliClient()
    start_t = at[0] if at else None
    res = asyncio.run(
        client.extract_media(
            url,
            mode=mode,
            timestamps=at,
            start_time=start_t,
            duration_sec=duration,
            count=count,
            page=page,
        )
    )
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("search")
def search_cmd(
    keyword: Annotated[str, typer.Argument(help="Search keyword.")],
    sort: Annotated[str, typer.Option("--sort", "-s", help="relevance, latest, views, danmaku, or favorites.")] = "relevance",
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results (1-30).")] = 10,
    page: Annotated[int, typer.Option("--page", "-p", help="Page number (1-based).")] = 1,
) -> None:
    """Search Bilibili videos by keyword."""
    client = BiliClient()
    res = asyncio.run(client.search_videos(keyword, sort=sort, limit=limit, page=page))
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("list")
def list_cmd(
    source: Annotated[str, typer.Argument(help="history (Watch History), toview (Watch Later), fav (Favorites), or user (UP uploads).")] = "toview",
    target: Annotated[str | None, typer.Option("--target", "-t", help="UP UID / space URL (for user) or folder media_id (for fav).")] = None,
    sort: Annotated[str, typer.Option("--sort", "-s", help="latest, views, or favorites (for user).")] = "latest",
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max videos (1-30).")] = 15,
    page: Annotated[int, typer.Option("--page", "-p", help="Page number (1-based).")] = 1,
) -> None:
    """List videos from Watch Later, Favorites folders, or a specific UP uploader."""
    client = BiliClient()
    res = asyncio.run(
        client.list_videos(source=source, target=target, sort=sort, limit=limit, page=page)
    )
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("note")
def note_cmd(
    url: Annotated[str, typer.Argument(help="Bilibili video URL, b23.tv link, or BV ID.")],
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Write Markdown note to this file path.")] = None,
    page: Annotated[int | None, typer.Option("--page", "-p", help="Part number (1-based).")] = None,
    comments: Annotated[bool, typer.Option("--comments/--no-comments", help="Include hot & latest comments.")] = True,
) -> None:
    """Export an Obsidian/Notion-ready Markdown note with metadata, chapters, transcript, and comments."""
    client = BiliClient()
    md = asyncio.run(client.export_markdown_note(url, page=page, include_comments=comments))
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(md, encoding="utf-8")
        typer.secho(f"Exported Markdown note -> {output}", fg=typer.colors.GREEN)
    else:
        typer.echo(md)


@app.command("doctor")
def doctor_cmd() -> None:
    """Run health checks on login state, WBI keys, FFmpeg, and cache."""
    client = BiliClient()
    res = asyncio.run(client.doctor())
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("clean")
def clean_cmd(
    all_files: Annotated[bool, typer.Option("--all", help="Delete all cached metadata and extracted media files (keeps login-state.json).")] = False,
) -> None:
    """Clean expired (or all) local metadata cache and extracted FFmpeg media files."""
    client = BiliClient()
    res = client.cleanup_storage(force_all=all_files)
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("mcp")
def mcp_cmd() -> None:
    """Start the FastMCP stdio server."""
    run_mcp()


@app.command("ui")
def ui_cmd(
    port: Annotated[int, typer.Option("--port", "-p", help="Localhost port to bind (default 8765).")] = 8765,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open the local UI in your default browser.")] = True,
) -> None:
    """Launch the local read-only AGY Bili visual workbench on 127.0.0.1."""
    import webbrowser

    from agy_bili.sidecar_server import SidecarApp

    srv = SidecarApp(port=port)
    url = f"{srv.origin}/?token={srv.generated_token}"
    typer.echo(f"AGY Bili Workbench listening at {url}")
    if open_browser:
        webbrowser.open(url)
    srv.serve_forever()
