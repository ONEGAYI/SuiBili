"""Offline virtual-list acceptance; an explicit sealed snapshot is replayed without network."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from test_desktop import isolated
from test_window import Driver

from suibili.desktop.live import Feed, _Folder

pytestmark = pytest.mark.skipif(not isolated(), reason="private Win32 desktop required")


def replay(feed):
    import win32crypt

    raw = (Path(os.environ["SUIBILI_QA_LOG"]).parent / "react/private-preview.dpapi").read_bytes()
    data = json.loads(win32crypt.CryptUnprotectData(raw, None, None, None, 1)[1])
    feed.rows = data["rows"]
    feed.folders = [
        _Folder(i, f["title"], f["count"], f.get("visibility"), state="complete")
        for i, f in enumerate(data["folders"])
    ]
    feed.cache = data["images"]
    feed.keys = {row["id"]: row["id"] if row["id"] in feed.cache else None for row in feed.rows}
    feed.error = data["error"]
    feed.stopped.set()  # Only sealed images from this replay are available.
    feed.finished = True


class MockLibrary:
    """Drive the real bridge through directory, 20-item pages, throttle and cancellation."""

    def __init__(self):
        self.calls = []
        self.release = Event()

    async def call(self, tool, args):
        assert tool == "bili_list" and args["source"] == "favorites"
        target = args.get("target")
        start = int(args.get("cursor", 0))
        self.calls.append((target, start))
        if target is None:
            total = 31
            folders = ["数字电路与系统", "学习计划", "公开性未标注"]
            items = [
                dict(
                    media_id=i + 100,
                    title=folders[i] if i < 3 else f"模拟收藏夹 {i}",
                    media_count=1200 if i == 0 else 40,
                    visibility=("public", "private", None)[i % 3],
                )
                for i in range(start, min(total, start + args["limit"]))
            ]
        else:
            assert args["limit"] == 20 and args["include_cover"]
            assert target in (100, 101, 102)
            total = 1200 if target == 100 else 40
            if target == 102 and start:
                assert await asyncio.to_thread(self.release.wait, 8)
            items = [
                dict(
                    bvid=f"BV{i:010}",
                    title="测试长标题" + "内容" * 36 + str(i),
                    uploader="示例UP主",
                    duration_sec=5025,
                    invalid_candidate=i == 5,
                )
                for i in range(start, start + 20)
            ]
        end = start + len(items)
        data = dict(items=items, next_cursor=str(end) if end < total else None)
        if target == 101 and not start:
            data["partial_error"] = "RATE_LIMITED"
        return SimpleNamespace(isError=False, structuredContent=data)


def exercise_directory(d, source):
    def shown(n):
        d.wait(f"document.querySelector('#shown')?.dataset.count==='{n}'")

    d.wait("document.querySelectorAll('.folder-card').length===31")
    assert not d.js("document.querySelector('[data-video]') || document.images.length")
    assert d.js("document.querySelector('#open-1').textContent.includes('私密')")
    assert d.js("document.querySelector('#open-2').textContent.includes('未知')")
    d.fits()
    d.shot("shelf-directory")
    d.click("#search")
    d.cdp("Input.insertText", text="数字电路")
    d.wait("document.querySelectorAll('.folder-card').length===1")
    d.click("#clear-search")
    d.click("#inbox")
    d.click("#invalid")
    d.click("#directory")
    assert source.calls == [(None, 0), (None, 30)]
    d.click("#open-0")
    shown(1200)
    d.click("#inbox")
    d.click("#folder-0")
    shown(1200)
    assert source.calls[2:] == [(100, i) for i in range(0, 1200, 20)]
    d.click("#folder-1")
    shown(20)
    d.wait("document.querySelector('[role=status]').textContent.includes('限流')")
    d.click("#resume")
    shown(40)
    assert source.calls[-2:] == [(101, 0), (101, 20)]
    d.click("#folder-2")
    shown(20)
    d.click("#pause")
    d.wait("document.querySelector('[role=status]').textContent.includes('已暂停')")
    source.release.set()
    d.click("#resume")
    shown(40)
    assert source.calls[-3:] == [(102, 0), (102, 20), (102, 20)]
    print("directory only; scoped 20-item pages, reuse, throttle, pause/resume OK")


def exercise(d, feed):
    d.click("#inbox")
    total = len(feed.rows)
    d.wait("document.querySelector('#shown')?.dataset.count==='" + str(total) + "'")
    assert sorted(d.js("Object.keys(window.pywebview.api)")) == ["covers", "favorites"]
    assert not d.js("!!document.querySelector('#approve,#review,#reject,#skip')")
    mounted = d.js("document.querySelectorAll('[data-video]').length")
    assert 3 <= mounted < 40
    if feed.cache:
        d.wait("document.querySelectorAll('.cover img').length >= 2")
        d.wait("Array.from(document.images).every(i=>i.complete && i.naturalWidth>0)")
    print(
        "available rows",
        total,
        "mounted",
        mounted,
        "rendered images",
        d.js("document.images.length"),
    )
    d.fits()
    d.shot("shelf")
    invalid = sum(v["invalid"] for v in feed.rows)
    d.click("#invalid")
    d.wait("document.querySelector('#shown').dataset.count==='" + str(invalid) + "'")
    assert d.js("document.querySelectorAll('[aria-current=page]').length===1")
    assert d.js("!!document.querySelector('.invalid-mark') && !document.querySelector('#execute')")
    d.shot("shelf-invalid")
    d.click("#inbox")
    d.wait("document.querySelector('#shown').dataset.count==='" + str(total) + "'")

    def chosen(n):
        d.wait("document.querySelector('#picked').dataset.count==='" + str(n) + "'")

    first = d.point("#pick-0")
    third = d.point("#pick-2")
    d.mouse("Pressed", first)
    d.mouse("Moved", third)
    d.mouse("Released", third)
    chosen(3)
    d.click("#invert")
    chosen(total - 3)
    d.click("#clear")
    chosen(0)
    start = time.monotonic()
    d.key("a", ctrl=True)
    chosen(total)
    print("Ctrl+A to DOM confirmation ms", round(1000 * (time.monotonic() - start)))
    d.click("#clear")
    d.mouse("Pressed", first)
    edge = [first[0], d.js("document.querySelector('.rows').getBoundingClientRect().bottom-1")]
    d.mouse("Moved", edge)
    d.wait("Number(document.querySelector('#picked').dataset.count)>22")
    d.mouse("Released", edge)
    d.click("#clear")
    d.js("document.querySelector('.rows').scrollTop=99999999")
    d.wait("!!document.querySelector('#pick-" + str(total - 1) + "')")
    d.click("#pick-" + str(total - 1))
    chosen(1)
    d.click("#top")
    d.wait("!!document.querySelector('#pick-0')")
    d.click("#pick-0", 8)
    chosen(total)
    d.click("#clear")
    d.click("#search")
    title = max(feed.rows, key=lambda v: len(v["title"]))["title"]
    d.cdp("Input.insertText", text=title)
    d.wait(
        "document.querySelectorAll('[data-video]').length>0 && Number(document.querySelector('#shown').dataset.count)<100"
    )
    d.window.resize(820, 550)
    d.wait("innerWidth<=830")
    d.fits()
    d.click(".show-title")
    d.wait("!!document.querySelector('.full-title')")
    assert d.js(
        "document.querySelector('.full-title').textContent===document.querySelector('.title').textContent"
    )
    d.shot("shelf-title")
    d.click(".close-title")
    d.click("#clear-search")
    d.click("#folder-0")
    count = sum(r["folder"] == 0 for r in feed.rows)
    d.wait("document.querySelector('#shown')?.dataset.count==='" + str(count) + "'")
    d.click("#all")
    chosen(count)
    d.shot("shelf-small")
    print("drag, reverse, scroll, Shift range, search, full title and folder scope OK")


def test_list_on_private_desktop():
    import webview

    from suibili.desktop.live import preview_window

    assert isolated()
    feed = Feed()
    source = MockLibrary()
    worker = None
    if "--sampled" in sys.argv:
        replay(feed)
    else:
        worker = Thread(target=asyncio.run, args=(feed.serve(source.call, pause=0),), daemon=True)
        worker.start()
    w = preview_window(feed)
    issues = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            d = Driver(w)
            if worker:
                exercise_directory(d, source)
            calls = list(source.calls)
            exercise(d, feed)
            assert source.calls == calls
        except Exception as exc:
            issues.append(exc)
        finally:
            source.release.set()
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if worker:
        worker.join(timeout=2)
        assert not worker.is_alive()
    if issues:
        raise issues[0]
