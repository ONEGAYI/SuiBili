"""Visual scene selection without relying on OCR availability or media identity."""

from dataclasses import dataclass, replace
from itertools import groupby
from math import sqrt

from PIL import Image, ImageChops, ImageFilter

from suibili.contracts import SuiError

from .vision import Pick, Sample, Selection, supports_scene

_DIFFERENT = [0 if i < 36 else 255 for i in range(256)]


@dataclass(frozen=True)
class _View:
    at: int
    body: Image.Image
    color: Image.Image
    detail: float
    overlay: float
    blank: bool
    footer: bool


def _line_starts(image: Image.Image, light: bool) -> list[int]:
    """Left margins of separated text lines; ignore solid bars and centered captions."""
    ink = image.point(lambda x: 255 if (x < 165 if light else x > 90) else 0)
    pixels = ink.tobytes()
    starts = []
    for offset in range(0, len(pixels), ink.width):
        row = pixels[offset : offset + 72]
        x = row.find(b"\xff")
        text = 2 <= x <= 40 and row.count(255) >= 6 and b"\xff" * 18 not in row
        starts.append(x if text else 0)
    lines = []
    for occupied, group in groupby(starts, key=bool):
        if occupied:
            line = list(group)
            if 3 <= len(line) <= 18:
                lines.append(min(line))
    return lines


def _continues_page(body: Image.Image, band: Image.Image, hist: list[int]) -> bool:
    # Only opt a footer into scene identity when it continues a repeated margin
    # on a predominantly light/dark page. Otherwise narration remains masked.
    majority = body.width * body.height * 0.65
    light = sum(hist[205:]) > majority
    if not light and sum(hist[:51]) <= majority:
        return False
    # An opaque subtitle banner reverses foreground and background.
    lower = band.histogram()
    background = sum(lower[205:]) if light else sum(lower[:51])
    if background < band.width * band.height * 0.6:
        return False
    bottom = _line_starts(band, light)
    if not bottom:
        return False
    margins = _line_starts(body.crop((0, 13, body.width, body.height)), light)
    return any(sum(abs(x - left) <= 4 for left in margins) >= 2 for x in bottom)


def _view(sample: Sample) -> _View:
    image = sample.image
    w, h = image.size
    # Inspect the subtitle band separately. Mask corner bugs but retain headings.
    core = image.crop((0, 0, w, max(1, round(h * 0.8))))
    body = core.resize((224, 126), Image.Resampling.BILINEAR).convert("RGB")
    for x in (0, 190):
        body.paste((128, 128, 128), (x, 0, x + 34, 13))
    color = body.resize((32, 18), Image.Resampling.BOX)
    gray = body.convert("L")
    edges = gray.filter(ImageFilter.FIND_EDGES).crop((1, 1, 223, 125))
    detail = sum(edges.histogram()[54:]) / (222 * 124)
    hist = gray.histogram()
    # The two neutral corner masks are not ink: even a short formula on an
    # otherwise white page must survive the black/white transition filter.
    pixels = gray.width * gray.height - 2 * 34 * 13
    blank = max(sum(hist[:11]), sum(hist[245:])) > 0.998 * pixels
    band = image.crop((0, round(h * 0.8), w, h)).resize((224, 32)).convert("L")
    overlay = sum(band.filter(ImageFilter.FIND_EDGES).crop((1, 1, 223, 31)).histogram()[54:]) / (
        222 * 30
    )
    footer = not blank and _continues_page(gray, band, hist)
    return _View(sample.at_ms, gray, color, detail, overlay, blank, footer)


def _layout_change(a: _View, b: _View) -> float:
    hist = ImageChops.difference(a.color, b.color).histogram()
    return sum((i % 256) * n for i, n in enumerate(hist)) / (32 * 18 * 3)


def _same(a: _View, b: _View) -> bool:
    # The coarse color test rejects most moving shots cheaply. Sparse yet coherent
    # edits (e.g. one new line of code) need a second, finer test than mean error.
    if a.blank != b.blank or a.footer != b.footer or _layout_change(a, b) > 6:
        return False
    changed = ImageChops.difference(a.body, b.body).point(_DIFFERENT)
    tiles = changed.resize((32, 18), Image.Resampling.BOX)
    return sum(tiles.histogram()[42:]) < 6


def _group_motion(runs: list[list[_View]]) -> list[tuple[list[_View], bool]]:
    """Join a sequence of short-lived changes over one coherent backdrop.

    Never join two settled views or treat a single bullet reveal as motion.
    Compare both the first and previous layout to avoid drifting over a cut.
    """
    groups = []
    i = 0
    while i < len(runs):
        j = i + 1
        if len(runs[i]) < 3 and not runs[i][0].blank:
            while j < len(runs) and len(runs[j]) < 3 and not runs[j][0].blank:
                current = runs[j][0]
                if (
                    _layout_change(runs[i][0], current) > 18
                    or _layout_change(runs[j - 1][-1], current) > 18
                ):
                    break
                j += 1
        if j - i >= 3:
            groups.append(([view for run in runs[i:j] for view in run], True))
        else:
            groups.extend((run, False) for run in runs[i:j])
        i = j
    return groups


@dataclass(frozen=True)
class _Scene:
    view: _View
    pick: Pick
    score: float
    size: int


def _keyword_interval(
    start: int, end: int, spans: list[tuple[int, int]], observed: list[_View] | None
) -> tuple[int, int] | None:
    """Keep the midpoint's scene plus substantial overlaps on either side of cuts."""
    intervals = []
    for lo, hi in spans:
        a, b = max(start, lo), min(end, hi)
        if not supports_scene(start, end, lo, hi):
            continue
        if observed is None or any(a <= v.at < b for v in observed):
            intervals.append((a, b))
    return max(intervals, key=lambda span: span[1] - span[0], default=None)


def _representative(
    run: list[_View],
    start: int,
    end: int,
    peaks: list[int],
    hits: list[int],
    motion: bool,
    spans: list[tuple[int, int]] | None,
    allow_unsampled: bool,
) -> _Scene:
    interval = _keyword_interval(start, end, spans or [], None if allow_unsampled else run)
    cue = [] if spans else [v for v in hits if start <= v < end]
    if interval:
        cue = [(interval[0] + interval[1]) // 2]
    crowd = [v for v in peaks if start <= v < end]
    center = (start + end) // 2
    target = min(cue or crowd or [center], key=lambda v: abs(v - center))
    # Within a stable shot choose a crisp interior sample. Anchors are mapped
    # to the nearest sample of this shot, never to a neighboring cut.
    best = max(v.detail for v in run)
    if cue or crowd:
        eligible = (
            run if interval is None else [v for v in run if interval[0] <= v.at < interval[1]]
        )
        view = min(eligible or run, key=lambda v: (abs(v.at - target), -v.detail))
    else:
        good = [v for v in run if v.detail >= best * 0.85]
        if len(run) >= 3 and not motion:
            # Clear gaps in narration are often the only unobscured view of the last line.
            floor = min(v.overlay for v in good)
            good = [v for v in good if v.overlay <= floor + 0.012]
        view = min(good, key=lambda v: abs(v.at - target))
    reasons = ["scene"]
    if motion:
        reasons.append("motion")
    elif len(run) > 1:
        reasons.append("stable")
    if not cue and not crowd:
        reasons.append("coverage")
    if cue:
        reasons.append("keyword")
    if crowd:
        reasons.append("danmaku")
    # Bound duration and edge rewards: a long static page should not monopolize
    # the board. Each bonus is lower than the next signal's priority.
    weight = min(1, view.detail / 0.085) + min(1, sqrt((end - start) / 2400))
    weight += 5 * bool(crowd) + 12 * bool(cue)
    if interval and not motion and len(run) >= 2 and view.detail >= 0.025:
        # A stable, detailed page offers stronger visual evidence than motion
        # or a danmaku peak that merely happens to straddle the same cue.
        weight += 8
    # Very short cues may lie entirely between samples. Request the exact
    # in-scene midpoint from the renderer rather than a frame outside the cue.
    stamp = target if interval and not (interval[0] <= view.at < interval[1]) else view.at
    return _Scene(view, Pick(stamp, start, end, tuple(reasons)), weight, len(run))


def select(
    samples: list[Sample],
    *,
    start_ms: int,
    end_ms: int,
    count: int,
    peaks: list[int],
    hits: list[int],
    hit_spans: list[tuple[int, int]] | None = None,
    allow_unsampled: bool = True,
) -> Selection:
    """Return distinct views. After cue probes, require observed hits via allow_unsampled=False."""
    if type(count) is not int or not 1 <= count <= 12 or not 0 <= start_ms < end_ms:
        raise SuiError("INVALID_REQUEST")
    if not samples:
        raise SuiError("MEDIA_UNAVAILABLE")
    views: list[_View] = []
    previous = start_ms - 1
    for sample in samples:
        if not previous < sample.at_ms < end_ms:
            raise SuiError("INVALID_REQUEST")
        previous = sample.at_ms
        views.append(_view(sample))
    runs: list[list[_View]] = []
    for i, view in enumerate(views):
        # A single aligned flash is not enough evidence of a new line.
        if (
            view.footer
            and (not i or not views[i - 1].footer)
            and (i + 1 == len(views) or not views[i + 1].footer)
        ):
            view = replace(view, footer=False)
        # Compare against the first view to avoid chaining slow fades into a hold.
        if not runs or not _same(runs[-1][0], view):
            runs.append([])
        runs[-1].append(view)

    n = len(samples)
    held = sum(len(run) for run in runs if len(run) >= 3)
    detailed = sum(v.detail >= 0.025 for run in runs for v in run)
    if held >= 0.6 * n and detailed >= 0.4 * n:
        strategy = "slides"
    elif held >= 0.4 * n:
        strategy = "mixed"
    else:
        strategy = "motion"

    scenes = []
    grouped = _group_motion(runs) if strategy != "motion" else [(run, False) for run in runs]
    for i, (run, motion) in enumerate(grouped):
        start = run[0].at if i else start_ms
        end = grouped[i + 1][0][0].at if i + 1 < len(grouped) else end_ms
        scenes.append(
            _representative(run, start, end, peaks, hits, motion, hit_spans, allow_unsampled)
        )

    visible = [s for s in scenes if not s.view.blank] or scenes
    # On lecture-like footage reject isolated transition samples when settled
    # alternatives exist. On rapid cuts retain the shots for temporal coverage.
    candidates = [s for s in visible if s.size > 1 or held < 0.6 * n or "keyword" in s.pick.reasons]
    candidates = candidates or visible
    transitions = n - sum(s.size for s in candidates)
    movement = sum(s.size - 1 for s in candidates if "motion" in s.pick.reasons)
    filtered = transitions + movement
    chosen: list[_Scene] = []
    while candidates and len(chosen) < count:

        def priority(scene: _Scene) -> float:
            t = scene.pick.at_ms
            nearest = min((abs(t - s.pick.at_ms) for s in chosen), default=0)
            coverage = min(1.0, nearest * count / (end_ms - start_ms))
            return scene.score + 3 * coverage

        best = max(candidates, key=priority)
        chosen.append(best)
        # Perceptual dedup also handles a return to an earlier page (A/B/A).
        # Its disjoint time intervals must never be spliced into one OCR window.
        candidates = [s for s in candidates if s is not best and not _same(s.view, best.view)]
    picks = sorted((s.pick for s in chosen), key=lambda p: p.at_ms)
    return Selection(
        picks,
        strategy,
        {
            "samples": n,
            "scenes": len(scenes),
            "filtered": filtered,
            "motion_collapsed": movement,
            "transitions": transitions,
            "duplicates": n - filtered - len(picks) - len(candidates),
            "budget_dropped": len(candidates),
            "selected": len(picks),
        },
    )
