"""No credentials, remote URLs, models or user content. Optional local WinRT smoke."""

import asyncio
import json
import os
from pathlib import Path, PureWindowsPath
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image, ImageDraw, ImageFont

from suibili.media import ocr
from suibili.media.vision import OcrLine, OcrPage


@pytest.fixture
def frame(tmp_path):
    name = tmp_path / "中 文 & [1] $(sample).jpg"
    Image.new("RGB", (600, 400), "white").save(name)
    return name


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(ocr, "_host", lambda: Path("powershell.exe"))
    monkeypatch.setenv("BILI_SECRET", "private")
    proc = Mock(returncode=0)
    proc.communicate = AsyncMock(return_value=(b"[]", b""))
    proc.wait = AsyncMock()
    launch = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    return launch, proc


def row(text="图 像 识 别 Hello World"):
    return {"text": text, "box": [0.2, 0.16, 0.9, 0.33]}


async def test_only_local_frames_pass_as_data_not_arguments(frame, host):
    launch, proc = host
    paths = [Path("relative.jpg"), frame, Path("//example.invalid/share/frame.png"), frame]
    proc.communicate.return_value = (json.dumps([{"lines": [row()]}, {"lines": []}]).encode(), b"")
    pages = await ocr.recognize(paths)
    assert pages == [
        OcrPage("failed", []),
        OcrPage("ok", [OcrLine("图像识别 Hello World", (0.2, 0.16, 0.9, 0.33))]),
        OcrPage("failed", []),
        OcrPage("empty", []),
    ]
    launch.assert_awaited_once()
    args, kwargs = launch.await_args
    assert "-NoProfile" in args and "-NonInteractive" in args and "-File" in args
    assert "-Command" not in args and str(frame) not in str(args)
    assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert "BILI_SECRET" not in kwargs["env"]
    assert json.loads(proc.communicate.await_args.args[0]) == [str(frame), str(frame)]


async def test_no_engine_without_spawning(frame, host, monkeypatch):
    monkeypatch.setattr(ocr, "_host", lambda: None)
    assert await ocr.recognize([]) == []
    assert await ocr.recognize([frame]) == [OcrPage("unavailable", [])]
    host[0].assert_not_called()


async def test_windows_shell_receives_only_minimal_environment(frame, host, monkeypatch):
    monkeypatch.setenv("SystemDrive", "C:")
    monkeypatch.setenv("HTTP_PROXY", "private.invalid")
    await ocr.recognize([frame])
    env = host[0].await_args.kwargs["env"]
    assert env["SystemDrive"] == "C:"
    assert env.keys() <= {"SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP"}


async def test_windows_shell_derives_missing_drive_from_system_host(frame, host, monkeypatch):
    monkeypatch.delenv("SystemDrive", raising=False)
    monkeypatch.setattr(ocr, "_host", lambda: PureWindowsPath("E:/Windows/System32/powershell.exe"))
    await ocr.recognize([frame])
    assert host[0].await_args.kwargs["env"]["SystemDrive"] == "E:"


@pytest.mark.parametrize("bad", [b"BAD\nPRIVATE", b"[]", b"{}", b'[{"lines":{}}]'])
async def test_host_protocol_failure_is_not_no_text(frame, host, bad):
    host[1].communicate.return_value = (bad, b"")
    assert await ocr.recognize([frame]) == [OcrPage("failed", [])]


async def test_failed_page_and_invalid_boxes_never_pollute_valid_pages(frame, host):
    pages = [
        {"status": "failed"},
        {"lines": [{"text": "private", "box": [0, 0, 1, -1]}]},
        {"lines": [{"text": "private", "box": [0, 0, 1, float("nan")]}]},
        {"lines": [row("API 接 口 2026")]},
    ]
    host[1].communicate.return_value = (json.dumps(pages).encode(), b"")
    response = await ocr.recognize([frame] * len(pages))
    assert [p.status for p in response] == ["failed", "failed", "failed", "ok"]
    assert response[-1].lines[0].text == "API 接口 2026"
    assert "private" not in str(response)


async def test_language_unavailable(frame, host):
    host[1].communicate.return_value = (b"", b"")
    host[1].returncode = 3
    assert await ocr.recognize([frame]) == [OcrPage("unavailable", [])]


async def test_single_page_cjk_punctuation_and_latin_boundaries(frame, host):
    host[1].communicate.return_value = (
        json.dumps([{"lines": [row("第 1 章 ： 图 像 ， 文 字 。 Data Model")]}]).encode(),
        b"",
    )
    (page,) = await ocr.recognize([frame])
    assert page.lines[0].text == "第 1 章：图像，文字。Data Model"


async def test_oversize_batch_and_non_image_are_not_sent(frame, host):
    assert len(await ocr.recognize([frame] * 13)) == 13
    not_image = frame.with_suffix(".toml")
    not_image.touch()
    assert await ocr.recognize([not_image]) == [OcrPage("failed", [])]
    host[0].assert_not_called()


async def test_cleanup_on_timeout(frame, host):
    proc = host[1]
    proc.returncode = None
    proc.communicate.side_effect = TimeoutError()
    assert await ocr.recognize([frame]) == [OcrPage("failed", [])]
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


async def test_cancel_propagates_after_cleanup(frame, host):
    proc = host[1]
    proc.returncode = None
    proc.communicate.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await ocr.recognize([frame])
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


@pytest.mark.skipif(
    os.environ.get("SUIBILI_TEST_WINRT") != "1" or os.name != "nt",
    reason="Opt-in offline Windows OCR test requires the system Chinese language pack.",
)
async def test_local_winrt_positions_and_chinese(frame, tmp_path, monkeypatch):
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    image = Image.new("RGB", (960, 540), "white")
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"), 32)
    draw = ImageDraw.Draw(image)
    draw.text((80, 70), "图像识别测试", font=font, fill="black")
    draw.text((380, 420), "机器学习", font=font, fill="black")
    page = tmp_path / "文字和位置.png"
    image.save(page)
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"invalid")
    first, bad, blank = await ocr.recognize([page, broken, frame])
    assert not (caller / "%SystemDrive%").exists()
    assert not list(caller.iterdir())
    assert first.status == "ok" and bad.status == "failed" and blank.status == "empty"
    assert any("图像识别" in line.text and line.box[3] < 0.3 for line in first.lines)
    assert any("机器学习" in line.text and line.box[1] > 0.7 for line in first.lines)
    for line in first.lines:
        x0, y0, x1, y1 = line.box
        assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1


@pytest.mark.skipif(
    os.environ.get("SUIBILI_TEST_WINRT") != "1" or os.name != "nt",
    reason="Opt-in Chinese Windows OCR smoke test.",
)
async def test_large_slide_title_survives_empty_enlarged_pass():
    # Our original landscape lesson: WinRT reads a plain background at both
    # sizes but returns no lines at 1.75x on this detailed background.
    path = Path(__file__).resolve().with_name("landscape-slide.jpg")
    (result,) = await ocr.recognize([path])
    assert any("空气透视" in line.text and line.box[3] < 0.35 for line in result.lines)
