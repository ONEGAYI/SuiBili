"""Millisecond timeline; cursors address the filtered stream, not the raw file."""

import json
import math
import re
from dataclasses import dataclass
from hashlib import blake2s

from suibili.contracts import SuiError

LANGUAGE = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,3}")
_CURSOR = re.compile(r"read:1:([0-9a-f]{24}):([1-9][0-9]{0,8})")


def _ms(value: object) -> int | None:
    if type(value) not in (float, int) or not 0 <= value <= 10**9 or not math.isfinite(value):
        return None
    return round(value * 1000)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _entries(raw: object):
    if isinstance(raw, list):
        yield from (item for item in raw if isinstance(item, dict))


def intervals(raw: object, *, chapters: bool = False) -> list[dict]:
    """Ignore individual broken rows; a wholly broken track is NOT an empty video."""
    items = []
    for entry in _entries(raw):
        start, end = _ms(entry.get("from")), _ms(entry.get("to"))
        text = _text(entry.get("content"))
        if start is not None and end is not None and end > start and text:
            items.append({"start_ms": start, "end_ms": end, "title" if chapters else "text": text})
    return sorted(items, key=lambda x: x["start_ms"])


def summary(data: dict) -> dict | None:
    code = data.get("code")
    model = data.get("model_result")
    if type(code) is not int or code != 0 or not isinstance(model, dict):
        return None
    text = _text(model.get("summary"))
    outline = []
    for section in _entries(model.get("outline")):
        title, start = _text(section.get("title")), _ms(section.get("timestamp"))
        if not title or start is None:
            continue
        points = []
        for part in _entries(section.get("part_outline")):
            content, at = _text(part.get("content")), _ms(part.get("timestamp"))
            if content and at is not None:
                points.append({"start_ms": at, "text": content})
        outline.append({"start_ms": start, "title": title, "points": points})
    if text or outline:
        return {"source": "platform_ai", "text": text, "outline": outline}
    return None


@dataclass(frozen=True)
class Selection:
    mode: str
    lang: str | None
    query: str | None
    at_ms: int | None
    window_ms: int
    cursor: str | None
    limit: int

    def __post_init__(self):
        if (
            self.mode not in ("overview", "page")
            or type(self.limit) is not int
            or not 1 <= self.limit <= 100
            or type(self.window_ms) is not int
            or not 0 <= self.window_ms <= 10**12
            or self.at_ms is not None
            and (type(self.at_ms) is not int or not 0 <= self.at_ms <= 10**12)
            or self.lang is not None
            and (not isinstance(self.lang, str) or not LANGUAGE.fullmatch(self.lang))
            or self.query is not None
            and (not isinstance(self.query, str) or not self.query.strip() or len(self.query) > 256)
        ):
            raise SuiError("INVALID_REQUEST")
        if self.cursor is not None and (
            self.sample or not isinstance(self.cursor, str) or not _CURSOR.fullmatch(self.cursor)
        ):
            raise SuiError("INVALID_CURSOR")

    @property
    def sample(self) -> bool:
        return self.mode == "overview" and self.query is None and self.at_ms is None

    def _matches(self, row: dict) -> bool:
        if self.at_ms is not None and not (
            row["end_ms"] > self.at_ms - self.window_ms
            and row["start_ms"] <= self.at_ms + self.window_ms
        ):
            return False
        return self.query is None or self.query.strip().casefold() in row["text"].casefold()

    def filter(self, rows: list[dict]) -> list[dict]:
        if self.at_ms is None and self.query is None:
            return rows
        return [row for row in rows if self._matches(row)]

    def page(self, selected: list[dict], meta: dict, language: str) -> dict:
        total = len(selected)
        if self.sample:
            count = min(total, self.limit)
            items = [selected[round(i * (total - 1) / max(1, count - 1))] for i in range(count)]
            return {"items": items, "total": total, "next_cursor": None}

        # Bind the offset to the part, track and filters without echoing private queries.
        # Limit can change between pages. The cursor does not grant access to a track.
        scope = (
            meta["bvid"],
            meta["cid"],
            meta["page"],
            language,
            self.query,
            self.at_ms,
            self.window_ms,
        )
        tag = blake2s(json.dumps(scope).encode(), digest_size=12).hexdigest()
        start = 0
        if self.cursor:
            _, _, previous, number = self.cursor.split(":")
            start = int(number)
            if previous != tag or start >= total:
                raise SuiError("INVALID_CURSOR")
        stop = start + self.limit
        return {
            "items": selected[start:stop],
            "total": total,
            "next_cursor": f"read:1:{tag}:{stop}" if stop < total else None,
        }
