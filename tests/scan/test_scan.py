"""One local FFmpeg pass; no real site, account, or downloaded media."""

import asyncio
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image, ImageDraw

from suibili.contracts import SuiError
from suibili.media.scan import scan
from suibili.media.vision import Sample


def frame(number, width, height):
    """Six vertical stripes encode the source frame, independent of OCR or a font."""
    image = Image.new("RGB", (width, height), "black")
    pen = ImageDraw.Draw(image)
    for i in range(6):
        if number & (1 << i):
            pen.rectangle((width * i // 6, 0, width * (i + 1) // 6 - 1, height - 1), fill="white")
    return image.tobytes()


def decode(image):
    return sum(
        1 << i
        for i in range(6)
        if image.getpixel((image.width * (2 * i + 1) // 12, image.height // 2))[0] > 127
    )


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("local FFmpeg not installed")
    base = tmp_path_factory.mktemp("分 P")
    results = []
    for rate, width, height in [(10, 320, 180), (1, 180, 320)]:
        dest = base / f"{rate}fps.m4s"
        subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "rawvideo",
                "-pixel_format",
                "rgb24",
                "-video_size",
                f"{width}x{height}",
                "-framerate",
                str(rate),
                "-i",
                "pipe:0",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-g",
                str(rate * 2),
                "-bf",
                "0",
                "-movflags",
                "frag_keyframe+empty_moov+default_base_moof+dash",
                "-f",
                "mp4",
                str(dest),
            ],
            input=b"".join(frame(i, width, height) for i in range(4 * rate)),
            check=True,
            timeout=20,
        )
        results.append(dest)
    return results


@pytest.mark.parametrize(
    "rate,index,start,end",
    [
        (10, 0, 0, 3000),
        (10, 0, 999, 4000),
        (10, 0, 1000, 4000),
        (10, 0, 1199, 1200),
        (10, 0, 3999, 4000),
        (1, 1, 999, 4000),
        (1, 1, 1201, 2402),
        (1, 1, 3949, 4000),
    ],
)
async def test_decoded_number_matches_displayed_frame(videos, tmp_path, rate, index, start, end):
    samples = await scan(videos[index], start_ms=start, end_ms=end, scratch=tmp_path)
    assert [s.at_ms for s in samples] == list(range(start, end, 400))
    for s in samples:
        assert isinstance(s, Sample) and s.image.mode == "RGB"
        w, h = s.image.size
        assert 320 <= max(w, h) <= 384
        assert abs(w / h - (16 / 9 if index == 0 else 9 / 16)) < 0.01
        assert decode(s.image) == s.at_ms * rate // 1000
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "start,end", [(-1, 100), (100, 100), (200, 100), (0, 600001), (True, 100), (1, 2.1)]
)
async def test_bad_windows_rejected_before_reading_tracks(start, end, tmp_path):
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await scan(tmp_path / "missing.m4s", start_ms=start, end_ms=end, scratch=tmp_path)


@pytest.fixture
def staged(tmp_path):
    video = tmp_path / "approved.m4s"
    video.write_bytes(b"\x00\x00\x00\x18ftypisom")
    return video


async def test_one_bounded_local_only_decode_pass(tmp_path, staged, monkeypatch):
    async def fake(*args, **kwargs):
        assert "-nostdin" in args and "-noaccurate_seek" in args
        assert args[args.index("-ss") + 1] == "11.999"
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert args[args.index("-f") + 1] == "mov"
        assert args[args.index("-enable_drefs") + 1] == "0"
        assert args[args.index("-i") + 1] == str(staged)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["stderr"] == subprocess.DEVNULL
        count = int(args[args.index("-frames:v") + 1])
        assert count == 360
        Path(args[-1]).write_bytes((b"P6\n3 1\n255\n" + b"\x88" * 9) * count)
        return Mock(wait=AsyncMock(return_value=0), returncode=0)

    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    spawn = AsyncMock(side_effect=fake)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    samples = await scan(staged, start_ms=11999, end_ms=611999, scratch=tmp_path)
    assert len(samples) == 360
    assert len({s.at_ms for s in samples}) == 360
    assert samples[0].at_ms == 11999 and 610000 < samples[-1].at_ms < 611999
    spawn.assert_awaited_once()
    assert list(tmp_path.iterdir()) == [staged]


@pytest.mark.parametrize(
    "item", [b"truncated", b"P6\n352 352\n255\npartial", b"P6\n9999999 1\n255\nbad"]
)
async def test_invalid_ffmpeg_result_has_no_partial_images(staged, tmp_path, monkeypatch, item):
    async def fake(*args, **kwargs):
        Path(args[-1]).write_bytes(b"P6\n2 1\n255\n" + b"\0" * 6 + item)
        return Mock(wait=AsyncMock(return_value=0), returncode=0)

    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    with pytest.raises(SuiError, match="MEDIA_FAILED"):
        await scan(staged, start_ms=0, end_ms=900, scratch=tmp_path)
    assert list(tmp_path.iterdir()) == [staged]


async def test_cancel_during_rgb_conversion_cleans_scratch(staged, tmp_path, monkeypatch):
    async def fake(*args, **kwargs):
        Path(args[-1]).write_bytes((b"P6\n3 1\n255\n" + b"\x88" * 9) * 3)
        return Mock(wait=AsyncMock(return_value=0), returncode=0)

    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await scan(staged, start_ms=0, end_ms=900, scratch=tmp_path)
    assert list(tmp_path.iterdir()) == [staged]


@pytest.mark.parametrize("abort", [TimeoutError(), asyncio.CancelledError()])
async def test_interruption_reaps_process_and_removes_output(staged, tmp_path, monkeypatch, abort):
    proc = Mock(returncode=None)
    proc.wait = AsyncMock(side_effect=[abort, -1])

    async def fake(*args, **kwargs):
        Path(args[-1]).write_bytes(b"partial")
        return proc

    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    with pytest.raises(
        SuiError if isinstance(abort, TimeoutError) else asyncio.CancelledError
    ) as e:
        await scan(staged, start_ms=0, end_ms=2000, scratch=tmp_path)
    if isinstance(abort, TimeoutError):
        assert e.value.code == "MEDIA_TIMEOUT"
    proc.kill.assert_called_once()
    assert proc.wait.await_count == 2
    assert list(tmp_path.iterdir()) == [staged]
