"""Independent local approval desk. A handoff identifies a plan, never a decision."""

import asyncio
import re
import sys
from collections import Counter
from threading import Event, Lock, Thread

from suibili.contracts import SuiError
from suibili.favorite_folders import CheckedFolder
from suibili.favorite_review import Review, blocked, display_receipt
from suibili.favorites import local_reviewer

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
    destinations = Counter(r.change.target for r in items if r.change.target is not None)
    for fid, n in list(destinations.items())[:5]:
        name, attr, _ = next(r.folders[fid] for r in items if r.change.target == fid)
        label = "".join(c for c in name if c.isprintable())[:30]
        visibility = "私密" if attr & 1 else "公开"
        text += f"加入「{label}」({fid}) · {visibility} · {n} 条\n"
    if len(destinations) > 5:
        text += f"另有 {len(destinations) - 5} 个目标夹，详见审批台。\n"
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

    def ask(text, caption):
        return (
            win32gui.MessageBox(
                window.native.Handle.ToInt64(),
                text,
                "SuiBili · " + caption,
                win32con.MB_YESNO | win32con.MB_ICONWARNING | win32con.MB_DEFBUTTON2,
            )
            == win32con.IDYES
        )

    if not ask(confirmation_text(items), "修改真实收藏"):
        return False
    outgoing = Counter(
        item.change.source for item in items if item.change.action in {"move", "remove", "cleanup"}
    )
    for item in items:
        if item.change.action != "delete_folder":
            continue
        f, fid = item.folder, item.change.source
        title = "".join(c for c in f.title if c.isprintable())
        visibility = "私密" if f.attr & 1 else "公开"
        text = (
            f"删除「{title}」？\n夹号 {fid} · {visibility}\n"
            f"目前 {f.count} 条，先移出 {outgoing[fid]} 条，预计剩余 {f.count - outgoing[fid]} 条。\n"
            "将删除整个收藏夹及所有剩余收藏关系，不删除视频作品。"
            "搜索和筛选不改变删除范围。\n选择“否”将取消本批全部写入。"
        )
        if not ask(text, "单独确认删除收藏夹"):
            return False
    return True


def approval_window(checker=None, *, enabled=False, request_id=None):
    title = "SuiBili  ·  真实提案核对 / " + ("允许写入" if enabled else "禁写")
    if request_id:
        title = "SuiBili  ·  收藏审批台 / " + request_id[:8].upper()
    win = shell(title)
    editable = enabled is True or bool(request_id)
    guard = Lock()
    decision = Lock()
    closed = Event()
    invalidated = Event()
    view = None

    def current():
        if closed.is_set() or invalidated.is_set():
            return False
        # The local reviewer binds this check to the login generation, not the
        # rotating Bilibili ticket. Never query the platform from the watcher.
        verify = getattr(checker, "guard", None)
        if verify:
            try:
                verify()
            except SuiError:
                invalidated.set()
                return False
        return True

    def watch_account():
        while not closed.wait(1):
            if not current() and not decision.locked() and not closed.is_set():
                win.destroy()
                return

    def failure(code):
        plan = checker.plan if checker and checker.plan else {}
        if view:
            view.state = None
        return blocked(code, plan.get("id"), can_reject=bool(plan))

    def proposal():
        nonlocal checker, view
        with guard:
            if not current():
                return {"status": "empty"}
            try:
                if checker is None:
                    checker = asyncio.run(
                        local_reviewer(
                            enabled,
                            lambda items: native_confirmation(win, items),
                            request_id=request_id,
                        )
                    )
                if view is None:
                    view = Review(checker, editable=editable)
                    if getattr(checker, "guard", None):
                        Thread(target=watch_account, daemon=True).start()
                if not current():
                    view.close()
                    return {"status": "empty"}
                result = asyncio.run(view.open())
                return result if current() else {"status": "empty"}
            except SuiError as exc:
                return failure(exc.code)
            except Exception:
                return blocked("BAD_RESPONSE")

    def covers(ids):
        if not view or not current():
            return {}
        images = view.images.covers(ids)
        return images if current() else {}

    def folder_contents(index, page, query):
        # Search the frozen local snapshot. Never accept IDs or URLs from the webview.
        with guard:
            if not view or not current():
                raise ValueError("INVALID_REQUEST")
            return view.folder_contents(index, page, query)

    def save_selection(indices, serial):
        """Local draft only. WebView callbacks can arrive out of order."""
        with guard:
            if not view or not current():
                return False
            try:
                return view.save_selection(indices, serial)
            except SuiError:
                return False

    def revise(indices, action, target):
        with guard:
            if not view or not current():
                return blocked("SESSION_BUSY")
            try:
                result = asyncio.run(view.revise(indices, action, target))
                return result if current() else {"status": "empty"}
            except SuiError as exc:
                return failure(exc.code)
            except Exception:
                return failure("BAD_RESPONSE")

    def decide(indices=None):
        with guard, decision:
            if not view or not current():
                return blocked("SESSION_BUSY")
            try:
                if indices is None:
                    view.state = display_receipt(checker.reject())
                else:
                    receipt = asyncio.run(checker.execute(view.selection(indices)))
                    if receipt["status"] == "pending":
                        if not checker.checked:
                            return failure(receipt["error"])
                    else:
                        view.state = display_receipt(receipt)
                return view.state if current() else {"status": "empty"}
            except SuiError as exc:
                return failure(exc.code)
            except Exception:
                view.state = {
                    "status": "blocked",
                    "code": "请重新打开核对台或回查提案状态，勿自动重试。",
                }
                return view.state

    def execute(indices):
        if not isinstance(indices, list):
            return {"status": "blocked", "code": "INVALID_REQUEST"}
        return decide(indices)

    def decline():
        return decide()

    def closing():
        if not decision.acquire(blocking=False):
            # Never wait on the native dialog thread or cancel an accepted batch.
            return False
        closed.set()
        decision.release()
        if view is not None:
            if view.state:
                # A local draft save in progress may complete before the window exits.
                with guard:
                    pass
            view.close()
        return True

    win.expose(proposal, decline, save_selection, covers, folder_contents)
    if editable:
        win.expose(execute, revise)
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
