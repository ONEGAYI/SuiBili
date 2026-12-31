"""Offline end to end: MCP -> protected queue -> WebView2 -> HTTP mock -> MCP."""

import asyncio
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from anyio.from_thread import start_blocking_portal
from test_desktop import isolated
from test_window import Driver

pytestmark = pytest.mark.skipif(not isolated(), reason="private Win32 desktop required")


# The child process has no network access to Bilibili or need for a second UI.
# Fake only its transport and Web launch, leaving permission/ownership checks intact.
_STDIO = """
import httpx
from suibili import server
from suibili.web import host

async def offline(self, req):
    assert req.method == "GET"
    if req.url.path.endswith("/nav"):
        data = dict(mid=20, isLogin=True)
    else:
        assert req.url.path.endswith("/list-all")
        rows = [dict(id=fid, title=str(fid), mid=20, attr=3 if fid % 2 else 2, media_count=0)
                for fid in (11, 99, 100, 101, 102, 103)]
        data = dict(list=rows, count=len(rows))
    return httpx.Response(200, json=dict(code=0, data=data))

httpx.AsyncHTTPTransport.handle_async_request = offline
host.ensure_running = lambda: {"url": "http://127.0.0.1:18765"}
server.serve(frozenset({"favorites", "favorites_private", "favorite_proposals"}))
"""


@asynccontextmanager
async def connection(home):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-c", _STDIO],
        env={"SUIBILI_HOME": str(home), "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as c:
        await c.initialize()
        names = {t.name for t in (await c.list_tools()).tools if t.name.startswith("bili_fav_")}
        assert names == {"bili_fav_status", "bili_fav_propose", "bili_fav_open"}
        yield c


@pytest.fixture
def client(tmp_path, monkeypatch):
    """An unregistered MCP caller can only inspect receipts on the issuing connection."""
    from suibili.auth.storage import Credentials, Store

    assert isolated()
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    Store(tmp_path).save(
        Credentials(
            ticket="unit-test",
            csrf="fake-csrf",
            refresh_token="test",
            checked_at=time.time(),
            note_space="account-" + "a" * 32,
        )
    )

    def call(key=None, *, items=None):
        if key:
            return portal.call(c.call_tool, "bili_fav_status", {"plan_id": key}).structuredContent
        items = items or [
            {
                "source": 11,
                "bvid": f"BV012345678{i}",
                "action": "cleanup",
                "reason": "平台标记为失效",
            }
            for i in range(4)
        ]
        reply = portal.call(
            c.call_tool, "bili_fav_propose", {"changes": items, "open_review": False}
        ).structuredContent
        assert reply["status"] == "pending"
        assert "deadline" not in reply and "selected" not in reply
        return reply["id"]

    with (
        start_blocking_portal() as portal,
        portal.wrap_async_context_manager(connection(tmp_path)) as c,
    ):
        yield call


def test_local_only_approval(client, monkeypatch):
    import webview
    import win32con
    import win32gui

    from suibili import favorites
    from suibili.desktop import live
    from suibili.desktop.approval import approval_window
    from suibili.network import Network

    assert isolated()
    key = client()
    second = client()
    assert key != second and client(key)["status"] == "pending"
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
            result = 0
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
                        media_count=4 - len(calls),
                    )
                ]
            }
        elif req.url.path.endswith("/ids"):
            result = [
                dict(id=100 + i, type=2, bvid=f"BV012345678{i}")
                for i in range(4)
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
                        attr=9 if i != 3 else 0,
                        title="已失效视频" if i != 3 else "已恢复的教程",
                        upper={"name": "样例作者"},
                        cover="https://i1.hdslb.com/bfs/archive/" + "a" * 32 + ".jpg"
                        if i != 1
                        else "",
                        duration=125,
                    )
                    for i in range(4)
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

    async def reopen(*, seed=False):
        checker = await favorites.local_reviewer(False, None, request_id=key)
        state = await checker.open()
        if seed:
            assert state["selected"] == []
            checker.save_selection([1])
        else:
            assert state["selected"] == [0, 2]
        checker.cancel()

    asyncio.run(reopen(seed=True))
    w = approval_window(request_id=key)
    errors = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            d.wait("document.querySelectorAll('.intent').length===4")
            d.selected(1)
            assert d.js("document.querySelector('#accept-1').getAttribute('aria-checked')==='true'")
            assert d.js("document.querySelector('#accept-3').disabled")
            assert d.js("document.querySelector('.intent.stale').innerText.includes('失效标记')")
            assert not d.js("!!document.querySelector('.timer')")
            loaded = "document.querySelectorAll('.intent .cover img').length===2 && [...document.querySelectorAll('.intent .cover img')].every(i=>i.naturalWidth===320)"
            d.wait(loaded)
            assert len(images) == 1 and d.js(
                "document.querySelector('.cover span').textContent==='02:05'"
            )
            assert not calls
            d.click("#clear")
            d.selected(0)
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
            d.wait("document.querySelector('#draft')?.dataset.saved==='true'")
            # A separate local reader sees only the current matching saved choices.
            asyncio.run(reopen())
            assert not calls and not decisions
            d.click("#search")
            d.cdp("Input.insertText", text="BV0123456780")
            d.wait("document.querySelectorAll('.intent').length===1")
            assert d.js(
                "!document.querySelector('#execute').disabled && document.querySelector('#picked').dataset.count==='2'"
            )
            d.click(".review-link")
            d.wait("document.querySelector('#tab-selected').getAttribute('aria-selected')==='true'")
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
            receipt = client(key)
            assert receipt["results"] == ["applied", "skipped", "applied", "stale"]
            assert client(second)["status"] == "pending"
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
        checked = (SimpleNamespace(cover_key=None, duration=125),) * 242

        def cancel(self):
            pass

        def save_selection(self, indices):
            return sorted(indices)

        async def open(self):
            source = {"name": "技术", "id": "11", "visibility": "私密"}
            target = {"name": "实用技能", "id": "12", "visibility": "公开"}
            second = {"name": "知识与灵感", "id": "13", "visibility": "公开"}
            rows = [
                dict(
                    bvid=f"BV{i:010d}",
                    action=action,
                    source=source,
                    target=None if action == "remove" else (target if i < 162 else second),
                    reason="可以按步骤练习的教程" if action != "remove" else "已有新版课程",
                    title=[
                        "用手机拍出层次感：从构图到用光",
                        "色彩课 · 旧版",
                        "如何在不同光照条件下拍摄金属、玻璃和水面？一次搞懂静物布光的五个关键步骤",
                    ][i % 3],
                    uploader="摄影教室",
                    invalid=None,
                )
                for i, action in enumerate(["copy", "remove"] + ["move"] * 240)
            ]
            rows[3]["stale"] = "目标夹已有此视频"
            return dict(status="pending", rows=rows, enabled=False)

    assert isolated()
    w = approval_window(Mixed())
    errors = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            d.wait("document.querySelectorAll('.intent').length===242")
            d.fits()
            assert not d.js("'execute' in window.pywebview.api")
            assert d.js("document.querySelector('#accept-3').disabled")
            assert d.js(
                "document.querySelector('.intent.stale').innerText.includes('目标夹已有此视频')"
            )
            assert not d.js("!!document.querySelector('.timer')")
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
            d.selected(0)
            # An unavailable row is neither a selection nor a marquee origin.
            gap = d.point(".intent.stale")
            following = d.point("#accept-4")
            d.mouse("Pressed", gap)
            d.mouse("Moved", following)
            d.mouse("Released", following)
            d.selected(0)
            # Ending the drag inside the gap must not select the next valid row.
            d.mouse("Pressed", d.point("#accept-2"))
            d.mouse("Moved", gap)
            d.mouse("Released", gap)
            d.wait("document.querySelector('#accept-2').getAttribute('aria-checked')==='true'")
            assert d.js(
                "document.querySelector('#accept-4').getAttribute('aria-checked')==='false'"
            )
            d.selected(1)
            d.click("#clear")
            a = d.point(".intent .marquee-origin")
            b = d.point("#accept-2")
            d.mouse("Pressed", a)
            d.mouse("Moved", b)
            d.mouse("Released", b)
            d.selected(3)
            d.shot("mixed-review")
            d.click("#tab-move-12")
            d.wait("document.querySelectorAll('.intent').length===160")
            d.selected(1)
            d.click("#invert")
            d.selected(158)
            d.click("#clear")
            d.selected(0)
            assert d.js("document.querySelector('#picked').dataset.count==='2'")
            d.click("#tab-move-13")
            d.wait("document.querySelectorAll('.intent').length===80")
            d.selected(0)
            d.click("#accept-162")
            d.click("#tab-selected")
            d.selected(3)
            start, stop = d.point("#accept-0"), d.point("#accept-162")
            d.mouse("Pressed", start)
            d.mouse("Moved", stop)
            d.mouse("Released", stop)
            d.wait("document.querySelector('#picked').dataset.count==='0'")
            d.click("#tab-all")
            d.wait("document.querySelectorAll('.intent').length===242")
            d.key("a", ctrl=True)
            d.selected(241)
            assert d.js(
                "document.querySelector('#accept-3').getAttribute('aria-checked')==='false'"
            )
            w.resize(820, 550)
            d.wait("innerWidth<=830")
            d.fits()
            d.wait(
                "[...document.querySelectorAll('.intent')].every(el=>el.scrollWidth<=el.clientWidth+1)"
            )
            d.shot("mixed-narrow")
            assert d.js(
                "[...document.querySelectorAll('[role=tab] bdi')].every(el=>el.scrollWidth<=el.clientWidth+1)"
            )
        except Exception as e:
            errors.append(e)
        finally:
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if errors:
        raise errors[0]


@pytest.mark.parametrize("mode", ["delete", "rename", "tabs"])
def test_folder_actions(client, monkeypatch, mode):
    """Real stdio handoff and native desk, with a fake account and offline network only."""
    import webview
    import win32con
    import win32gui

    from suibili import favorites
    from suibili.desktop import live
    from suibili.desktop.approval import approval_window
    from suibili.network import Network

    assert isolated()
    tabs = mode == "tabs"
    delete = mode == "delete"
    rows = [
        ("旧版剪辑素材", "镜头与调色", 43, "片段已整理到短片库，归并旧收藏。"),
        ("旅行备忘", "城市漫游", 0, "不再使用的旧清单。"),
        ("设计参考", "构图与灵感", 3, "与新版学习资料合并。"),
        ("随手收藏", "周末片单", 12, "整理零散的收藏内容。"),
    ]
    by_id = {
        100 + i: dict(
            id=100 + i, mid=20, title=title, attr=(2 + i % 2), media_count=n, cover="", intro=""
        )
        for i, (title, _, n, _) in enumerate(rows)
    }
    by_id[99] = dict(id=99, mid=20, title="默认收藏夹", attr=0, media_count=1)
    proposals = [
        dict(
            source=100 + i,
            reason=why,
            action="delete_folder" if delete else "rename_folder",
            **({} if delete else {"new_title": new}),
        )
        for i, (_, new, _, why) in enumerate(rows)
    ]
    if tabs:
        proposals[2:] = [
            dict(source=102, reason="旧清单已备份。", action="delete_folder"),
            dict(source=103, reason="已转到新目录。", action="delete_folder"),
        ]
    key = client(items=proposals)
    posts = []
    decisions = []
    confirmations = []
    limited = {"list"} if delete else set()

    def transport(req):
        op = req.url.path.split("/")[-1]
        p = req.url.params
        if req.method == "POST":
            form = parse_qs(req.content.decode())
            posts.append(op)
            if tabs and op == "del":
                assert form["media_ids"] == ["102"]
                del by_id[102]
            elif delete:
                assert form["media_ids"] == ["100,102"]
                del by_id[100], by_id[102]
            else:
                by_id[int(form["media_id"][0])]["title"] = form["title"][0]
            data = 0
        elif op == "nav":
            data = dict(mid=20, isLogin=True)
        elif op == "list-all":
            data = dict(count=len(by_id), list=list(by_id.values()))
        else:
            if op in limited and p["media_id"] == "100":
                limited.remove(op)
                return httpx.Response(412)
            info = by_id[int(p["media_id"])]
            if op == "info":
                data = info
            else:
                videos = [
                    dict(
                        type=2,
                        id=i,
                        bvid=f"BV{i:010}",
                        title="已失效视频"
                        if i == 2
                        else f"镜头练习 {i:02} · "
                        + ["春日列车经过花田", "窗边人像的逆光布置", "街景与色彩的对比"][i % 3],
                        upper={"name": "摄影课堂"},
                        duration=100 + i,
                        attr=9 if i == 2 else 0,
                        cover="https://i1.hdslb.com/bfs/archive/" + f"{i % 3:032}.jpg"
                        if i != 2
                        else "",
                    )
                    for i in range(1, info["media_count"] + 1)
                ]
                if op == "ids":
                    data = [dict(id=v["id"], type=v["type"]) for v in videos]
                else:
                    assert op == "list"
                    start = (int(p["pn"]) - 1) * 20
                    data = dict(
                        medias=[m for m in videos[start : start + 20] if m["id"] != 6],
                        has_more=len(videos) > start + 20,
                    )
        return httpx.Response(200, json=dict(code=0, data=data))

    def picture(req):
        from io import BytesIO

        from PIL import Image

        im = Image.new(
            "RGB",
            (320, 180),
            ["#315055", "#8c825e", "#8ab1c9"][int(req.url.path.split("/")[-1].split(".")[0])],
        )
        buf = BytesIO()
        im.save(buf, "JPEG")
        return httpx.Response(200, content=buf.getvalue())

    monkeypatch.setattr(
        favorites, "Network", lambda: Network(transport=httpx.MockTransport(transport))
    )
    monkeypatch.setattr(live, "Network", lambda: Network(transport=httpx.MockTransport(picture)))

    def confirm(hwnd, text, caption, flags):
        assert hwnd and flags & win32con.MB_DEFBUTTON2
        if "单独确认删除收藏夹" in caption:
            expected = 102 if tabs or len(confirmations) % 2 else 100
            title, _, count, _ = rows[expected - 100]
            assert title in text and f"夹号 {expected}" in text and "公开" in text
            assert f"剩余 {count} 条" in text and "不删除视频作品" in text
            confirmations.append(expected)
            return win32con.IDYES
        assert "旧版剪辑素材" in text and "设计参考" in text and "旅行备忘" not in text
        if tabs:
            assert "删除" in text and "重命名" in text and "镜头与调色" in text
        elif delete:
            assert "删除" in text and "46" in text and "不删除" in text and "仅能核实编号" in text
        else:
            assert "镜头与调色" in text and "构图与灵感" in text
        decisions.append(text)
        return win32con.IDNO if len(decisions) == 1 else win32con.IDYES

    monkeypatch.setattr(win32gui, "MessageBox", confirm)
    w = approval_window(request_id=key)
    errors = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            if delete:
                d.wait("!!document.querySelector('#retry-load')")
                d.click("#retry-load")
            d.wait("document.querySelectorAll('.folder-action').length===4")
            if tabs:
                d.wait("document.querySelectorAll('[role=tab]').length>=4")
                assert not d.js("document.body.innerText.includes('批')")
                d.click("#tab-delete_folder")
                d.wait("document.querySelectorAll('.folder-action').length===2")
                d.click("#contents-2")
                d.wait("document.querySelectorAll('dialog[open] .member').length===3")
                d.click("#member-close")
                d.wait("!document.querySelector('dialog')")
                d.click("#accept-2")
                d.selected(1)
                d.click("#tab-rename_folder")
                d.wait("!!document.querySelector('#accept-0')")
                d.click("#accept-0")
                d.selected(1)
                d.shot("tabs-rename")
                assert d.js(
                    "document.querySelector('#picked').dataset.count==='2' && document.querySelector('#tab-selected small').textContent==='2'"
                )
                d.click("#tab-selected")
                d.wait("document.querySelectorAll('.intent').length===2")
                d.selected(2)
                assert d.js("document.querySelector('#execute').disabled===false")
                d.fits()
                d.shot("tabs-selected")
                d.click("#tab-delete_folder")
                d.wait("document.querySelector('#accept-2')?.getAttribute('aria-checked')==='true'")
                w.resize(820, 550)
                d.wait("innerWidth<=830")
                d.fits()
                d.shot("tabs-delete-narrow")
                d.click("#execute")
                d.wait("document.querySelector('#execute')?.disabled===false")
                assert not posts and len(decisions) == 1
                d.click("#execute")
                d.wait("document.querySelector('#outcome')?.dataset.status==='applied'")
                assert len(decisions) == 2 and posts == ["edit", "del"]
                assert confirmations == [102]
                assert client(key)["results"] == [
                    "applied",
                    "skipped",
                    "applied",
                    "skipped",
                ]
                d.shot("tabs-done")
                return
            d.fits()
            assert not posts and d.js("document.querySelector('#execute').disabled")
            d.key("a", ctrl=True)
            d.selected(4)
            d.click("#invert")
            d.selected(0)
            a, b = d.point("#accept-0"), d.point("#accept-2")
            d.mouse("Pressed", a)
            d.mouse("Moved", b)
            d.mouse("Released", b)
            d.selected(3)
            d.click("#accept-1")
            d.selected(2)
            d.shot("folders-" + mode)
            assert d.js("document.querySelector('.folder-summary').innerText.includes('46')")
            if delete:
                d.click("#contents-0")
                d.wait("document.querySelectorAll('dialog[open] .member').length>1")
                d.wait("!!document.querySelector('dialog[open] .cover img')")
                assert d.js("document.querySelector('dialog').innerText.includes('已失效视频')")
                assert d.js("document.querySelector('dialog').innerText.includes('平台未返回标题')")
                d.shot("folders-contents")
                d.click("#member-next")
                d.wait("!document.querySelector('dialog').innerText.includes('已失效视频')")
                d.click("#member-search")
                d.cdp("Input.insertText", text="BV0000000043")
                d.wait("document.querySelectorAll('.member').length===1")
                assert d.js("document.querySelector('.member').innerText.includes('镜头练习 43')")
                d.click("#member-close")
                d.selected(2)
            else:
                assert d.js("document.body.innerText.includes('镜头与调色')")
                d.click("#search")
                d.cdp("Input.insertText", text="调色")
                d.wait("document.querySelectorAll('.folder-action').length===1")
                assert d.js(
                    "!document.querySelector('#execute').disabled && document.querySelector('.review-link').innerText.includes('1 项')"
                )
                d.click("#clear-search")
            w.resize(820, 550)
            d.wait("innerWidth<=830")
            d.fits()
            d.wait(
                "[...document.querySelectorAll('.folder-action')].every(el=>el.scrollWidth<=el.clientWidth+1)"
            )
            d.shot("folders-" + mode + "-narrow")
            d.click("#execute")
            d.wait("document.querySelector('#execute')?.disabled===false")
            assert not posts and len(decisions) == 1
            if delete:
                # The opening snapshot also uses the ID list for hidden items.
                # Simulate a second 412 specifically at the confirmed pre-write check.
                limited.add("ids")
            d.click("#execute")
            if delete:
                d.wait("!!document.querySelector('#retry-load')")
                assert not posts
                d.click("#retry-load")
                d.wait("document.querySelectorAll('.folder-action').length===4")
                d.selected(2)
                assert d.js(
                    "document.querySelector('#accept-0').getAttribute('aria-checked')==='true'"
                )
                assert d.js(
                    "document.querySelector('#accept-2').getAttribute('aria-checked')==='true'"
                )
                assert len(decisions) == 2 and not posts
                d.click("#execute")
            d.wait("document.querySelector('#outcome')?.dataset.status==='applied'")
            assert posts == (["del"] if delete else ["edit", "edit"])
            assert len(decisions) == (3 if delete else 2)
            assert confirmations == ([100, 102, 100, 102] if delete else [])
            d.shot("folders-" + mode + "-receipt")
            assert client(key)["results"] == [
                "applied",
                "skipped",
                "applied",
                "skipped",
            ]
        except Exception as ex:
            errors.append(ex)
        finally:
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if errors:
        raise errors[0]
