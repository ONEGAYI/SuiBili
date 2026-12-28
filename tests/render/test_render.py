"""Local synthetic MP4 tracks only, without account state or remote media."""

import asyncio
import json
import shutil
import subprocess
import wave
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from suibili.contracts import SuiError
from suibili.media.render import render


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "synthetic.m4s"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom")
    return {"video": path, "audio": path}


@pytest.fixture(scope="module")
def tracks(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg not installed")
    root = tmp_path_factory.mktemp("轨道 with spaces")
    video = root / "test.m4s"
    vertical = root / "portrait.m4s"
    audio = root / "test audio.m4s"

    def encode(inputs, options, dest):
        subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                *inputs,
                *options,
                "-movflags",
                "frag_keyframe+empty_moov+default_base_moof+dash",
                "-f",
                "mp4",
                str(dest),
            ],
            check=True,
            timeout=20,
        )

    # The centre marker changes from red to blue exactly at 1 s.
    for size, dest in [("640x360", video), ("270x480", vertical)]:
        encode(
            ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate=10:duration=3"],
            [
                "-vf",
                "drawbox=x=iw/3:y=ih/3:w=iw/3:h=ih/3:color=red:t=fill,"
                "drawbox=x=iw/3:y=ih/3:w=iw/3:h=ih/3:color=blue:t=fill:enable='gte(t,1)'",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-g",
                "10",
            ],
            dest,
        )
    encode(
        ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3"],
        ["-c:a", "aac"],
        audio,
    )
    return {"video": video, "audio": audio, "portrait": vertical}


async def output(streams, out, mode="frames", stamps=None, start=0, end=3000):
    return await render(
        streams, out, mode=mode, timestamps_ms=stamps or [], start_ms=start, end_ms=end
    )


@pytest.mark.parametrize(
    "mode,marks,start,end",
    [
        ("invalid", [], 0, 1000),
        ("frames", [], 0, 1000),
        ("frames", [-1], 0, 1000),
        ("frames", [1000], 0, 1000),
        ("frames", [False], 0, 1000),
        ("frames", list(range(13)), 0, 1000),
        ("storyboard", [1], 2, 1000),
        ("audio", [], 1000, 1000),
        ("clip", [], 0, 120001),
    ],
)
async def test_bounds_before_start(source, tmp_path, mode, marks, start, end):
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        await output(source, tmp_path, mode, marks, start, end)


@pytest.mark.parametrize(
    "value", ["https://private.invalid/video", Path("//example.invalid/video"), None]
)
async def test_no_remote_or_missing_input(value, tmp_path, monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(SuiError, match="MEDIA_SOURCE_REJECTED|MEDIA_UNAVAILABLE"):
        await output({"video": value}, tmp_path, stamps=[10])
    spawn.assert_not_called()


async def test_reject_playlist_even_disguised_as_mp4(tmp_path, monkeypatch):
    movie = tmp_path / "track.mp4"
    movie.write_bytes(b"#EXTM3U\n#EXTINF:9\nhttps://example.invalid/other.mp4")
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(SuiError, match="MEDIA_SOURCE_REJECTED"):
        await output({"video": movie}, tmp_path, stamps=[10])
    spawn.assert_not_called()


async def test_missing_ffmpeg(source, tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda *_: None)
    with pytest.raises(SuiError, match="FFMPEG_UNAVAILABLE"):
        await output(source, tmp_path, stamps=[1])


async def test_frame_timing_repeat_no_clobber_and_last_frame(tracks, tmp_path):
    marks = [1123, 100, 100, 2999, 999, 1000]
    result = await output(tracks, tmp_path, stamps=marks)
    paths = result["paths"]
    assert result["timestamps_ms"] == marks
    assert len(set(paths)) == len(marks)
    for p, t in zip(paths, marks, strict=True):
        assert p.parent == tmp_path
        with Image.open(p) as im:
            assert im.size == (640, 360) and im.format == "JPEG"
            red, _, blue = im.getpixel((320, 180))
            assert (red > blue) == (t < 1000)
    assert set(tmp_path.iterdir()) == set(paths)
    with pytest.raises(SuiError, match="MEDIA_OUTPUT_ERROR"):
        await output(tracks, tmp_path, stamps=marks)
    assert set(tmp_path.iterdir()) == set(paths)


@pytest.mark.parametrize("key", ["video", "portrait"])
async def test_contact_sheet_preserves_orientation(tracks, tmp_path, key):
    times = [100, 501, 1000, 1510, 2000, 2799]
    result = await output({"video": tracks[key]}, tmp_path, "storyboard", times)
    assert result["timestamps_ms"] == times and len(result["paths"]) == 1
    with Image.open(result["paths"][0]) as im:
        assert im.format == "JPEG"
        assert 720 <= im.width <= 1800
        assert 500 <= im.height <= 1700
        if key == "video":
            assert im.width > im.height
        else:
            assert im.width < im.height
    assert set(tmp_path.iterdir()) == set(result["paths"])


async def test_sparse_frame_holds_until_next_frame(tracks, tmp_path):
    slides = tmp_path / "slides.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(tracks["video"]),
            "-vf",
            "select='not(mod(n,10))'",
            "-r",
            "1",
            "-c:v",
            "libx264",
            "-g",
            "3",
            "-bf",
            "0",
            str(slides),
        ],
        timeout=15,
        check=True,
    )
    result = await output({"video": slides}, tmp_path, stamps=[0, 999, 1000, 1999, 2999])
    for stamp, path in zip(result["timestamps_ms"], result["paths"], strict=True):
        with Image.open(path) as image:
            red, _, blue = image.getpixel((320, 180))
            assert (red > blue) == (stamp < 1000)


async def test_no_header_only_audio_for_absent_interval(tracks, tmp_path):
    with pytest.raises(SuiError, match="MEDIA_FAILED"):
        await output(tracks, tmp_path, mode="audio", start=5000, end=5500)
    assert not list(tmp_path.iterdir())


async def test_audio_and_clip_duration(tracks, tmp_path):
    result = await output(tracks, tmp_path, mode="audio", start=825, end=2325)
    audio = tmp_path / "audio.wav"
    assert result == {"paths": [audio], "timestamps_ms": []}
    with wave.open(str(audio), "rb") as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
        assert abs(wav.getnframes() - 24000) <= 1
    result = await output(tracks, tmp_path, mode="clip", start=825, end=2325)
    clip = tmp_path / "clip.mp4"
    assert result == {"paths": [clip], "timestamps_ms": []}
    if shutil.which("ffprobe"):
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,start_time,duration",
                "-of",
                "json",
                str(clip),
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
        streams = json.loads(proc.stdout)["streams"]
        assert {s["codec_type"] for s in streams} == {"video", "audio"}
        for s in streams:
            assert abs(float(s["duration"]) - 1.5) <= 0.101
            assert abs(float(s["start_time"])) <= 0.101


async def test_security_flags_and_cleanup_on_error(tmp_path, source, monkeypatch):
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        Path(args[-1]).write_bytes(b"partial")
        return Mock(wait=AsyncMock(return_value=1), returncode=1)

    monkeypatch.setenv("SUIBILI_HOME", "secret-dir")
    monkeypatch.setenv("FFREPORT", "file=secret-report.log")
    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(SuiError, match="MEDIA_FAILED"):
        await output(source, tmp_path, mode="clip", start=1234, end=2567)
    assert len(calls) == 1
    args, kw = calls[0]
    assert "-nostdin" in args and kw["stdin"] == subprocess.DEVNULL and not kw.get("shell")
    assert kw["stderr"] == subprocess.DEVNULL
    assert "FFREPORT" not in kw["env"] and "secret-dir" not in repr(kw["env"])
    assert args.count("-protocol_whitelist") == 2 and args.count("file") == 2
    assert args.count("mov") == 2 and args.count("1.234") == 2
    assert list(tmp_path.iterdir()) == [source["video"]]


@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancel_reap_child(source, tmp_path, monkeypatch, cancel):
    proc = Mock(returncode=None)
    exc = asyncio.CancelledError() if cancel else TimeoutError()
    proc.wait = AsyncMock(side_effect=[exc, -1])
    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(asyncio.CancelledError if cancel else SuiError) as caught:
        await output(source, tmp_path, mode="audio")
    if not cancel:
        assert caught.value.code == "MEDIA_TIMEOUT"
    proc.kill.assert_called_once()
    assert proc.wait.await_count == 2
    assert list(tmp_path.iterdir()) == [source["video"]]
