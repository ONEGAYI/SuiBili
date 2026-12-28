"""Danmaku density curve & peak-anchor detection for smart storyboard keyframes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from agy_bili.url_utils import format_timestamp

SIGNAL_KEYWORDS: tuple[str, ...] = (
    "高能",
    "截图",
    "记笔记",
    "笔记",
    "收藏",
    "重点",
    "总结",
    "精华",
    "神了",
    "抄作业",
    "代码",
    "公式",
    "ppt",
    "干货",
    "名场面",
    "关键",
    "太强",
    "学到了",
    "保存",
    "暂停",
    "核心",
    "神作",
)


def parse_danmaku_xml(xml_bytes: bytes) -> list[tuple[float, str]]:
    """Parse Bilibili comment XML into chronologically sorted (seconds, text) tuples."""
    if not xml_bytes:
        return []
    root = ET.fromstring(xml_bytes)
    entries: list[tuple[float, str]] = []
    for elem in root.findall("d"):
        p_attr = elem.attrib.get("p", "")
        text = (elem.text or "").strip()
        if not text or not p_attr:
            continue
        try:
            sec = float(p_attr.split(",", 1)[0])
        except ValueError:
            continue
        if sec >= 0:
            entries.append((sec, text))
    entries.sort(key=lambda x: x[0])
    return entries


def _is_signal_danmaku(text: str) -> bool:
    low = text.lower()
    return any(kw in low for kw in SIGNAL_KEYWORDS)


def _pick_samples(items: list[tuple[float, str]], limit: int = 3) -> list[str]:
    """Select up to `limit` short representative danmaku lines, preferring signal keywords."""
    seen: set[str] = set()
    prioritized = sorted(items, key=lambda pair: (0 if _is_signal_danmaku(pair[1]) else 1, len(pair[1])))
    samples: list[str] = []
    for _, raw in prioritized:
        cleaned = raw.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        samples.append(cleaned[:48])
        if len(samples) >= limit:
            break
    return samples


def detect_danmaku_peaks(
    entries: list[tuple[float, str]],
    duration_sec: float,
    *,
    count: int = 6,
    bucket_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """Detect `count` well-spaced high-energy moments from a video's danmaku timeline.

    Combines raw danmaku density with light weighting for study/highlight keywords
    (e.g. 截图 / 记笔记 / 总结 / 高能 / PPT) and enforces minimum temporal spacing so
    selected frames cover distinct highlights across the video. Falls back cleanly to
    evenly spaced timestamps when danmaku are sparse.
    """
    tile_count = max(2, min(int(count), 9))
    total_dur = max(2.0, float(duration_sec or 60.0))
    bucket_w = max(3.0, min(float(bucket_sec), max(4.0, total_dur / 6.0)))

    margin = 2.0 if total_dur > 24.0 else 0.5
    safe_start = margin
    safe_end = max(safe_start + 0.5, total_dur - margin)

    buckets: dict[int, list[tuple[float, str]]] = {}
    for sec, text in entries:
        if sec < safe_start or sec > safe_end:
            continue
        idx = int(sec // bucket_w)
        buckets.setdefault(idx, []).append((sec, text))

    candidates: list[dict[str, Any]] = []
    for items in buckets.values():
        dm_count = len(items)
        kw_hits = sum(1 for _, txt in items if _is_signal_danmaku(txt))
        score = round(dm_count + 0.65 * kw_hits, 2)
        times = sorted(s for s, _ in items)
        rep_sec = round(min(safe_end, max(safe_start, times[len(times) // 2])), 2)
        candidates.append(
            {
                "seconds": rep_sec,
                "time": format_timestamp(rep_sec),
                "danmaku_count": dm_count,
                "keyword_hits": kw_hits,
                "score": score,
                "source": "danmaku_peak",
                "sample_danmaku": _pick_samples(items, limit=3),
            }
        )

    candidates.sort(key=lambda c: (-c["score"], -c["danmaku_count"], c["seconds"]))

    min_gap = max(8.0, total_dur / (tile_count * 2.2)) if total_dur > 30.0 else max(2.0, total_dur / (tile_count * 1.8))
    selected: list[dict[str, Any]] = []

    for cand in candidates:
        if len(selected) >= tile_count:
            break
        if all(abs(cand["seconds"] - prev["seconds"]) >= min_gap for prev in selected):
            selected.append(cand)

    # Relax spacing slightly if we still have strong unused danmaku buckets
    if len(selected) < tile_count and candidates:
        relaxed_gap = min_gap * 0.5
        for cand in candidates:
            if len(selected) >= tile_count:
                break
            if cand in selected:
                continue
            if all(abs(cand["seconds"] - prev["seconds"]) >= relaxed_gap for prev in selected):
                selected.append(cand)

    # Fill any remaining slots (sparse/new videos) with evenly spaced anchors
    if len(selected) < tile_count:
        step = (safe_end - safe_start) / float(tile_count - 1) if tile_count > 1 else 0.0
        for i in range(tile_count):
            if len(selected) >= tile_count:
                break
            anchor = round(safe_start + i * step, 2)
            if all(abs(anchor - prev["seconds"]) >= max(2.0, min_gap * 0.35) for prev in selected):
                selected.append(
                    {
                        "seconds": anchor,
                        "time": format_timestamp(anchor),
                        "danmaku_count": 0,
                        "keyword_hits": 0,
                        "score": 0.0,
                        "source": "fallback",
                        "sample_danmaku": [],
                    }
                )

    # Assign intensity rank (1 = hottest peak) before sorting chronologically for display
    ranked = sorted(selected, key=lambda c: (-c["score"], -c["danmaku_count"], c["seconds"]))
    for rank_idx, item in enumerate(ranked, 1):
        item["rank"] = rank_idx

    selected.sort(key=lambda c: c["seconds"])
    return selected
