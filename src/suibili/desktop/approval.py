"""Independent local approval desk. A handoff identifies a plan, never a decision."""

import asyncio
import re
import sys
from collections import Counter
from threading import Lock

from suibili.contracts import SuiError
from suibili.favorite_folders import CheckedFolder, Stale
from suibili.favorites import local_reviewer

from .live import Feed, duration
from .window import shell


def _video_confirmation(items):
    labels = {
        "cleanup": "清理失效",
        "remove": "移除",
        "move": "移动",
        "copy": "复制",
        "add": "加入",
    }
    counts = Counter(labels[r.change.action] for r in items)
    actions = "、".join(f"{k} {n} 条" for k, n in counts.items())
    text = f"将修改当前 B 站账号的真实收藏：\n{actions}。\n"
    by_source = Counter(
        r.change.source for r in items if r.change.action in {"remove", "cleanup", "move"}
    )
    for fid, n in list(by_source.items())[:5]:
        folder = next(r.folders[fid][0] for r in items if r.change.source == fid)
        label = "".join(c for c in folder if c.isprintable())[:30]
        text += f"从「{label}」({fid}) 移出 {n} 条\n"
    if len(by_source) > 5:
        text += f"另有 {len(by_source) - 5} 个来源夹，详见审批台。\n"
    if any(r.change.action in ("remove", "cleanup") for r in items):
        text += "移除后不保证可以恢复。\n"
    preview = "  ".join(r.change.bvid for r in items[:6])
    if len(items) > 6:
        preview += f" 等 {len(items)} 条（以审批台勾选清单为准）"
    text += "\n" + preview
    return text


def _folder_confirmation(items, videos):
    delete = items[0].change.action == "delete_folder"
    count = sum(x.folder.count for x in items)
    if delete:
        folders = {item.change.source for item in items}
        leaving = sum(
            r.change.action in {"move", "remove", "cleanup"} and r.change.source in folders
            for r in videos
        )
        text = (
            f"先处理选中的视频，再删除 {len(items)} 个收藏夹。夹内剩余 {count - leaving} 条收藏也会一并移除。\n"
            if leaving
            else f"将删除 {len(items)} 个收藏夹和其中的 {count} 条收藏关系。\n"
        )
        text += "不删除视频作品，也不移除其他夹中的收藏。此操作无法在审批台撤销。\n"
        unlisted = sum(m.unlisted for i in items for m in i.members)
        if unlisted:
            text += f"其中 {unlisted} 条仅能核实编号，平台未提供标题。\n"
    else:
        text = f"将重命名 {len(items)} 个收藏夹，保留原公开性和收藏内容。\n"
    for item in items[:8]:
        name = "".join(c for c in item.folder.title if c.isprintable())
        target = "" if delete else f" → 「{item.change.new_title}」"
        visibility = "私密" if item.folder.attr & 1 else "公开"
        text += (
            f"\n「{name}」{target} · {visibility} · {item.folder.count} 条 ({item.change.source})"
        )
    if len(items) > 8:
        text += f"\n另有 {len(items) - 8} 个收藏夹，以审批台勾选清单为准。"
    return text


def confirmation_text(items):
    videos = [r for r in items if not isinstance(r, CheckedFolder)]
    sections = [_video_confirmation(videos)] if videos else []
    for action in ("rename_folder", "delete_folder"):
        selected = [r for r in items if r.change.action == action]
        if selected:
            sections.append(_folder_confirmation(selected, videos))
    return "\n\n".join(sections) + f"\n\n允许本次写入并执行全部 {len(items)} 项所选变更？"


def native_confirmation(window, items):
    import win32con
    import win32gui

    result = win32gui.MessageBox(
        window.native.Handle.ToInt64(),
        confirmation_text(items),
        "SuiBili · 修改真实收藏",
        win32con.MB_YESNO | win32con.MB_ICONWARNING | win32con.MB_DEFBUTTON2,
    )
    return result == win32con.IDYES


def approval_window(checker=None, *, enabled=False, request_id=None):
    title = "SuiBili  ·  真实提案核对 / " + ("允许写入" if enabled else "禁写")
    if request_id:
        title = "SuiBili  ·  收藏审批台 / " + request_id[:8].upper()
    win = shell(title)
    images = Feed()
    guard = Lock()
    closed = False
    loaded = None
    edit = 0
    deciding = False

    def blocked(code):
        plan = checker.plan if checker and checker.plan else {}
        return {
            "status": "blocked",
            "code": code,
            "canReject": bool(plan),
            "canReload": code in {"RATE_LIMITED", "SESSION_BUSY"},
            "id": plan.get("id"),
        }

    def proposal():
        nonlocal checker, loaded
        with guard:
            if loaded:
                return loaded
            try:
                if checker is None:
                    checker = asyncio.run(
                        local_reviewer(
                            enabled,
                            lambda items: native_confirmation(win, items),
                            request_id=request_id,
                        )
                    )
                if closed:
                    return {"status": "empty"}
                result = asyncio.run(checker.open())
                if result["status"] == "pending":
                    images.keys.clear()
                    images.plan_id = result.get("id")
                    for row, item in zip(result["rows"], checker.checked, strict=True):
                        if isinstance(item, Stale):
                            item = item.original
                            if item is None:
                                continue
                        if isinstance(item, CheckedFolder):
                            for m in item.members:
                                images.keys[m.image_id] = m.cover_key
                        else:
                            images.keys[row["bvid"]] = item.cover_key
                            row["time"] = duration(item.duration)
                    result["edit"] = edit
                    loaded = result
                return result
            except SuiError as exc:
                return blocked(exc.code)
            except Exception:
                return {"status": "blocked", "code": "BAD_RESPONSE", "canReject": False}

    def folder_contents(index, page, query):
        # Search the frozen local snapshot. Never accept IDs or URLs from the webview.
        with guard:
            if (
                closed
                or checker is None
                or type(index) is not int
                or not 0 <= index < len(checker.checked)
                or type(page) is not int
                or page < 0
                or not isinstance(query, str)
            ):
                raise ValueError("INVALID_REQUEST")
            item = checker.checked[index]
            if isinstance(item, Stale):
                item = item.original
            if not isinstance(item, CheckedFolder) or item.change.action != "delete_folder":
                raise ValueError("INVALID_REQUEST")
            hits = item.members
            term = query.strip().casefold()
            if term:
                hits = [m for m in hits if term in f"{m.title} {m.uploader} {m.label}".casefold()]
            size = 12
            return dict(
                total=len(hits),
                pages=(len(hits) + size - 1) // size,
                items=[
                    dict(
                        id=m.image_id,
                        title=m.title,
                        uploader=m.uploader,
                        label=m.label,
                        invalid=m.invalid,
                        time=duration(m.duration),
                    )
                    for m in hits[page * size : (page + 1) * size]
                ],
            )

    def save_selection(indices, serial):
        """Local draft only. WebView callbacks can arrive out of order."""
        nonlocal edit
        with guard:
            if (
                closed
                or not loaded
                or loaded["status"] != "pending"
                or type(serial) is not int
                or serial <= edit
            ):
                return False
            edit = serial
            try:
                loaded["selected"] = checker.save_selection(indices)
                loaded["edit"] = serial
                return True
            except SuiError:
                return False

    def decide(indices=None):
        nonlocal loaded, deciding
        with guard:
            if closed or checker is None:
                return {"status": "blocked", "code": "SESSION_BUSY"}
            deciding = True
            try:
                if indices is None:
                    loaded = checker.reject()
                elif loaded and loaded["status"] == "pending":
                    receipt = asyncio.run(checker.execute(indices))
                    if receipt["status"] == "pending" and not checker.checked:
                        loaded = None
                        return blocked(receipt["error"])
                    if receipt["status"] != "pending":
                        loaded = receipt
                    else:
                        loaded["selected"] = sorted(indices)
                else:
                    raise SuiError("ACCESS_DENIED")
            except SuiError as exc:
                loaded = None
                return blocked(exc.code)
            except Exception:
                loaded = {
                    "status": "blocked",
                    "code": "请重新打开核对台或回查提案状态，勿自动重试。",
                }
            finally:
                deciding = False
            return loaded

    def execute(indices):
        if not isinstance(indices, list):
            return {"status": "blocked", "code": "INVALID_REQUEST"}
        return decide(indices)

    def decline():
        return decide()

    def closing():
        nonlocal closed
        closed = True
        images.stopped.set()
        if loaded and not deciding:
            # Let the current local save finish. Never await a native dialog.
            with guard:
                pass
        if checker is not None:
            checker.cancel()
        # During a write wait for the journal; cancellation stops the next group.
        return not deciding

    win.expose(proposal, decline, save_selection, images.covers, folder_contents)
    if enabled or request_id:
        win.expose(execute)
    win.events.closing += closing
    return win


def run(enabled=False, *, request_id=None):
    import webview

    approval_window(enabled=enabled, request_id=request_id)
    webview.start(gui="edgechromium")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9a-f]{32}", sys.argv[1]):
        raise SystemExit(2)
    run(request_id=sys.argv[1])
