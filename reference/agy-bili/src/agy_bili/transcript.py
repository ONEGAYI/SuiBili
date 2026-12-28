"""Token-smart transcript slicing: cursor paging, overview sampling, time-window & keyword search."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agy_bili.url_utils import format_timestamp


@dataclass(slots=True)
class SubtitleCue:
    start: float
    end: float
    text: str

    def format_line(self) -> str:
        return f"[{format_timestamp(self.start)}] {self.text.strip()}"


def slice_transcript(
    cues: list[SubtitleCue],
    *,
    overview: bool = False,
    cursor: int = 0,
    max_chars: int = 4500,
    at_sec: float | None = None,
    window_sec: float = 30.0,
    query: str | None = None,
    context_cues: int = 2,
    overview_samples: int = 36,
) -> dict[str, Any]:
    """Return a bounded, token-friendly slice of Bilibili subtitle cues."""
    total = len(cues)
    if total == 0:
        return {
            "mode": "empty",
            "total_cues": 0,
            "returned_cues": 0,
            "next_cursor": None,
            "text": "",
        }

    if query and query.strip():
        needle = query.strip().lower()
        hit_indices: set[int] = set()
        match_count = 0
        for idx, cue in enumerate(cues):
            if needle in cue.text.lower():
                match_count += 1
                lo = max(0, idx - context_cues)
                hi = min(total - 1, idx + context_cues)
                for j in range(lo, hi + 1):
                    hit_indices.add(j)

        ordered = sorted(hit_indices)
        lines: list[str] = []
        used_chars = 0
        prev_idx = -2
        for idx in ordered:
            prefix = "...\n" if prev_idx >= 0 and idx > prev_idx + 1 else ""
            line = f"{prefix}{cues[idx].format_line()}"
            if used_chars + len(line) + 1 > max_chars and lines:
                break
            lines.append(line)
            used_chars += len(line) + 1
            prev_idx = idx

        return {
            "mode": "query",
            "query": query.strip(),
            "match_count": match_count,
            "total_cues": total,
            "returned_cues": len(lines),
            "next_cursor": None,
            "text": "\n".join(lines),
        }

    if at_sec is not None:
        lo_t = max(0.0, at_sec - window_sec)
        hi_t = at_sec + window_sec
        selected = [c for c in cues if c.end >= lo_t and c.start <= hi_t]
        lines = [c.format_line() for c in selected]
        return {
            "mode": "time_window",
            "center_time": format_timestamp(at_sec),
            "window_sec": window_sec,
            "total_cues": total,
            "returned_cues": len(selected),
            "next_cursor": None,
            "text": "\n".join(lines),
        }

    if overview:
        if total <= overview_samples:
            chosen = cues
        else:
            step = (total - 1) / float(overview_samples - 1)
            indices = sorted({int(round(i * step)) for i in range(overview_samples)})
            chosen = [cues[i] for i in indices]
        lines = [c.format_line() for c in chosen]
        return {
            "mode": "overview",
            "total_cues": total,
            "returned_cues": len(chosen),
            "next_cursor": None,
            "text": "\n".join(lines),
        }

    start_idx = max(0, min(cursor, total))
    lines = []
    used_chars = 0
    idx = start_idx
    while idx < total:
        line = cues[idx].format_line()
        if used_chars + len(line) + 1 > max_chars and lines:
            break
        lines.append(line)
        used_chars += len(line) + 1
        idx += 1

    next_cursor: int | None = idx if idx < total else None
    return {
        "mode": "paged",
        "start_cue": start_idx,
        "end_cue": idx,
        "total_cues": total,
        "returned_cues": len(lines),
        "next_cursor": next_cursor,
        "text": "\n".join(lines),
    }
