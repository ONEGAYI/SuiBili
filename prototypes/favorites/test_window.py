"""Test only our WebView2 instance, on a fresh non-input desktop. No system input."""

import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_desktop import isolated

from suibili.desktop.plans import SAMPLE, Store, seed

pytestmark = pytest.mark.skipif(not isolated(), reason="use test_desktop.py on Windows")


async def client_call(directory, key=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "suibili", "desk", "demo-mcp"],
        cwd=directory,
        env={"SUIBILI_DEMO_HOME": str(directory), "PYTHONUTF8": "1"},
    )
    async with asyncio.timeout(16):
        async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as c:
            await c.initialize()
            if key:
                return (await c.call_tool("bili_fav_status", {"plan_id": key})).structuredContent
            r = await c.call_tool("bili_fav_plan", {"changes": [p.model_dump() for p in SAMPLE]})
            result = await c.call_tool("bili_fav_submit", {"plan_id": r.structuredContent["id"]})
            assert result.structuredContent["delivery"] == "inbox"
            return result.structuredContent["id"]


class Driver:
    """WebView2 in-process protocol: no remote debugging server or desktop switching."""

    def __init__(self, window):
        self.window = window
        self.out = Path(os.environ["SUIBILI_QA_LOG"]).parent / "react"
        self.out.mkdir(exist_ok=True)

    def cdp(self, method, **params):
        from System import Action

        control = self.window.native.webview
        tasks = []

        def invoke():
            tasks.append(
                control.CoreWebView2.CallDevToolsProtocolMethodAsync(method, json.dumps(params))
            )

        control.Invoke(Action(invoke))
        assert tasks[0].Wait(4500), method
        return json.loads(str(tasks[0].Result))

    def js(self, expr):
        result = self.cdp("Runtime.evaluate", expression=expr, returnByValue=True)
        assert "exceptionDetails" not in result, (expr, result)
        return result["result"].get("value")

    def wait(self, expr):
        limit = time.monotonic() + 4
        while time.monotonic() < limit:
            if self.js(expr):
                return
            time.sleep(0.04)
        raise AssertionError("WebView condition timed out: " + expr)

    def point(self, sel):
        get = f"document.querySelector({json.dumps(sel)})"
        self.wait(f"!!{get} && !{get}.disabled")
        return self.js(f"""(() => {{
            const el={get}; el.scrollIntoView({{block:'nearest'}});
            const r=el.getBoundingClientRect(); return [r.x+r.width/2,r.y+r.height/2]
        }})()""")

    def mouse(self, kind, pt, modifiers=0):
        self.cdp(
            "Input.dispatchMouseEvent",
            type="mouse" + kind,
            x=pt[0],
            y=pt[1],
            button="left",
            buttons=0 if kind == "Released" else 1,
            modifiers=modifiers,
            clickCount=0 if kind == "Moved" else 1,
            pointerType="mouse",
        )

    def click(self, sel, modifiers=0):
        p = self.point(sel)
        self.mouse("Pressed", p, modifiers)
        self.mouse("Released", p, modifiers)
        time.sleep(0.08)

    def shot(self, name):
        time.sleep(0.22)
        clip = self.js("({x:0,y:0,width:innerWidth,height:innerHeight,scale:1/devicePixelRatio})")
        data = self.cdp("Page.captureScreenshot", format="jpeg", quality=88, clip=clip)
        (self.out / (name + ".jpg")).write_bytes(base64.b64decode(data["data"]))

    def selected(self, n):
        self.wait(
            f"""document.querySelectorAll('[data-video] [aria-checked="true"]').length==={n}"""
        )

    def key(self, key, ctrl=False):
        for kind in ("rawKeyDown", "keyUp"):
            self.cdp(
                "Input.dispatchKeyEvent",
                type=kind,
                key=key,
                code="Key" + key.upper() if len(key) == 1 else key,
                modifiers=2 if ctrl else 0,
            )

    def fits(self):
        self.wait("""[...document.querySelectorAll('main,.rail,.workspace,header,footer,.tools,.video')]
          .every(el=>el.scrollWidth<=el.clientWidth+1)""")


def exercise(d, db, key):
    d.wait("document.querySelectorAll('[data-video]').length===30")
    d.selected(0)
    d.shot("desk")
    d.fits()
    d.click("#tips")
    d.wait("document.querySelector('[role=menu]')?.innerText.includes('拖选')")
    d.key("Escape")
    d.wait("!document.querySelector('[role=menu]')")
    d.click("#folder-0")
    d.wait("document.querySelectorAll('[data-video]').length===10")
    a, b, c, e = [d.point(f"#pick-{v}") for v in ("V01", "V02", "V07", "V08")]
    d.mouse("Pressed", a)
    d.mouse("Moved", e)
    d.selected(4)
    d.mouse("Moved", c)
    d.mouse("Released", c)
    d.selected(3)
    d.shot("selected")
    d.click("#invert")
    d.selected(7)
    d.wait("document.querySelector('#all').getAttribute('aria-checked')==='mixed'")
    d.mouse("Pressed", e)
    d.mouse("Moved", b)
    d.mouse("Released", b)
    d.selected(6)
    d.click("#clear")
    d.click("#pick-V01")
    d.click("#pick-V07", 8)  # Shift
    d.selected(3)
    d.click("#pick-V02", 2)  # Ctrl
    d.selected(2)
    d.click("#search")
    d.cdp("Input.insertText", text="FIFO")
    d.wait("document.querySelectorAll('[data-video]').length===1")
    d.selected(1)
    d.click("#invert")
    d.selected(0)
    d.click("#clear-search")
    d.selected(1)
    d.click("#destination")
    d.click("#to-3")
    d.wait("document.querySelectorAll('[data-video]').length===9")
    d.click("#undo-edit")
    d.wait("document.querySelectorAll('[data-video]').length===10")
    d.selected(0)
    assert d.js("document.querySelector('#clear').disabled")
    start = d.point('[data-video="V01"] .marquee-origin')
    stop = d.point('[data-video="V07"] .title')
    d.mouse("Pressed", start)
    d.mouse("Moved", stop)
    d.selected(3)
    d.shot("marquee")
    d.mouse("Released", stop)
    d.click("#mode")
    d.click("#as-copy")
    d.selected(0)
    d.wait("document.querySelectorAll('[data-video] .action.copy').length===3")
    d.click("#all")
    d.selected(10)
    d.click("#skip")
    d.click("#skipped")
    d.wait("document.querySelectorAll('[data-video]').length===10")
    d.click("#all")
    d.click("#restore")
    d.click("#folder-0")
    d.selected(0)
    # Drag into the lower edge, hold without pointermove, and track newly visible rows.
    start = d.point("#pick-V01")
    edge = [start[0], d.js("document.querySelector('.rows').getBoundingClientRect().bottom-2")]
    d.mouse("Pressed", start)
    d.mouse("Moved", edge)
    d.selected(10)
    d.mouse("Released", edge)
    assert d.js("document.querySelector('.rows').scrollTop>0")
    d.key("Escape")
    d.selected(0)
    d.key("a", ctrl=True)
    d.selected(10)
    d.click("#clear")
    d.window.resize(820, 550)
    d.wait("innerWidth<=830")
    d.fits()
    # At the minimum size the plan count must not squeeze folder labels into two lines.
    assert d.js("""[...document.querySelectorAll('.balance>div:first-child,.offline')].every(el=>{
        const text = Array.from(el.childNodes).find(n=>n.nodeType===Node.TEXT_NODE && n.textContent.trim())
        const r = new Range(); r.selectNodeContents(text)
        return r.getBoundingClientRect().height < 24
    })""")
    assert d.js(
        "document.querySelector('nav').scrollHeight <= document.querySelector('nav').clientHeight"
    )
    d.shot("compact")
    d.window.resize(1110, 805)
    d.wait("innerWidth>1000")
    d.click("#all")
    d.click("#skip")
    assert db.status(key)["status"] == "pending"
    d.click("#risk")
    d.wait("document.querySelectorAll('[data-video]').length===2")
    d.click("#all")
    d.selected(2)
    d.click("#invert")
    d.selected(0)
    d.click("#pick-V06")
    d.click("#include-removal")
    d.click("#review")
    d.wait("!!document.querySelector('#ack')")
    d.shot("risk")
    assert d.js("document.querySelector('#approve').disabled")
    d.click("#back")
    d.click("#select-all")
    d.click("#keep")
    d.click("#review")
    d.wait("!!document.querySelector('#approve') && !document.querySelector('#approve').disabled")
    d.shot("confirm")
    d.click(".group-row summary")
    d.click(".group-row input")
    d.cdp("Input.insertText", text="V03")
    d.wait("document.querySelector('.group-row').querySelectorAll('.receipt-row').length===1")
    d.wait("document.querySelector('.receipt-row').innerText.includes('STM32')")
    d.click(".group-row summary")
    assert db.status(key)["status"] == "pending"
    d.click("#approve")
    d.wait("!!document.querySelector('#reverse')")
    d.shot("result")
    result = asyncio.run(client_call(db.path.parent, key))
    assert result["status"] == "applied" and len(result["applied"]) == 20
    assert len(result["library"]["默认收藏夹"]) == 18
    d.click("#reverse")
    d.wait("!!document.querySelector('#approve')")
    assert key[:8].upper() not in d.window.title
    assert db.status(key)["status"] == "applied"
    d.click("#approve")
    d.wait("!!document.querySelector('#done')")
    assert db.status(key)["status"] == "undone"
    assert db.status(key)["library"] == seed()


def test_real_reviewer_after_stdio_exit(tmp_path):
    import webview

    from suibili.desktop.window import Review, create_window

    assert isolated()
    key = asyncio.run(client_call(tmp_path))
    db = Store(tmp_path / "simulation.sqlite3")
    assert db.waiting() == key
    window = create_window(Review(db, None))
    errors = []

    def drive():
        try:
            if not window.events.loaded.wait(14):
                raise TimeoutError("No WebView2 load on the private desktop")
            driver = Driver(window)
            exercise(driver, db, key)
        except BaseException as exc:
            errors.append(exc)
            if window.events.loaded.is_set():
                try:
                    d = Driver(window)
                    print(
                        "Page:",
                        d.js(
                            "[location.href.slice(0,48),document.title,document.readyState, document.body.innerHTML.slice(0,160),typeof window.pywebview]"
                        ),
                    )
                    d.shot("failure")
                except Exception as capture:
                    print("Capture failed:", capture)
        finally:
            window.destroy()

    webview.start(drive, gui="edgechromium")
    if errors:
        raise errors[0]
    assert db.status(key)["status"] == "undone"


@pytest.mark.parametrize("mode", ["sample", "inbox", "preview", "review", "handoff"])
def test_shortcut_entry(mode, tmp_path, monkeypatch):
    """Run the actual pythonw command; only close a matching window on this private desktop."""
    import win32api
    import win32con
    import win32event
    import win32gui
    import win32process
    import win32service as ws

    assert isolated()
    desktop = os.environ["SUIBILI_QA_DESKTOP"]
    from suibili.desktop import request_review, shortcut_specs

    interpreter = Path(os.environ.get("SUIBILI_QA_PYTHON", sys.executable))
    if mode == "handoff":
        # Capture the production pythonw command and start it explicitly on the QA desktop.
        commands = []
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", lambda cmd, **kw: commands.append(cmd))
            assert request_review("abcd1234" * 4, tmp_path / "empty") == "requested"
        pythonw, *args = commands[0]
    else:
        pythonw, args = next(v for v in shortcut_specs(interpreter).values() if v[1][-1] == mode)
    command = subprocess.list2cmdline([str(pythonw), *args])
    prefix = {
        "preview": "SuiBili  ·  真实收藏 / 只读",
        "review": "SuiBili  ·  真实提案核对 / 禁写",
        "handoff": "SuiBili  ·  收藏审批台 / ABCD1234",
    }.get(mode, "SuiBili  ·  收藏整理")
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = desktop
    db = Store(tmp_path / "simulation.sqlite3")
    process, thread, _, _ = win32process.CreateProcess(
        str(pythonw),
        command,
        None,
        None,
        False,
        subprocess.CREATE_NO_WINDOW,
        dict(os.environ, SUIBILI_DEMO_HOME=str(tmp_path), SUIBILI_HOME=str(tmp_path / "empty")),
        str(tmp_path),
        startup,
    )
    thread.Close()
    try:
        found = {}

        def check(hwnd, unused):
            title = win32gui.GetWindowText(hwnd)
            if title.startswith(prefix) and win32gui.IsWindowVisible(hwnd):
                tid, _ = win32process.GetWindowThreadProcessId(hwnd)
                if ws.GetUserObjectInformation(ws.GetThreadDesktop(tid), ws.UOI_NAME) == desktop:
                    found[hwnd] = title

        key = None
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            assert win32event.WaitForSingleObject(process, 100) == win32event.WAIT_TIMEOUT, (
                mode,
                win32process.GetExitCodeProcess(process),
            )
            found.clear()
            win32gui.EnumWindows(check, None)
            if found and mode == "inbox" and not key:
                key = db.create(SAMPLE)["id"]
                db.submit(key)
            if any(" / " in name for name in found.values()):
                break
        assert len(found) == 1, found
        hwnd, title = next(iter(found.items()))
        assert " / " in title and (not key or key[:8].upper() in title), title
        if mode in {"preview", "review", "handoff"}:
            assert win32event.WaitForSingleObject(process, 1700) == win32event.WAIT_TIMEOUT
            assert not (tmp_path / "empty" / "session.dpapi").exists()
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        assert win32event.WaitForSingleObject(process, 6000) == win32event.WAIT_OBJECT_0
        assert win32process.GetExitCodeProcess(process) == 0
        if key:
            assert db.status(key)["status"] == "rejected"
            assert db.status(key)["library"] == seed()
    finally:
        if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
            win32api.TerminateProcess(process, 1)
        process.Close()
