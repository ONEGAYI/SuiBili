"""Render only locally staged MP4 tracks. No shell, credentials or network inputs."""

import asyncio
import os
import shutil
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from suibili import diagnostics
from suibili.contracts import SuiError

_LIMITS = {"audio": 600_000, "clip": 120_000}
_FRAME_MODES = ("frames", "storyboard")


def _validate(mode: str, marks: list[int], start: int, end: int) -> None:
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise SuiError("INVALID_REQUEST")
    if mode in _FRAME_MODES:
        if not 1 <= len(marks) <= 12 or any(
            type(t) is not int or not start <= t < end for t in marks
        ):
            raise SuiError("INVALID_REQUEST")
    elif mode not in _LIMITS or end - start > _LIMITS[mode] or marks:
        raise SuiError("INVALID_REQUEST")


def _track(streams: dict, kind: str) -> Path:
    path = streams.get(kind)
    if path is None:
        raise SuiError("MEDIA_UNAVAILABLE")
    if not isinstance(path, Path) or path.as_posix().startswith("//"):
        raise SuiError("MEDIA_SOURCE_REJECTED")
    try:
        if path.is_symlink() or not path.is_file():
            raise SuiError("MEDIA_SOURCE_REJECTED")
        with path.open("rb") as f:
            # A playlist renamed to .mp4 must not be passed to the demuxer.
            if f.read(8)[4:] not in {b"ftyp", b"styp", b"moov", b"free"}:
                raise SuiError("MEDIA_SOURCE_REJECTED")
        return path.resolve(strict=True)
    except OSError:
        raise SuiError("MEDIA_UNAVAILABLE") from None


def _input(track: Path, start: int) -> list[str]:
    return [
        "-protocol_whitelist",
        "file",
        "-f",
        "mov",
        "-enable_drefs",
        "0",
        "-threads",
        "2",
        "-ss",
        f"{start / 1000:.3f}",
        "-i",
        str(track),
    ]


def _scale(limit: int) -> str:
    # Preserve display aspect ratio after autorotation and use square pixels.
    return (
        f"scale=w='trunc(min(ih*dar,min({limit},{limit}*dar))/2)*2':"
        f"h='trunc(min(ih,min({limit},{limit}/dar))/2)*2',setsar=1"
    )


async def _run(args: list[str], destination: Path) -> None:
    binary = shutil.which("ffmpeg")
    if not binary:
        raise SuiError("FFMPEG_UNAVAILABLE")
    # In particular do not inherit FFREPORT, proxy settings, or application secrets.
    env = {
        k: os.environ[k]
        for k in ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "LANG")
        if k in os.environ
    }
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-nostdin",
            "-v",
            "error",
            "-abort_on",
            "empty_output_stream",
            "-n",
            *args,
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            str(destination),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise SuiError("FFMPEG_UNAVAILABLE") from None
    try:
        async with asyncio.timeout(120):
            status = await proc.wait()
    except TimeoutError:
        raise SuiError("MEDIA_TIMEOUT") from None
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    if status or not destination.is_file() or not destination.stat().st_size:
        raise SuiError("MEDIA_FAILED")


async def _frame(video: Path, stamp: int, dest: Path, *, tile: bool) -> None:
    # Keep frames from the preceding keyframe (negative PTS after -ss). At output
    # time zero the fps filter picks the last frame already visible, even if a
    # slide holds for several seconds. Never buffer or reverse the entire GOP.
    vf = f"fps=1:start_time=0:round=up:eof_action=pass,{_scale(960 if tile else 1920)}"
    await _run(
        [
            "-noaccurate_seek",
            *_input(video, stamp),
            "-map",
            "0:v:0",
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-pix_fmt",
            "yuvj444p",
        ],
        dest,
    )


def _clock(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def make_sheet(frames: list[Path], marks: list[int], dest: Path) -> None:
    with Image.open(frames[0]) as first:
        w, h = first.size
    cols = min(3, len(frames)) if len(frames) != 4 else 2
    rows = (len(frames) + cols - 1) // cols
    scale = min(480 / w, 516 / h)
    width, height = max(256, round(scale * w)), max(128, round(scale * h))
    gap, footer = 8, 42
    cell = height + footer
    sheet = Image.new("RGB", (cols * (width + gap) + gap, rows * (cell + gap) + gap), "#0f131a")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=21)
    for i, (frame, ms) in enumerate(zip(frames, marks, strict=True)):
        x = gap + (i % cols) * (width + gap)
        y = gap + (i // cols) * (cell + gap)
        with Image.open(frame) as im:
            tile = ImageOps.contain(im, (width, height), Image.Resampling.LANCZOS)
            sheet.paste(tile, (x + (width - tile.width) // 2, y + (height - tile.height) // 2))
        bottom = y + height
        draw.rectangle((x, bottom, x + width - 1, bottom + footer - 1), fill="#202731")
        draw.text((x + 14, bottom + 20), f"{i + 1:02d}", font=font, fill="#78d9dc", anchor="lm")
        draw.text((x + width - 14, bottom + 20), _clock(ms), font=font, fill="#fafbfc", anchor="rm")
    sheet.save(dest, "JPEG", quality=91, subsampling=0)


async def _encode(
    streams: dict, stage: Path, mode: str, marks: list[int], start: int, end: int
) -> list[Path]:
    if mode in _FRAME_MODES:
        video = _track(streams, "video")
        paths = []
        for index, ms in enumerate(marks, 1):
            path = stage / f"frame-{index:02d}-{ms}ms.jpg"
            await _frame(video, ms, path, tile=mode == "storyboard")
            paths.append(path)
        if mode == "frames":
            return paths
        dest = stage / "storyboard.jpg"
        make_sheet(paths, marks, dest)
        return [dest]

    audio = _input(_track(streams, "audio"), start)
    duration = ["-t", f"{(end - start) / 1000:.3f}"]
    if mode == "audio":
        dest = stage / "audio.wav"
        await _run(
            [*audio, *duration, "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"],
            dest,
        )
    else:
        dest = stage / "clip.mp4"
        video = _input(_track(streams, "video"), start)
        await _run(
            [
                *video,
                *audio,
                *duration,
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-vf",
                _scale(1920),
                "-c:v",
                "libx264",
                "-threads",
                "4",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-crf",
                "21",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-movflags",
                "+faststart",
            ],
            dest,
        )
    return [dest]


async def render(
    streams: dict,
    output: Path,
    *,
    mode: str,
    timestamps_ms: list[int],
    start_ms: int,
    end_ms: int,
) -> dict:
    """Publish completed results only, into a caller-owned exclusive directory."""
    diagnostics.stage("ffmpeg")
    _validate(mode, timestamps_ms, start_ms, end_ms)
    published = []
    try:
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            staged = await _encode(streams, Path(tmp), mode, timestamps_ms, start_ms, end_ms)
            for item in staged:
                dest = output / item.name
                if dest.exists() or dest.is_symlink():
                    raise FileExistsError
                item.rename(dest)
                published.append(dest)
    except OSError:
        for path in published:
            path.unlink(missing_ok=True)
        raise SuiError("MEDIA_OUTPUT_ERROR") from None
    return {"paths": published, "timestamps_ms": timestamps_ms}
