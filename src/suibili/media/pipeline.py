"""Bind one validated part to a bounded local render, or to a pluggable ASR."""

import tempfile
from pathlib import Path
from uuid import uuid4

from suibili import asr, diagnostics, reading
from suibili.contracts import SuiError
from suibili.network import Api
from suibili.network.media import fetch_streams

from . import check_resolver
from .render import render

_LIMITS = {"audio": 600_000, "clip": 120_000}


def _window(detail: dict, mode: str, start: int, duration: int | None) -> int:
    length = detail["duration_sec"] * 1000
    if type(start) is not int or not 0 <= start < length:
        raise SuiError("INVALID_REQUEST")
    if duration is None:
        duration = {"clip": 30_000, "audio": 60_000}.get(mode, length - start)
    if type(duration) is not int or duration <= 0 or duration > _LIMITS.get(mode, 2**63 - 1):
        raise SuiError("INVALID_REQUEST")
    return min(length, start + duration)


def _marks(mode: str, start: int, end: int, marks: list[int] | None, count: int) -> list[int]:
    if mode in _LIMITS:
        if marks is not None:
            raise SuiError("INVALID_REQUEST")
        return []
    if marks is None:
        if type(count) is not int or not 1 <= count <= 12:
            raise SuiError("INVALID_REQUEST")
        count = min(count, end - start)
        return [start + (2 * i + 1) * (end - start) // (2 * count) for i in range(count)]
    if not (1 <= len(marks) <= 12) or any(
        type(t) is not int or not start <= t < end for t in marks
    ):
        raise SuiError("INVALID_REQUEST")
    return marks


def _identity(info: dict) -> dict:
    return {k: info[k] for k in ("bvid", "cid", "page")}


def absolute_cues(transcript: asr.Transcript, start_ms: int, end_ms: int) -> list[dict]:
    """Offset a local transcription once, clipping only at the right edge."""
    return [
        {
            "start_ms": start_ms + seg.start_ms,
            "end_ms": min(end_ms, start_ms + seg.end_ms),
            "text": seg.text,
        }
        for seg in transcript.segments
        if start_ms + seg.start_ms < end_ms
    ]


async def _produce(
    api: Api,
    info: dict,
    scratch: Path,
    *,
    mode: str,
    marks: list[int],
    start: int,
    end: int,
    resolver: str,
) -> dict:
    check_resolver(resolver, account=api.authenticated)
    source, output = scratch / "tracks", scratch / "rendered"
    source.mkdir()
    output.mkdir()
    streams = await fetch_streams(
        api,
        info,
        source,
        video=mode != "audio",
        audio=mode in _LIMITS,
        resolver=resolver,
        start_ms=min(marks) if marks else start,
        end_ms=min(end, max(marks) + 1) if marks else end,
        timestamps_ms=marks or None,
    )
    diagnostics.stage("ffmpeg")
    result = await render(
        streams, output, mode=mode, timestamps_ms=marks, start_ms=start, end_ms=end
    )
    paths = result["paths"]
    if not paths or any(
        path.parent != output or path.is_symlink() or not path.is_file() for path in paths
    ):
        raise SuiError("MEDIA_OUTPUT_ERROR")
    return {
        **_identity(info),
        "mode": mode,
        "start_ms": start,
        "end_ms": end,
        "timestamps_ms": result["timestamps_ms"],
        "paths": paths,
        "bytes_received": streams["bytes_received"],
    }


async def capture(
    api: Api,
    url: str,
    root: Path,
    *,
    mode: str = "storyboard",
    start_ms: int = 0,
    duration_ms: int | None = None,
    timestamps_ms: list[int] | None = None,
    count: int = 6,
    resolver: str = "native",
) -> dict:
    if mode not in ("frames", "storyboard", "audio", "clip"):
        raise SuiError("INVALID_REQUEST")
    info = await api.detail(url)
    end = _window(info, mode, start_ms, duration_ms)
    marks = _marks(mode, start_ms, end, timestamps_ms, count)
    base = root / "media"
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base, prefix=".job-") as raw:
            job = Path(raw)
            data = await _produce(
                api, info, job, mode=mode, marks=marks, start=start_ms, end=end, resolver=resolver
            )
            # The output group becomes visible only after all tracks finish successfully.
            final = base / uuid4().hex
            (job / "rendered").rename(final)
            data["paths"] = [str(final / p.name) for p in data["paths"]]
            return data
    except OSError:
        raise SuiError("MEDIA_OUTPUT_ERROR") from None


async def recognize(
    api: Api,
    url: str,
    root: Path,
    config: asr.AsrConfig,
    *,
    start_ms: int = 0,
    duration_ms: int = 60_000,
    force: bool = False,
    resolver: str = "native",
) -> dict:
    if not config.active:
        raise SuiError("asr_disabled")
    if force:
        config = config.model_copy(update={"trigger": "always"})
    check = None
    if config.trigger == "when_no_subtitles":
        check = await reading.extract(api, url, mode="page", limit=1)
        if check["subtitle_status"] != "none":
            return {
                **_identity(check),
                "skipped": True,
                "subtitle_status": check["subtitle_status"],
            }
        url = check.get("url", url)
    backends = asr.build_backends(config)
    if config.preferred not in backends:
        raise SuiError("asr_backend_missing")
    info = await api.detail(url)
    if check and _identity(info) != _identity(check):
        raise SuiError("BAD_RESPONSE")
    end = _window(info, "audio", start_ms, duration_ms)
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".recognize-") as raw:
            audio = await _produce(
                api,
                info,
                Path(raw),
                mode="audio",
                marks=[],
                start=start_ms,
                end=end,
                resolver=resolver,
            )
            diagnostics.stage("asr")
            transcript = await asr.transcribe(
                config, audio["paths"][0], backends, has_subtitles=False if check else None
            )
    except OSError:
        raise SuiError("MEDIA_OUTPUT_ERROR") from None
    if transcript is None:
        raise SuiError("asr_disabled")
    return {
        **_identity(info),
        "skipped": False,
        "source": transcript.source,
        "language": transcript.language,
        "provider": transcript.provider,
        "timeline_version": 1,
        "start_ms": start_ms,
        "end_ms": end,
        "bytes_received": audio["bytes_received"],
        "items": absolute_cues(transcript, start_ms, end),
    }
