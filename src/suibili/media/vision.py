"""Shared in-memory contracts. All media times are absolute integer milliseconds."""

from dataclasses import dataclass, field

from PIL import Image


def supports_scene(start: int, end: int, lo: int, hi: int) -> bool:
    """A cue belongs to its midpoint's scene or one with substantial overlap."""
    overlap = min(end, hi) - max(start, lo)
    return overlap > 0 and (
        start <= (lo + hi) // 2 < end or overlap >= max(200, min(800, (hi - lo) / 4))
    )


@dataclass(frozen=True)
class Sample:
    at_ms: int
    image: Image.Image = field(repr=False)


@dataclass(frozen=True)
class Pick:
    at_ms: int
    start_ms: int
    end_ms: int
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Selection:
    picks: list[Pick]
    strategy: str
    stats: dict[str, int]


@dataclass(frozen=True)
class OcrLine:
    text: str
    box: tuple[float, float, float, float]  # x0, y0, x1, y1; normalized to [0, 1]


@dataclass(frozen=True)
class OcrPage:
    status: str  # ok | empty | unavailable | failed
    lines: list[OcrLine]
