"""CLI-only login ceremony: QR stays in a local, in-memory window."""

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from pathlib import Path

from . import __version__, app, diagnostics, guide, mcp_access
from .contracts import SuiError
from .qr_window import QrWindow


def _show_qr(url: str) -> QrWindow:
    window = QrWindow(url)
    print("扫码窗口已打开，请在手机上确认登录。关闭窗口或按 Esc 取消。", flush=True)
    return window


@app.public
async def logout() -> app.Result:
    app.session().logout()
    return {"logged_in": False, "scope": "local"}


@app.public
async def login() -> app.Result:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SuiError("INTERACTIVE_REQUIRED")
    window = None

    def show(url: str) -> None:
        nonlocal window
        window = _show_qr(url)

    def scanned() -> None:
        if window is not None:
            window.scanned()

    task = asyncio.create_task(app.session().login(show, on_scanned=scanned))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.04)
            if not task.done() and window is not None and not window.pump():
                raise SuiError("LOGIN_CANCELLED")
        await task
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if window is not None:
            window.close()
    return {"logged_in": True, "remote_valid": True}


def _reading_commands(actions) -> None:
    personal = actions.add_parser("list", help="查询本人的观看历史、稍后再看或收藏")
    personal.add_argument("source", choices=["history", "toview", "favorites"])
    personal.add_argument("--target", type=int, help="收藏夹 media_id；不填则列出收藏夹")
    read = actions.add_parser("read", help="读取分 P 的章节、平台摘要和带时间戳的字幕")
    read.add_argument("--mode", choices=["overview", "page"], default="overview")
    read.add_argument("--lang", help="字幕语言，例如 zh-CN 或 ai-zh")
    read.add_argument("--query", help="在字幕中检索关键词")
    search = actions.add_parser("search", help="站内搜索视频")
    search.add_argument("query")
    uploads = actions.add_parser("uploads", help="列出 UP 主投稿")
    uploads.add_argument("uid", type=int)
    popular = actions.add_parser("popular", help="浏览热门视频")
    comments = actions.add_parser("comments", help="读取热评或最新评论")
    comments.add_argument("--sort", choices=["hot", "latest"], default="hot")
    danmaku = actions.add_parser("danmaku", help="按分 P 时间轴查看弹幕")
    for command in (read, comments, danmaku):
        command.add_argument("url", help="BV/av 或视频链接；多分 P 请保留 ?p=")
    for command in (read, danmaku):
        command.add_argument("--at-ms", type=int, help="时间窗中心，单位毫秒")
        command.add_argument("--window-ms", type=int, default=30000, help="前后各取多少毫秒")
    for command in (read, comments):
        command.add_argument("--account", action="store_true", help="使用本地登录态")
    for command in (personal, read, search, uploads, popular, comments, danmaku):
        command.add_argument("--limit", type=int, default=30 if command in (read, danmaku) else 10)
        command.add_argument("--cursor", help="续读上一页返回的 next_cursor")


def _media_commands(actions) -> None:
    media = actions.add_parser("media", help="制作故事板、定点帧、音轨或短片")
    media.add_argument(
        "--mode", choices=["storyboard", "smart", "frames", "audio", "clip"], default="storyboard"
    )
    media.add_argument(
        "--at-ms", type=int, dest="timestamps_ms", action="append", help="指定绝对毫秒，可重复"
    )
    media.add_argument("--count", type=int, help="采样数（smart 为上限），1–12，默认 6 或智能选帧设置")
    media.add_argument("--query", help="smart：优先选择字幕含此关键词的场景")
    media.add_argument(
        "--term",
        dest="terms",
        action="append",
        help="smart：核对画面与字幕中的词，可重复；不影响选帧",
    )
    media.add_argument(
        "--asr-fallback", action="store_true", help="smart：确认无字幕时才允许已配置的语音识别"
    )
    speech = actions.add_parser("transcribe", help="按本机配置识别一段语音，默认 60 秒")
    speech.add_argument("--force", action="store_true", help="本次即使有字幕也转写，不改变后端权限")
    for command in (media, speech):
        command.add_argument(
            "--provider", metavar="NAME", help="本次转写使用的已注册名称；smart 仍需 --asr-fallback"
        )
        command.add_argument("url", help="BV/av 或视频链接，保留分 P")
        command.add_argument(
            "--account", action="store_true", help="显式使用当前登录态（仅原生解析）"
        )
        command.add_argument("--resolver", choices=["native", "yt-dlp"], default="native")
        command.add_argument("--start-ms", type=int, default=0, help="从原片的第几毫秒开始")
        command.add_argument(
            "--duration-ms",
            type=int,
            default=60000 if command is speech else None,
            help="片段时长，单位毫秒",
        )


def _note_commands(actions) -> None:
    note = actions.add_parser("note", help="导出带时间跳转的本地 Markdown 笔记")
    note.add_argument("url", help="BV/av 或视频链接，保留分 P")
    note.add_argument("--start-ms", type=int, default=0)
    note.add_argument(
        "--duration-ms", type=int, help="图文或 ASR 最多 600000 毫秒，纯文字默认至片尾"
    )
    visual = note.add_mutually_exclusive_group()
    visual.add_argument("--frames", action="store_true", help="智能选帧，默认仅导出文字")
    visual.add_argument(
        "--at-ms", type=int, dest="timestamps_ms", action="append", help="指定截图毫秒，可重复"
    )
    note.add_argument("--count", type=int, help="智能选帧上限 1–12，默认 6")
    note.add_argument("--lead", default="", help="写在笔记开头的摘要")
    note.add_argument(
        "--new-version", action="store_true", help="同一时间段另存一份，不覆盖已有笔记"
    )
    note.add_argument(
        "--point",
        dest="points",
        action="append",
        metavar="MS=批注",
        help="可重复，如 12000=标题｜正文",
    )
    note.add_argument("--asr-fallback", action="store_true", help="仅确认无字幕时使用语音识别")
    note.add_argument(
        "--provider", metavar="NAME", help="本次使用的已注册名称，须配合 --asr-fallback"
    )
    find = actions.add_parser("find", help="离线检索已导出的笔记、字幕和截图正文")
    find.add_argument("query", help="中文或其他字面短语")
    find.add_argument("--limit", type=int, default=10, help="本次要看的结果数，默认 10")
    find.add_argument("--cursor", help="续查上一页返回的 next_cursor")
    rebuild = actions.add_parser("reindex", help="从本地笔记及手改内容重建全文索引")
    for sub in (note, find, rebuild):
        sub.add_argument("--library", help="专用笔记目录的绝对路径，默认 SUIBILI_HOME/notes")
        sub.add_argument("--account", action="store_true", help="使用本人账号分区，默认公共分区")


async def _dispatch(action: str, **options) -> app.Result:
    if action in ("search", "uploads", "popular"):
        return await app.discover(source=action, **options)
    handler = {
        "login": login,
        "logout": logout,
        "status": app.status,
        "doctor": app.doctor,
        "video": app.video,
        "read": app.extract,
        "list": app.list_videos,
        "comments": app.comments,
        "danmaku": app.danmaku,
        "media": app.media,
        "note": app.note,
        "find": app.find,
        "reindex": app.reindex,
        "transcribe": app.transcribe,
    }[action]
    return await handler(**options)


def _help_command(topic: str | None, export: Path | None) -> int:
    if export is None:
        sys.stdout.write(guide.read(topic or "start"))
        return 0
    # Export only from the CLI. Never truncate an existing note or follow a final symlink.
    try:
        data = guide.read(topic or "all").encode("utf-8")
        with export.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        print("HELP_OUTPUT_EXISTS: 已有同名文件，请换一个文件名。", file=sys.stderr)
        return 1
    except (ValueError, OSError):
        print("HELP_EXPORT_FAILED: 请确认目录已存在且可写。", file=sys.stderr)
        return 1
    print(json.dumps({"path": str(export.absolute()), "topic": topic or "all"}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="suibili", description="SuiBili · 视频阅读与收藏整理")
    parser.add_argument("--version", action="version", version=__version__)
    actions = parser.add_subparsers(required=True, dest="action")
    tutorial = actions.add_parser("help", help="阅读内置教程，或导出完整 Markdown")
    tutorial.add_argument(
        "topic",
        nargs="?",
        choices=guide.topics(),
        help="workflow 看笔记流程，layout 看精排指南，all 看全文",
    )
    tutorial.add_argument(
        "--export",
        "--output",
        metavar="文件.md",
        type=Path,
        help="导出 UTF-8 Markdown；不指定章节则导出全文，不覆盖已有文件",
    )
    actions.add_parser("login", help="打开本机独立扫码窗口（Windows）")
    actions.add_parser("logout", help="删除本地登录态，不撤销远端会话")
    actions.add_parser("doctor", help="离线检查安装与 ASR 配置")
    desk = actions.add_parser("desk", help="本机收藏审批台（默认禁写）", allow_abbrev=False)
    desk.add_argument(
        "mode",
        nargs="?",
        default="review",
        choices=["review", "preview", "sample", "inbox", "demo-mcp", "check", "shortcuts", "web", "web-stop"],
    )
    desk.add_argument(
        "--enable-writes", action="store_true", help="仅 review：允许本次窗口在用户系统确认后写入"
    )
    mcp = actions.add_parser("mcp", help="启动只读 stdio MCP 服务", allow_abbrev=False)
    mcp_access.add_option(mcp)
    logs = actions.add_parser("logs", help="查看最近 7 天的本地诊断事件")
    logs.add_argument("--level", choices=["info", "error"], help="按级别过滤")
    logs.add_argument("--request-id", help="跟踪同一次调用")
    logs.add_argument("--plan", help="按审批台显示的 8 位提案编号筛选")
    logs.add_argument("--limit", type=int, default=30, help="最后几条记录（1–500）")
    status = actions.add_parser("status", help="读取登录状态")
    status.add_argument("--verify", action="store_true", help="向 B 站核验当前登录态")
    video = actions.add_parser("video", help="读取视频元数据（默认匿名）")
    video.add_argument("url", help="BV/av 或含分 P 的视频链接")
    video.add_argument("--account", action="store_true", help="使用本地登录态，必要时续期")
    _reading_commands(actions)
    _media_commands(actions)
    _note_commands(actions)
    args = parser.parse_args()
    if args.action == "desk":
        if args.enable_writes and args.mode != "review":
            desk.error("只有 review 可手动开启写入")
        if args.mode in ("web", "web-stop"):
            from .web.host import command

            return command(args.mode)
        from .desktop import launch

        return launch(args.mode, enable_writes=args.enable_writes)
    if args.action == "help":
        return _help_command(args.topic, args.export)
    if args.action == "logs":
        if not 1 <= args.limit <= 500:
            logs.error("--limit 必须为 1 到 500")
        try:
            rows = diagnostics.recent(
                app.home(),
                level=args.level,
                limit=args.limit,
                request_id=args.request_id,
                plan=args.plan,
            )
        except SuiError as exc:
            print(json.dumps({"error": exc.code}), file=sys.stderr)
            return 1
        print(json.dumps(rows, indent=2))
        return 0
    try:
        if args.action == "mcp":
            from .server import serve

            serve(args.access)
            return 0
        result = asyncio.run(_dispatch(**vars(args)))
    except KeyboardInterrupt:
        return 130
    failed = "error" in result
    stream = sys.stderr if failed else sys.stdout
    # Use ASCII escapes for legacy Windows pipes. JSON readers recover the full title.
    utf8 = (stream.encoding or "").lower() in {"utf-8", "utf8", "utf-8-sig"}
    print(json.dumps(result, ensure_ascii=not utf8), file=stream)
    if failed and stream.isatty():
        print("查看诊断：suibili logs --level error --limit 1", file=stream)
    return 1 if failed else 0
