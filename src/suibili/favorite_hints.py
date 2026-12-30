"""In-memory directory pagination and video presentation data for local review."""

from collections import OrderedDict
from dataclasses import dataclass, field
from time import time

from .cover_links import cover_url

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
        or aid <= 0
        or row.get("type") != 2
        or not isinstance(row.get("title"), str)
        or not row["title"].strip()
        or not isinstance(owner, dict)
    ):
        return None
    return dict(
        bvid=bv,
        id=aid,
        type=2,
        title=row["title"],
        upper={"name": owner.get("name") or ""},
        attr=row.get("attr"),
        duration=row.get("duration"),
        cover=cover_url(row.get("cover") or row.get("pic")),
    )


class RecentFavorites:
    """One stdio instance. No cookies, membership decisions or raw API responses."""

    def __init__(self):
        self._space = None
        self._items = OrderedDict()
        self.directory = None

    def directory_for(self, cursor):
        current = self.directory
        if cursor and current and cursor == current.cursor and 0 <= time() - current.started < 60:
            return current
        return Directory()

    def remember(self, space, folder, rows, offset):
        if space != self._space:
            self._space = space
            self._items.clear()
        now = time()
        for i, row in enumerate(rows):
            bv = row.get("bvid") or row.get("bv_id")
            if not isinstance(bv, str):
                continue
            key = folder, bv
            self._items.pop(key, None)
            data = projection(row)
            if not data:
                continue
            data["page"] = (offset + i) // 20 + 1
            self._items[key] = (now, data)
            if len(self._items) > 4096:
                self._items.popitem(last=False)

    def select(self, space, changes):
        # Only include the proposed rows, in the existing encrypted inbox. Never
        # accept display metadata from the client or return it in MCP status.
        if space != self._space:
            return {}
        hints = {}
        now = time()
        for i, c in enumerate(changes):
            entry = self._items.get((c.source, getattr(c, "bvid", None)))
            if entry and 0 <= now - entry[0] < FRESH_SECONDS:
                hints[str(i)] = entry
        return hints
