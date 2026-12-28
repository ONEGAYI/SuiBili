"""One bounded video read for scene analysis, full frames and subtitle evidence."""

import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from suibili import asr, diagnostics, reading
from suibili.contracts import SuiError
from suibili.explore.community import parse_timeline
from suibili.network import Api
from suibili.network.media import fetch_streams

from .evidence import anchors, correlate
from .ocr import recognize
from .pipeline import _identity, _window, absolute_cues
from .render import make_sheet, render
from .scan import scan
from .selection import select
from .vision import OcrPage, Pick, Selection

MAX_INTERVAL = 600_000


def validate(options: dict, query: str | None, terms: list[str] | None) -> None:
    limit = options.get("count", 6)
    start = options.get("start_ms", 0)
    duration = options.get("duration_ms")
    if (
        options.get("timestamps_ms") is not None
        or type(start) is not int
        or start < 0
        or type(limit) is not int
        or not 1 <= limit <= 12
        or duration is not None
        and (type(duration) is not int or not 0 < duration <= MAX_INTERVAL)
        or terms is not None
        and (not isinstance(terms, list) or len(terms) > 8)
    ):
        raise SuiError("INVALID_REQUEST")
    for word in [*([query] if query is not None else []), *(terms or [])]:
        if (
            not isinstance(word, str)
            or not word.strip()
            or len(word) > 64
            or not word.isprintable()
        ):
            raise SuiError("INVALID_REQUEST")


async def _signals(
    api: Api, info: dict, start: int, end: int, *, load_danmaku: bool
) -> tuple[dict, list, list]:
    """Keep optional inputs distinguishable from an empty but successful response."""
    try:
        status, source, cues = await reading.window_cues(api, info, start, end)
    except SuiError as exc:
        if exc.code in {"RATE_LIMITED", "SESSION_EXPIRED", "BAD_RESPONSE"}:
            raise
        status = {"LOGIN_REQUIRED": "login_required", "ACCESS_DENIED": "forbidden"}.get(
            exc.code, "unavailable"
        )
        source, cues = None, []
    signals = {"subtitle_status": status, "subtitle_source": source}
    if not load_danmaku:
        return signals, cues, []
    try:
        rows = parse_timeline(await api.danmaku(info["cid"]), None, 0)
        comments = [row for row in rows if start <= row["at_ms"] < end]
        dm_status = "available" if comments else "empty"
    except SuiError as exc:
        if exc.code in {"RATE_LIMITED", "SESSION_EXPIRED"}:
            raise
        comments, dm_status = [], "unavailable"
    return (
        {
            **signals,
            "danmaku_status": dm_status,
            "danmaku_count": len(comments),
        },
        cues,
        comments,
    )


async def _voice(
    streams: dict, job: Path, config: asr.AsrConfig, backends: dict, start: int, end: int
) -> tuple[list[dict], str]:
    audio = await render(streams, job, mode="audio", timestamps_ms=[], start_ms=start, end_ms=end)
    diagnostics.stage("asr")
    result = await asr.transcribe(config, audio["paths"][0], backends, has_subtitles=False)
    if result is None:
        raise SuiError("asr_disabled")
    return absolute_cues(result, start, end), result.language


@dataclass
class Analysis:
    """Working material stays inside the caller's temporary directory."""

    data: dict
    cues: list[dict]
    language: str | None
    paths: list[Path]
    pages: list[OcrPage]


async def analyze(
    api: Api,
    info: dict,
    job: Path,
    *,
    start_ms: int,
    end: int,
    count: int,
    config: asr.AsrConfig | None,
    query: str | None = None,
    terms: list[str] | None = None,
    resolver: str = "native",
    timestamps_ms: list[int] | None = None,
) -> Analysis:
    """count=0 is text-only. Explicit screenshots use only simultaneous evidence."""
    video = count > 0
    signals, cues, comments = await _signals(
        api, info, start_ms, end, load_danmaku=video and not timestamps_ms
    )
    language = cues[0].get("language") if cues else None
    voice = config is not None and signals["subtitle_status"] == "none"
    data = {"signals": signals, "bytes_received": 0, "frames": []}
    if not video and not voice:
        return Analysis(data, cues, language, [], [])
    if voice:
        if not config.active:
            raise SuiError("asr_disabled")
        backends = asr.build_backends(config)
        if config.preferred not in backends:
            raise SuiError("asr_backend_missing")

    streams = await fetch_streams(
        api,
        info,
        job,
        video=video,
        audio=voice,
        resolver=resolver,
        start_ms=start_ms,
        end_ms=end,
        timestamps_ms=timestamps_ms,
    )
    data["bytes_received"] = streams["bytes_received"]
    if voice:
        cues, language = await _voice(streams, job, config, backends, start_ms, end)
        signals["subtitle_source"] = "asr"
    if not video:
        return Analysis(data, cues, language, [], [])
    if timestamps_ms:
        selection = Selection(
            [Pick(t, t, t + 1, ("explicit",)) for t in timestamps_ms], "explicit", {}
        )
        missing = []
    else:
        peaks, spans = anchors(cues, comments, start_ms=start_ms, end_ms=end, query=query)
        hits = sorted({(lo + hi) // 2 for lo, hi in spans})
        signals.update(cue_count=len(cues), peak_times_ms=peaks, query_hits_ms=hits)
        diagnostics.stage("frame_scan")
        samples = await scan(streams["video"], start_ms=start_ms, end_ms=end, scratch=job)
        diagnostics.stage("frame_select")
        selection_options = dict(
            start_ms=start_ms,
            end_ms=end,
            count=count,
            peaks=peaks,
            hits=hits,
            hit_spans=spans,
        )
        selection = select(samples, **selection_options)
        # A short cue may fall between two samples, even across a real cut.
        # Classify its actual image before deduplication and scene alignment.
        sampled = {s.at_ms for s in samples}
        missing = [p.at_ms for p in selection.picks if p.at_ms not in sampled]
        if missing:
            for t in missing:
                samples.extend(await scan(streams["video"], start_ms=t, end_ms=t + 1, scratch=job))
            samples.sort(key=lambda s: s.at_ms)
            diagnostics.stage("frame_select")
            selection = select(samples, **selection_options, allow_unsampled=False)
        del samples
    marks = [p.at_ms for p in selection.picks]
    if not marks:
        raise SuiError("MEDIA_FAILED")
    output = job / "rendered"
    output.mkdir()
    result = await render(
        streams, output, mode="frames", timestamps_ms=marks, start_ms=start_ms, end_ms=end
    )
    frames = result["paths"]
    diagnostics.stage("ocr")
    pages = await recognize(frames)
    diagnostics.stage("correlate")
    evidence = correlate(selection, pages, cues, terms=terms or [])
    for pick, row, path in zip(selection.picks, evidence, frames, strict=True):
        row["reasons"] = list(pick.reasons)
        row["file"] = path.name
    data.update(
        strategy=selection.strategy,
        stats={**selection.stats, "refinements": len(missing)},
        timestamps_ms=marks,
        frames=evidence,
    )
    return Analysis(data, cues, language, frames, pages)


async def capture(
    api: Api,
    url: str,
    root: Path,
    *,
    mode: str,
    query: str | None,
    terms: list[str],
    config: asr.AsrConfig | None,
    start_ms: int = 0,
    duration_ms: int | None = None,
    count: int = 6,
    resolver: str = "native",
    timestamps_ms: list[int] | None = None,
) -> dict:
    info = await api.detail(url)
    end = _window(info, mode, start_ms, duration_ms if duration_ms is not None else MAX_INTERVAL)
    base = root / "media"
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base, prefix=".smart-") as raw:
            job = Path(raw)
            analysis = await analyze(
                api,
                info,
                job,
                start_ms=start_ms,
                end=end,
                count=count,
                config=config,
                query=query,
                terms=terms,
                resolver=resolver,
            )
            output = job / "rendered"
            sheet = output / "smart.jpg"
            make_sheet(analysis.paths, analysis.data["timestamps_ms"], sheet)
            final = base / uuid4().hex
            output.rename(final)
            return {
                **_identity(info),
                "mode": mode,
                "start_ms": start_ms,
                "end_ms": end,
                "timeline_version": 1,
                "paths": [str(final / p.name) for p in [sheet, *analysis.paths]],
                **analysis.data,
            }
    except OSError:
        raise SuiError("MEDIA_OUTPUT_ERROR") from None
