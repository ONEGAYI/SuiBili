"""Windows-only desktop launcher. Never import the GUI in the stdio host."""

import json
import os
import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path


def request_review(plan_id: str, home: Path) -> str:
    """Return the chosen surface or a controlled cause; never pass owner credentials."""
    from ..contracts import SuiError
    from ..preferences import owner_environment, review_config

    if not re.fullmatch(r"[0-9a-f]{32}", plan_id):
        return "unavailable"
    try:
        mode = review_config(home).mode
        native = probe() if mode == "desktop" or mode == "auto" and os.name == "nt" else None
        if not native or not (native["ready"] and native["interactive"]):
            if mode == "desktop":
                return "DESKTOP_UNAVAILABLE"
            from ..web.host import ensure_running

            web = ensure_running()
            return "web" if web.get("url") else web.get("error", "WEB_UNAVAILABLE")
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        subprocess.Popen(
            [str(pythonw), "-I", "-m", "suibili.desktop.approval", plan_id],
            cwd=pythonw.parent,
            env=owner_environment(home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except SuiError:
        return "REVIEW_CONFIG_ERROR"
    except (OSError, ValueError, ImportError):
        return "DESKTOP_UNAVAILABLE"
    return "requested"


def shortcut_specs(executable: Path):
    pythonw = executable.with_name("pythonw.exe")
    modes = {
        "01 体验收藏整理": "sample",
        "02 MCP 审批台": "inbox",
        "03 真实收藏（只读）": "preview",
        "04 真实提案核对（禁写）": "review",
    }
    return {name: (pythonw, ["-I", "-m", "suibili", "desk", mode]) for name, mode in modes.items()}


def _webview2():
    if os.name != "nt":
        return False
    import winreg

    # Check the evergreen runtime without loading WinForms or creating an HWND.
    client = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(root, client, 0, winreg.KEY_READ | view) as key:
                    if int(winreg.QueryValueEx(key, "pv")[0].split(".")[0]) >= 86:
                        return True
            except (OSError, ValueError, AttributeError):
                continue
    return False


def _interactive() -> bool:
    if os.name != "nt" or os.environ.get("SSH_CONNECTION"):
        return False
    try:
        import win32service as ws
    except ImportError:
        return False
    try:
        station = ws.GetProcessWindowStation()
        flags = ws.GetUserObjectInformation(station, ws.UOI_FLAGS)
        return bool(flags["Flags"] & ws.WSF_VISIBLE)
    except (OSError, ws.error):
        return False


def probe():
    page = Path(__file__).with_name("index.html")
    html = page.read_text("utf8") if page.is_file() else ""
    info = dict(
        supported=os.name == "nt",
        ui_bundled=all(tag in html for tag in ('id="root"', '<script type="module"', "<style"))
        and "/src/main.tsx" not in html,
        pythonw=Path(sys.executable).with_name("pythonw.exe").is_file(),
        pywebview=find_spec("webview") is not None and find_spec("clr") is not None,
        webview2=_webview2(),
    )
    return {
        **info,
        "ready": all(info.values()),
        "interactive": _interactive(),
        "writes_enabled": False,
    }


def _shortcuts():
    from win32com.client import Dispatch
    from win32com.shell import shell, shellcon

    root = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)) / "SuiBili"
    root.mkdir(exist_ok=True)
    ws = Dispatch("WScript.Shell")
    for name, (exe, args) in shortcut_specs(Path(sys.executable)).items():
        path = root / (name + ".lnk")
        link = ws.CreateShortcut(str(path))
        if path.exists() and link.Description != "SuiBili · " + name:
            raise FileExistsError(f"已有同名快捷方式：{name}")
        link.TargetPath = str(exe)
        link.Arguments = subprocess.list2cmdline(args)
        link.WorkingDirectory = str(exe.parent)
        link.Description = "SuiBili · " + name
        link.Save()
    return root


def launch(mode: str, *, enable_writes: bool = False) -> int:
    if enable_writes and mode != "review":
        return 2
    if mode == "demo-mcp":
        from .demo import start

        start(mode)
        return 0

    info = probe()
    if mode == "check":
        print(json.dumps(info))
        return 0 if info["ready"] else 1
    if not info["ready"]:
        print(
            "审批台需要 Windows、WebView2 和完整安装包。请运行 suibili desk check。",
            file=sys.stderr,
        )
        return 1
    if mode == "shortcuts":
        print(_shortcuts())
    elif mode == "review":
        from .approval import run

        run(enable_writes)
    elif mode == "preview":
        from .live import run

        run()
    elif mode in {"sample", "inbox"}:
        from .demo import start

        start(mode)
    else:
        return 2
    return 0
