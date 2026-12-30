"""Offline end to end: MCP -> protected queue -> WebView2 -> HTTP mock -> MCP."""

import asyncio
import sys
import time
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from test_desktop import isolated
from test_window import Driver

pytestmark = pytest.mark.skipif(not isolated(), reason="private Win32 desktop required")


async def client(home, key=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "suibili", "mcp", "--access", "favorites,favorite_proposals"],
        env={"SUIBILI_HOME": str(home), "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as c:
        await c.initialize()
        names = {t.name for t in (await c.list_tools()).tools if t.name.startswith("bili_fav_")}
        assert names == {"bili_fav_status", "bili_fav_propose", "bili_fav_open"}
        if key:
            return (await c.call_tool("bili_fav_status", {"plan_id": key})).structuredContent
        items = [
            {
                "source": 11,
                "bvid": f"BV012345678{i}",
                "action": "cleanup",
                "reason": "平台标记为失效",
            }
            for i in range(3)
        ]
        reply = (
            await c.call_tool("bili_fav_propose", {"changes": items, "open_review": False})
        ).structuredContent
        assert reply["status"] == "pending"
        return reply["id"]


def test_local_only_approval(tmp_path, monkeypatch):
    import webview
    import win32con
    import win32gui

    from suibili import favorites
    from suibili.auth.storage import Credentials, Store
    from suibili.desktop import live
    from suibili.desktop.approval import approval_window
    from suibili.network import Network

    assert isolated()
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    store = Store(tmp_path)
    store.save(
        Credentials(
            ticket="unit-test",
            csrf="fake-csrf",
            refresh_token="test",
            checked_at=time.time(),
            note_space="account-" + "a" * 32,
        )
    )
    key = asyncio.run(client(tmp_path))
    calls = []
    images = []

    def picture(req):
        from io import BytesIO

        from PIL import Image

        assert req.url.host == "i1.hdslb.com" and "cookie" not in req.headers
        images.append(req.url.path)
        buffer = BytesIO()
        Image.new("RGB", (320, 180), "#88abca").save(buffer, format="JPEG")
        return httpx.Response(200, content=buffer.getvalue())

    monkeypatch.setattr(live, "Network", lambda: Network(transport=httpx.MockTransport(picture)))

    def respond(req):
        if req.method == "POST":
            assert req.url.path == "/x/v3/fav/resource/batch-del"
            data = parse_qs(req.content.decode())
            assert data == dict(
                resources=["100:2,102:2"],
                media_id=["11"],
                platform=["web"],
                csrf=["fake-csrf"],
            )
            calls.extend(["100", "102"])
            result = {}
        elif req.url.path.endswith("/nav"):
            result = {"mid": 20, "isLogin": True}
        elif req.url.path.endswith("/list-all"):
            result = {
                "list": [
                    dict(
                        id=11,
                        mid=20,
                        title="待核对的旧收藏",
                        attr=1,
                        fav_state=int(req.url.params.get("rid") not in calls),
                        media_count=3 - len(calls),
                    )
                ]
            }
        elif req.url.path.endswith("/ids"):
            result = [
                dict(id=100 + i, type=2, bvid=f"BV012345678{i}")
                for i in range(3)
                if str(100 + i) not in calls
            ]
        else:
            assert req.url.path == "/x/v3/fav/resource/list"
            result = {
                "medias": [
                    dict(
                        type=2,
                        id=100 + i,
                        bvid=f"BV012345678{i}",
                        attr=9,
                        title="已失效视频",
                        upper={"name": "样例作者"},
                        cover="https://i1.hdslb.com/bfs/archive/" + "a" * 32 + ".jpg"
                        if i != 1
                        else "",
                        duration=125,
                    )
                    for i in range(3)
                    if str(100 + i) not in calls
                ],
                "has_more": False,
            }
        return httpx.Response(200, json={"code": 0, "data": result})

    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(respond))
    )
    decisions = []

    def mock_prompt(hwnd, text, caption, flags):
        assert flags & win32con.MB_DEFBUTTON2 and hwnd
        assert "清理失效 2 条" in text and "待核对的旧收藏" in text
        assert "BV0123456780" in text and "BV0123456782" in text and "BV0123456781" not in text
        decisions.append(text)
        return win32con.IDNO if len(decisions) == 1 else win32con.IDYES

    monkeypatch.setattr(win32gui, "MessageBox", mock_prompt)
    w = approval_window(request_id=key)
    errors = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            d.wait("document.querySelectorAll('.intent').length===3")
            loaded = "document.querySelectorAll('.intent .cover img').length===2 && [...document.querySelectorAll('.intent .cover img')].every(i=>i.naturalWidth===320)"
            d.wait(loaded)
            assert len(images) == 1 and d.js(
                "document.querySelector('.cover span').textContent==='02:05'"
            )
            assert not calls
            assert d.js(
                "document.querySelector('#execute').disabled && !!document.querySelector('#all,#invert')"
            )
            d.key("a", ctrl=True)
            d.selected(3)
            d.click("#invert")
            d.selected(0)
            start = d.point("#accept-0")
            middle = d.point("#accept-1")
            stop = d.point("#accept-2")
            d.mouse("Pressed", start)
            d.mouse("Moved", middle)
            d.selected(2)
            d.mouse("Moved", stop)
            d.mouse("Released", stop)
            d.selected(3)
            d.click("#clear")
            d.click("#accept-0")
            d.click("#accept-2", 8)
            d.selected(3)
            d.click("#accept-1", 2)
            d.selected(2)
            d.click("#search")
            d.cdp("Input.insertText", text="BV0123456780")
            d.wait("document.querySelectorAll('.intent').length===1")
            assert d.js("document.querySelector('#execute').disabled")
            d.click("#clear-search")
            d.selected(2)
            d.shot("cleanup-mock")
            d.click("#execute")
            d.wait("document.querySelector('#execute')?.disabled===false")
            assert not calls and len(decisions) == 1
            d.click("#execute")
            d.wait("document.querySelector('#outcome')?.dataset.status==='applied'")
            assert len(decisions) == 2 and calls == ["100", "102"]
            assert d.js(loaded) and len(images) == 1
            assert not d.js("document.body.innerText.includes('写入已关闭')")
            d.shot("cleanup-receipt")
            receipt = asyncio.run(client(tmp_path, key))
            assert receipt["results"] == ["applied", "skipped", "applied"]
        except Exception as e:
            errors.append(e)
        finally:
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if errors:
        raise errors[0]


def test_mixed_drag_in_readonly():
    import webview

    from suibili.desktop.approval import approval_window

    class Mixed:
        enabled = False
        checked = (SimpleNamespace(cover_key=None, duration=125),) * 20

        def cancel(self):
            pass

        async def open(self):
            source = {"name": "技术", "id": "11", "visibility": "私密"}
            target = {"name": "实用技能", "id": "12", "visibility": "公开"}
            rows = [
                dict(
                    bvid=f"BV{i:010d}",
                    action=action,
                    source=source,
                    target=None if action == "remove" else target,
                    reason="可以按步骤练习的教程" if action != "remove" else "已有新版课程",
                    title=[
                        "用手机拍出层次感：从构图到用光",
                        "色彩课 · 旧版",
                        "如何在不同光照条件下拍摄金属、玻璃和水面？一次搞懂静物布光的五个关键步骤",
                    ][i % 3],
                    uploader="摄影教室",
                    invalid=None,
                )
                for i, action in enumerate(["copy", "remove"] + ["move"] * 18)
            ]
            return dict(status="pending", rows=rows, deadline=int(time.time() + 300), enabled=False)

    assert isolated()
    w = approval_window(Mixed())
    errors = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            d.wait("document.querySelectorAll('.intent').length===20")
            d.fits()
            assert not d.js("'execute' in window.pywebview.api")
            d.mouse("Pressed", d.point("#accept-0"))
            middle = d.point("#accept-1")
            d.mouse("Moved", middle)
            d.mouse("Released", middle)
            d.selected(2)
            assert d.js(
                "document.querySelector('#accept-2').getAttribute('aria-checked')==='false'"
            )
            assert d.js("document.querySelector('#execute').disabled")
            d.click("#clear")
            a = d.point(".intent .marquee-origin")
            b = d.point("#accept-2")
            d.mouse("Pressed", a)
            d.mouse("Moved", b)
            d.mouse("Released", b)
            d.selected(3)
            d.shot("mixed-review")
            w.resize(820, 550)
            d.wait("innerWidth<=830")
            d.fits()
            d.wait(
                "[...document.querySelectorAll('.intent')].every(el=>el.scrollWidth<=el.clientWidth+1)"
            )
            d.shot("mixed-narrow")
        except Exception as e:
            errors.append(e)
        finally:
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if errors:
        raise errors[0]
