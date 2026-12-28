"""Bounded, one-pass visual sampling of a staged MP4 on its original timeline."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from suibili import diagnostics
from suibili.contracts import SuiError

from .render import _input, _run, _track
from .vision import Sample

_EDGE = 352
_MAX_FRAMES = 360
_INTERVAL_MS = 400


async def _samples(path: Path, start: int, step: int, count: int) -> list[Sample]:
    """Read FFmpeg's concatenated P6 images individually, not a second full RGB buffer."""
    result = []
    with path.open("rb") as stream:
        for index in range(count):
            header = stream.readline(4)
            if not header and result:
                break  # The last video frame may end before the reported duration.
            if header != b"P6\n":
                raise SuiError("MEDIA_FAILED")
            dimensions = stream.readline(16).split()
            if len(dimensions) != 2 or not all(d.isdigit() for d in dimensions):
                raise SuiError("MEDIA_FAILED")
            width, height = map(int, dimensions)
            if not (0 < width <= _EDGE and 0 < height <= _EDGE) or stream.readline(5) != b"255\n":
                raise SuiError("MEDIA_FAILED")
            size = width * height * 3
            rgb = stream.read(size)
            if len(rgb) != size:
                raise SuiError("MEDIA_FAILED")
            image = Image.frombytes("RGB", (width, height), rgb)
            result.append(Sample(start + index * step, image))
            if index % 12 == 0:
                await asyncio.sleep(0)  # Cooperatively cancel even after decoding finishes.
    return result


async def scan(video: Path, *, start_ms: int, end_ms: int, scratch: Path) -> list[Sample]:
    """Return samples of the frame visible at each instant in [start_ms, end_ms)."""
    if (
        type(start_ms) is not int
        or type(end_ms) is not int
        or start_ms < 0
        or not 0 < end_ms - start_ms <= 600_000
    ):
        raise SuiError("INVALID_REQUEST")
    diagnostics.stage("ffmpeg")
    track = _track({"video": video}, "video")
    span = end_ms - start_ms
    step = max(_INTERVAL_MS, (span + _MAX_FRAMES - 1) // _MAX_FRAMES)
    count = (span + step - 1) // step
    # As in render._frame, retain pre-roll frames and round up so sampling t=0
    # selects the frame displayed immediately before the seek, not the next one.
    # One integer step drives both FFmpeg's clock and the returned millisecond labels.
    filters = (
        f"fps=1000/{step}:start_time=0:round=up:eof_action=pass,"
        f"scale=w='max(1,round({_EDGE}*min(1,dar)))':"
        f"h='max(1,round({_EDGE}*min(1,1/dar)))',setsar=1"
    )
    try:
        with TemporaryDirectory(dir=scratch) as tmp:
            path = Path(tmp) / "frames.ppm"
            await _run(
                [
                    "-noaccurate_seek",
                    *_input(track, start_ms),
                    "-map",
                    "0:v:0",
                    "-vf",
                    filters,
                    "-frames:v",
                    str(count),
                    "-pix_fmt",
                    "rgb24",
                    "-c:v",
                    "ppm",
                    "-f",
                    "image2pipe",
                ],
                path,
            )
            return await _samples(path, start_ms, step, count)
    except OSError:
        raise SuiError("MEDIA_OUTPUT_ERROR") from None
