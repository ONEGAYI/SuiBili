"""Flat ISO BMFF sidx references. Intervals are half-open; no file or network I/O."""

import struct
from dataclasses import dataclass


@dataclass(frozen=True)
class Selection:
    index: int
    ranges: list[tuple[int, int]]


def select(
    header: bytes, total: int, start_ms: int, end_ms: int, timestamps_ms: list[int] | None = None
) -> Selection | None:
    """Select an anchor and time window, or require an explicitly bounded full track."""
    pos = 0
    while pos + 8 <= len(header):
        size, name = struct.unpack_from(">I4s", header, pos)
        if size < 8 or pos + size > len(header):
            return None
        if name == b"sidx":
            break
        pos += size
    else:
        return None

    if size < 32:
        return None
    version = header[pos + 8]
    if version not in (0, 1) or size < 32 + 8 * version:
        return None
    timescale = struct.unpack_from(">I", header, pos + 16)[0]
    time, offset, count = struct.unpack_from(">QQ2xH" if version else ">II2xH", header, pos + 20)
    first_ref = pos + 32 + 8 * version
    if not timescale or not count or first_ref + count * 12 != pos + size:
        return None
    current = pos + size + offset
    if current > len(header):
        return None

    # Keep the first fragment to anchor FFmpeg's input -ss at the original time zero.
    # Pre-roll covers the renderer's input seek and codec priming.
    requests = [(mark, mark) for mark in set(timestamps_ms or [])] or [(start_ms, end_ms)]
    windows = [((lo - 500) * timescale, (hi + 250) * timescale) for lo, hi in requests]
    first_time = time
    ranges = []
    for i in range(count):
        length, duration = struct.unpack_from(">II", header, first_ref + i * 12)
        if not 0 < length < 2**31 or not duration or current + length > total:
            return None
        next_time = time + duration
        overlaps = any(time * 1000 < high and next_time * 1000 > low for low, high in windows)
        if i == 0 or overlaps:
            begin = ranges.pop()[0] if ranges and ranges[-1][1] == current else current
            ranges.append((begin, current + length))
        current += length
        time = next_time
    # A flat index describes one contiguous span, not necessarily the whole track.
    # Check unpadded requests in exact integer units: a clip may END at the span
    # boundary, while a frame (lo == hi) must be strictly inside it.
    for lo, hi in requests:
        if not (
            first_time * 1000 <= lo * timescale < time * 1000 and hi * timescale <= time * 1000
        ):
            return None
    return Selection(pos, ranges)
