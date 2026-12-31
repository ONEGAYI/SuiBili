"""In-memory directory pagination and video presentation data for local review."""

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from time import time

from .cover_links import cover_url
from .favorite_access import Scope, generation

FRESH_SECONDS = 30 * 60


@dataclass
class Directory:
    """One traversal, matched only after the caller validates its sealed cursor."""

    cursor: str | None = None
    started: float = field(default_factory=time)
    rows: list[dict] = field(default_factory=list)


def projection(row):
    bv = row.get("bvid") or row.get("bv_id")
    aid = row.get("id")
    owner = row.get("upper") or row.get("owner") or {}
    if (
        type(aid) is not int
        or not 0 < aid < 2**63
        or not isinstance(bv, str)
        or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bv)
        or type(row.get("type")) is not int
        or row.get("type") != 2
        or not isinstance(row.get("title"), str)
        or not row["title"].strip()
        or not isinstance(owner, dict)
        or not isinstance(owner.get("name") or "", str)
    ):
        return None
    return dict(
        bvid=bv,
        id=aid,
        type=2,
        title=row["title"],
        upper={"name": owner.get("name") or ""},
        attr=row["attr"] if type(row.get("attr")) is int else None,
        duration=row["duration"] if type(row.get("duration")) is int else None,
        cover=cover_url(row.get("cover") or row.get("pic")),
    )


class SavedHint(dict):
    """List continuations use the original read time, not the time of delivery."""

    __slots__ = ("fetched",)

    def __init__(self, row, card):
        # Non-videos keep their slot, but cannot become hints for the desk.
        super().__init__(
            projection(row)
            or {
                "bvid": card["bvid"],
                "title": card["title"],
                "id": row["id"] if type(row.get("id")) is int else None,
            }
        )
        self.fetched = time()


class RecentFavorites:
    """One stdio instance. No cookies, membership decisions or raw API responses."""

    def __init__(self):
        self._space = None
        self._generation = None
        self._scope = None
        self._items = OrderedDict()
        self.directory = None

    def clear(self):
        self._space = None
        self._items.clear()
        self.directory = None

    def bind(self, scope: Scope | None = None):
        current = generation()
        if current != self._generation or (scope is not None and self._scope != scope):
            self.clear()
            self._generation = current
            self._scope = scope

    def directory_for(self, cursor):
        self.bind()
        current = self.directory
        if cursor and current and cursor == current.cursor and 0 <= time() - current.started < 60:
            return current
        return Directory()

    def remember(self, space, folder, rows, offset):
        self.bind()
        if space != self._space:
            self._space = space
            self._items.clear()
        now = time()
        for i, row in enumerate(rows):
            bv = row.get("bvid") or row.get("bv_id")
            if not isinstance(bv, str):
                continue
            key = folder, bv
            fetched = row.fetched if isinstance(row, SavedHint) else now
            if key in self._items and self._items[key][0] > fetched:
                continue
            self._items.pop(key, None)
            data = projection(row)
            if not data:
                continue
            data["page"] = (offset + i) // 20 + 1
            self._items[key] = (fetched, data)
            if len(self._items) > 4096:
                self._items.popitem(last=False)

    def select(self, space, changes):
        # Only include the proposed rows, in the existing encrypted inbox. Never
        # accept display metadata from the client or return it in MCP status.
        self.bind()
        if space != self._space:
            return {}
        hints = {}
        now = time()
        for i, c in enumerate(changes):
            entry = self._items.get((c.source, getattr(c, "bvid", None)))
            if entry and 0 <= now - entry[0] < FRESH_SECONDS:
                hints[str(i)] = entry
        return hints
