"""Opt-in local approval desk. No command accepts a plan ID or approval on behalf of a user."""

import asyncio
from collections import Counter
from threading import Lock

from suibili.contracts import SuiError
from suibili.favorites import local_reviewer

from .window import shell


def native_confirmation(window, items):
    import win32con
    import win32gui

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
    for fid, n in by_source.items():
        folder = next(r.folders[fid][0] for r in items if r.change.source == fid)
        label = "".join(c for c in folder if c.isprintable())[:30]
        text += f"从「{label}」({fid}) 移出 {n} 条\n"
    if any(r.change.action in ("remove", "cleanup") for r in items):
        text += "移除后不保证可以恢复。\n"
    text += "\n" + "  ".join(r.change.bvid for r in items) + "\n\n确认执行已核对的这些变更？"
    result = win32gui.MessageBox(
        window.native.Handle.ToInt64(),
        text,
        "SuiBili · 修改真实收藏",
        win32con.MB_YESNO | win32con.MB_ICONWARNING | win32con.MB_DEFBUTTON2,
    )
    return result == win32con.IDYES


def approval_window(checker=None, *, enabled=False):
    title = "SuiBili  ·  真实提案核对 / " + ("允许写入" if enabled else "禁写")
    win = shell(title)
    guard = Lock()
    closed = False
    loaded = None

    def proposal():
        nonlocal checker, loaded
        with guard:
            if loaded:
                return loaded
            try:
                if checker is None:
                    checker = asyncio.run(
                        local_reviewer(enabled, lambda items: native_confirmation(win, items))
                    )
                if closed:
                    return {"status": "empty"}
                result = asyncio.run(checker.open())
                if result["status"] == "pending":
                    loaded = result
                return result
            except SuiError as exc:
                return {
                    "status": "blocked",
                    "code": exc.code,
                    "canReject": bool(checker and checker.plan),
                }
            except Exception:
                return {"status": "blocked", "code": "BAD_RESPONSE", "canReject": False}

    def decide(indices=None):
        nonlocal loaded
        with guard:
            if closed or checker is None:
                return {"status": "blocked", "code": "SESSION_BUSY"}
            try:
                if indices is None:
                    loaded = checker.reject()
                elif loaded and loaded["status"] == "pending":
                    loaded = asyncio.run(checker.execute(indices))
                else:
                    raise SuiError("ACCESS_DENIED")
            except Exception:
                loaded = {
                    "status": "blocked",
                    "code": "请重新打开核对台或回查提案状态，勿自动重试。",
                }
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
        if checker is not None:
            checker.cancel()
        if not guard.acquire(blocking=False):
            # Loading can end immediately. During a write wait for the journal
            # to settle; cancelling must not launch the next step.
            return not loaded
        guard.release()

    win.expose(proposal, decline)
    if enabled:
        win.expose(execute)
    win.events.closing += closing
    return win


def run(enabled=False):
    import webview

    approval_window(enabled=enabled)
    webview.start(gui="edgechromium")
