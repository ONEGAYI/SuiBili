"""Tests for danmaku XML parsing and peak-anchor detection."""

from __future__ import annotations

from agy_bili.peaks import detect_danmaku_peaks, parse_danmaku_xml


def test_parse_danmaku_xml_sorts_chronologically() -> None:
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <i>
      <d p="120.5,1,25,16777215,1700000000,0,abc,1">later</d>
      <d p="15.2,1,25,16777215,1700000000,0,def,2">earlier</d>
      <d p="bad,1,25">ignored</d>
    </i>
    """
    entries = parse_danmaku_xml(xml)
    assert entries == [(15.2, "earlier"), (120.5, "later")]


def test_detect_danmaku_peaks_prefers_dense_and_signal_buckets_with_spacing() -> None:
    entries: list[tuple[float, str]] = []
    # Cluster 1 at ~65s: high density + study keywords
    for i in range(12):
        entries.append((60.0 + i * 0.6, "这里截图记笔记重点！" if i % 2 == 0 else "太强了"))
    # Cluster 2 at ~245s: moderate density
    for i in range(8):
        entries.append((240.0 + i * 0.7, "总结PPT很清晰" if i < 3 else "666"))
    # Cluster 3 at ~420s: medium density
    for i in range(6):
        entries.append((418.0 + i * 0.5, "名场面高能"))

    peaks = detect_danmaku_peaks(entries, duration_sec=600.0, count=6)
    assert len(peaks) == 6
    # Output must be strictly sorted chronologically
    secs = [p["seconds"] for p in peaks]
    assert secs == sorted(secs)
    # Top ranked peak must be Cluster 1 around 60-68s
    rank1 = next(p for p in peaks if p["rank"] == 1)
    assert 60.0 <= rank1["seconds"] <= 68.0
    assert rank1["source"] == "danmaku_peak"
    assert rank1["danmaku_count"] == 12
    assert any("截图" in s for s in rank1["sample_danmaku"])
    # Sparse remaining slots filled cleanly with fallbacks
    assert any(p["source"] == "fallback" for p in peaks)


def test_detect_danmaku_peaks_empty_falls_back_evenly() -> None:
    peaks = detect_danmaku_peaks([], duration_sec=300.0, count=4)
    assert len(peaks) == 4
    assert all(p["source"] == "fallback" for p in peaks)
    assert peaks[0]["seconds"] < peaks[-1]["seconds"]
