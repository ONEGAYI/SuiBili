"""Time anchors and literal slide/caption matches; never a transcript correction."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from difflib import SequenceMatcher

from .vision import OcrPage, Pick, Selection, supports_scene

_HAN = r"[\u3400-\u9fff]"
_WORD = r"[a-z0-9_]"
_PHRASE = re.compile(rf"{_HAN}{{3,24}}|[a-z][a-z0-9_]{{2,23}}")
_FILLER = re.compile(
    r"那么|然后|所以|现在|就是|这个|那个|一个|我们|大家|看一下|可以|这里|这里面|方面|部分|"
    r"接下来|同学们|[的了呢啊呀是有在就来看一下会把到也很要都两他它你我]"
)
_STOP = {"the", "and", "for", "this", "from", "that", "with", "are", "you", "can", "have"}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(rf"(?<={_HAN})\s+|\s+(?={_HAN})", "", " ".join(text.split()))


def _pattern(needle: str) -> re.Pattern:
    # A short Latin term such as AI must not match inside TRAIN.
    left = rf"(?<!{_WORD})" if re.fullmatch(_WORD, needle[:1]) else ""
    right = rf"(?!{_WORD})" if re.fullmatch(_WORD, needle[-1:]) else ""
    return re.compile(left + re.escape(needle) + right)


def anchors(
    cues: list[dict],
    danmaku: list[dict],
    *,
    start_ms: int,
    end_ms: int,
    query: str | None,
) -> tuple[list[int], list[tuple[int, int]]]:
    """Retain the visible span of each cue: a sentence may straddle a scene cut."""
    needle = _normalize(query or "")
    hits = set()
    if needle:
        find = _pattern(needle).search
        for cue in cues:
            lo = max(start_ms, cue["start_ms"])
            hi = min(end_ms, cue["end_ms"])
            if lo < hi and find(_normalize(cue["text"])):
                hits.add((lo, hi))

    times = sorted(
        row["at_ms"] for row in danmaku if start_ms <= row["at_ms"] < end_ms and row["text"].strip()
    )
    # Sliding windows avoid splitting a burst on a fixed bucket edge. Pick an actual
    # comment time near its center, then suppress adjacent peaks of the same burst.
    span = end_ms - start_ms
    radius = min(2500, max(500, span // 24))
    candidates = set()
    for t in times:
        lo = bisect_left(times, t - radius)
        hi = bisect_right(times, t + radius)
        density = hi - lo
        if density >= 2 and (span <= 2 * radius or density * span > 2 * radius * len(times)):
            candidates.add((-density, times[(lo + hi) // 2]))
    peaks = []
    for _, t in sorted(candidates):
        if all(abs(t - other) > 2 * radius for other in peaks):
            peaks.append(t)
            if len(peaks) == 12:
                break
    return sorted(peaks), sorted(hits)


@dataclass(frozen=True)
class _Fragment:
    raw: str
    key: str
    location: dict

    def excerpt(self, hit: re.Match) -> dict:
        # Retain original spelling and spacing. For a long OCR line, map the compact
        # match offset back to the original before cutting the snippet.
        text = self.raw
        if len(text) > 64:
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi) // 2
                if len(_normalize(text[:mid])) <= hit.start():
                    lo = mid + 1
                else:
                    hi = mid
            context = min(16, max(0, 64 - len(hit.group())) // 2)
            start = max(0, min(lo - 1 - context, len(text) - 64))
            text = (
                ("…" if start else "")
                + text[start : start + 64]
                + ("…" if start + 64 < len(text) else "")
            )
        return {**self.location, "text": text}


def _context(pick: Pick, cues: list[dict]) -> list[_Fragment]:
    def distance(row: dict) -> int:
        return max(row["start_ms"] - pick.at_ms, pick.at_ms - row["end_ms"] + 1, 0)

    result = []
    for cue in sorted(cues, key=distance):
        start, end = cue["start_ms"], cue["end_ms"]
        at_frame = start <= pick.at_ms < end
        if not at_frame and not supports_scene(pick.start_ms, pick.end_ms, start, end):
            continue
        text = cue["text"]
        result.append(
            _Fragment(
                text,
                _normalize(text),
                {
                    "start_ms": start,
                    "end_ms": end,
                    "at_frame": at_frame,
                },
            )
        )
    return result


_ORDINAL = re.compile(r"^([1-9](?:\s?[0-9]){0,2})\s*([.,。、)])(?![0-9])(?=\s*\S)")


def _continues_list(
    rows: dict[tuple[int, str], tuple[float, float, float]],
    number: int,
    separator: str,
    x: float,
    y: float,
    height: float,
) -> bool:
    """Require two preceding body items in the same column and vertical rhythm."""
    first = rows.get((number - 2, separator))
    prev = rows.get((number - 1, separator))
    if first is None or prev is None:
        return False
    heights = (first[2], prev[2], height)
    pitch = prev[1] - first[1]
    return (
        max(abs(x - first[0]), abs(x - prev[0])) <= 0.025
        and min(heights) >= 0.7 * max(heights)
        and 0.9 * max(heights) <= pitch <= 3 * max(heights)
        and abs(y - prev[1] - pitch) <= 0.25 * pitch
    )


def _regions(page: OcrPage) -> tuple[list[_Fragment], list[_Fragment]]:
    body, overlay = [], []
    if page.status == "ok":
        rows = {}
        for line in sorted(page.lines, key=lambda item: item.box[1]):
            x0, y0, x1, y1 = line.box
            if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                continue
            key = _normalize(line.text)
            if not key:
                continue
            # Exclude the subtitle band unless a numbered column that started above
            # the band visibly continues here. Never promote neighboring captions.
            center = (y0 + y1) / 2
            lower = center >= 0.78
            if match := _ORDINAL.match(key):
                number = int(match[1].replace(" ", ""))
                separator = "." if match[2] == "。" else match[2]
                geometry = (x0, center, y1 - y0)
                if not lower or _continues_list(rows, number, separator, *geometry):
                    rows[number, separator] = geometry
                    lower = False
            (overlay if lower else body).append(_Fragment(line.text, key, {"box": list(line.box)}))
    return body, overlay


def body_text(page: OcrPage) -> list[str]:
    """Only slide content is searchable as independent visual evidence."""
    body, _ = _regions(page)
    return [line.raw for line in body]


def _hits(rows: list[_Fragment], pattern: re.Pattern) -> list[dict]:
    found = []
    for row in rows:
        if match := pattern.search(row.key):
            found.append(row.excerpt(match))
            if len(found) == 2:
                break
    return found


def _reason(subtitle: list, body: list, overlay: list, status: str) -> str:
    if status != "ok":
        return f"ocr_{status}"
    if body and subtitle:
        return "matched_at_frame" if subtitle[0]["at_frame"] else "matched_in_scene"
    if body:
        return "body_only"
    if overlay:
        return "overlay_only"
    if subtitle:
        return "subtitle_only"
    return "unobserved"


def _shared(captions: list[_Fragment], lines: list[_Fragment]) -> set[str]:
    """Find contiguous blocks, never assemble a match across lines or subtitle cues."""
    found = set()
    for visual in dict.fromkeys(row.key for row in lines):
        matcher = SequenceMatcher(None, "", visual)
        for speech in dict.fromkeys(row.key for row in captions):
            matcher.set_seq1(speech)
            for a, _, size in matcher.get_matching_blocks():
                if size < 3:
                    continue
                for phrase in _PHRASE.findall(speech[a : a + size]):
                    if phrase not in _STOP and len(_FILLER.sub("", phrase)) >= 2:
                        found.add(phrase)
    return found


def _evidence(pick: Pick, page: OcrPage, cues: list[dict], terms: list[str]) -> dict:
    captions = _context(pick, cues)
    body, overlay = _regions(page)
    checks = {}
    matches = []
    requested = [(_normalize(term), term) for term in terms if term.strip()]
    keys = dict(requested)
    auto = _shared(captions, body)
    for key in [*keys, *sorted(auto - keys.keys(), key=lambda p: (-len(p), p))]:
        pattern = _pattern(key)
        subtitles = _hits(captions, pattern)
        printed = _hits(body, pattern)
        bottom = _hits(overlay, pattern) if key in keys else []
        reason = _reason(subtitles, printed, bottom, page.status)
        if key in keys:
            checks[key] = {
                "subtitle": subtitles,
                "body": printed,
                "overlay": bottom,
                "reason": reason,
            }
        if subtitles and printed:
            matches.append(
                {
                    "phrase": keys.get(key, key),
                    "subtitle": subtitles[0],
                    "body": printed[0],
                    "reason": reason,
                }
            )
    matches.sort(key=lambda item: not item["subtitle"]["at_frame"])
    if matches:
        reason = matches[0]["reason"]
    elif any(check["reason"] == "overlay_only" for check in checks.values()):
        reason = "overlay_only"
    elif body and captions and page.status == "ok":
        reason = "separate"
    else:
        reason = _reason(captions, body, overlay, page.status)
    return {
        "at_ms": pick.at_ms,
        "start_ms": pick.start_ms,
        "end_ms": pick.end_ms,
        "ocr_status": page.status,
        "matching_text": matches[:3],
        "terms": [{"term": term, **checks[key]} for key, term in requested],
        "reason": reason,
    }


def correlate(
    selection: Selection,
    pages: list[OcrPage],
    cues: list[dict],
    *,
    terms: list[str],
) -> list[dict]:
    """Align per-frame OCR only with subtitles intersecting that continuous scene."""
    if len(pages) != len(selection.picks):
        # A shortened batch cannot prove which image was dropped.
        pages = [OcrPage("unavailable", []) for _ in selection.picks]
    return [
        _evidence(pick, page, cues, terms)
        for pick, page in zip(selection.picks, pages, strict=True)
    ]
