"""Offline virtual-list acceptance; an explicit sealed snapshot is replayed without network."""

import json
import os
import sys
import time
from pathlib import Path

import pytest
from test_desktop import isolated
from test_window import Driver

from suibili.desktop.live import Feed

pytestmark = pytest.mark.skipif(not isolated(), reason="private Win32 desktop required")


def replay():
    feed = Feed()
    if "--sampled" in sys.argv:
        import win32crypt

        raw = (
            Path(os.environ["SUIBILI_QA_LOG"]).parent / "react/private-preview.dpapi"
        ).read_bytes()
        data = json.loads(win32crypt.CryptUnprotectData(raw, None, None, None, 1)[1])
        feed.rows = data["rows"]
        feed.folders = data["folders"]
        feed.cache = data["images"]
        feed.keys = {row["id"]: row["id"] if row["id"] in feed.cache else None for row in feed.rows}
        feed.error = data["error"]
    else:
        feed.rows = [
            dict(
                id=str(i),
                folder=i % 30,
                title="测试长标题" + "内容" * 36 + str(i),
                time="1:23:45",
                uploader="示例UP主",
                available=True,
            )
            for i in range(1200)
        ]
        feed.folders = [dict(title="模拟收藏夹" + str(i), count=40) for i in range(30)]
    feed.stopped.set()  # Only sealed images from this replay are available.
    feed.finished = True
    return feed


def exercise(d, feed):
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
    if "--sampled" in sys.argv:
        invalid = sum(v["invalid"] for v in feed.rows)
        d.click("#invalid")
        d.wait("document.querySelector('#shown').dataset.count==='" + str(invalid) + "'")
        assert d.js("document.querySelectorAll('[aria-current=page]').length===1")
        assert d.js(
            "!!document.querySelector('.invalid-mark') && !document.querySelector('#execute')"
        )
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
    feed = replay()
    w = preview_window(feed)
    issues = []

    def drive():
        try:
            assert w.events.loaded.wait(12)
            exercise(Driver(w), feed)
        except Exception as exc:
            issues.append(exc)
        finally:
            w.destroy()

    webview.start(drive, gui="edgechromium")
    if issues:
        raise issues[0]
