"""Merge normalized search pages within one authorized session."""

from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from secrets import token_urlsafe
from weakref import ref

from suibili.contracts import SuiError
from suibili.cover_links import observed

from .pages import require
from .search_types import PERSONAL, Batch, Query

Fetch = Callable[[str, object | None], Awaitable[Batch]]
_MAX_SEARCHES = 8
_FIELDS = (
    "bvid",
    "url",
    "cover_url",
    "title",
    "uploader",
    "views",
    "duration_sec",
    "aid",
    "uploader_id",
    "published_at",
    "category_id",
    "category_name",
    "likes",
    "favorite_count",
    "comment_count",
    "danmaku",
)
_DURATION = {
    "under_10m": (0, 600),
    "10_to_30m": (600, 1800),
    "30_to_60m": (1800, 3600),
    "over_60m": (3600, float("inf")),
}


@dataclass
class _Coverage:
    scanned: int = 0
    matched: int = 0
    unknown_uploader_count: int = 0
    unknown_category_count: int = 0
    unknown_published_count: int = 0
    unknown_duration_count: int = 0
    reported_total: int | None = None
    complete: bool = False
    error: str | None = None

    def snapshot(self, q: Query) -> dict:
        unknown = {
            "uploader_ids": self.unknown_uploader_count,
            "category_id": self.unknown_category_count,
            "duration": self.unknown_duration_count,
            "published_from": self.unknown_published_count if q.published_from is not None else 0,
            "published_before": self.unknown_published_count
            if q.published_before is not None
            else 0,
        }
        unavailable = [
            name
            for name, count in unknown.items()
            if self.complete and count and count == self.scanned
        ]
        return {**asdict(self), "unavailable_filters": unavailable}


def _fold(value: str) -> str:
    return " ".join(value.casefold().split())


def _hits(row: dict, query: str) -> list[str]:
    needle = _fold(query)
    fields = {
        "title": [row.get("title")],
        "part_title": [row["match"].get("part_title")],
        "uploader": [row.get("uploader")],
        "tags": row.get("tags") or [],
        "description": [row.get("description")],
    }
    return [
        key
        for key, values in fields.items()
        if any(value and needle in _fold(value) for value in values)
    ]


def _accept(row: dict, q: Query, stats: _Coverage) -> bool:
    valid = True
    if q.folder_ids and row["match"]["scope"] == "favorites":
        valid = row["match"].get("media_id") in q.folder_ids
    if q.uploader_ids:
        uid = row.get("uploader_id")
        if type(uid) is not int or uid <= 0:
            stats.unknown_uploader_count += 1
            valid = False
        elif uid not in q.uploader_ids:
            valid = False
    if q.category_id is not None:
        category = row.get("category_id")
        if type(category) is not int or category <= 0:
            stats.unknown_category_count += 1
            valid = False
        elif category != q.category_id:
            valid = False
    if q.published_from is not None or q.published_before is not None:
        published = row.get("published_at")
        if type(published) is not int:
            stats.unknown_published_count += 1
            valid = False
        elif q.published_from is not None and published < q.published_from:
            valid = False
        elif q.published_before is not None and published >= q.published_before:
            valid = False
    if q.duration:
        seconds = row.get("duration_sec")
        lo, hi = _DURATION[q.duration]
        if type(seconds) is not int or seconds < 0:
            stats.unknown_duration_count += 1
            valid = False
        elif not lo <= seconds < hi:
            valid = False
    return valid


def _card(row: dict, q: Query, stats: _Coverage) -> dict | None:
    stats.scanned += 1
    if not _accept(row, q, stats):
        return None
    match = row["match"].copy()
    if q.query and match["match_mode"] == "local":
        match["hit_fields"] = _hits(row, q.query)
        if not match["hit_fields"]:
            return None
    stats.matched += 1
    card = {key: row.get(key) for key in _FIELDS + q.include}
    card["matches"] = [match]
    return card


def _merge(first: dict, other: dict) -> None:
    first["matches"].extend(other["matches"])
    # A missing part URL cannot be filled by a later link to P1.
    for key, value in other.items():
        if key not in ("url", "duration_sec") and first[key] is None:
            first[key] = value
            if key == "cover_url" and value is not None:
                first.when = other.when


def _anonymous(card: dict) -> bool:
    return all(match["scope"] in ("site", "popular") for match in card["matches"])


class SearchPage(dict):
    """Only cross-boundary merges need a second version of a card.

    Filtering matches after merging is insufficient: a public hit may have borrowed
    its description, cover or any other missing field from an account-only hit.
    """

    __slots__ = ("_query", "_overlaps", "_flow")

    def __init__(self, query: Query):
        super().__init__()
        self._query = query
        self._overlaps = {}
        self._flow = None

    def merge(self, first: dict, other: dict) -> None:
        key = first["bvid"]
        if key in self._overlaps:
            if _anonymous(other):
                _merge(self._overlaps[key], other)
        else:
            # Until the first overlap a card comes from just one side. Inspect
            # one match, not an entire long list of history visits on every merge.
            public_first = first["matches"][0]["scope"] in ("site", "popular")
            if public_first != _anonymous(other):
                source = first if public_first else other
                self._overlaps[key] = observed(
                    dict(source, matches=source["matches"].copy()), source.when
                )
        _merge(first, other)

    def public_only(self, error: str) -> dict:
        """On delivery failure retain only independently sourced anonymous evidence."""
        if not PERSONAL.intersection(self._query.scopes):
            return dict(self)
        if self._flow and (flow := self._flow()):
            flow.discard(self["next_cursor"])
        public = {k: v for k, v in self["coverage"].items() if k in ("site", "popular")}
        if not public:
            return {"error": error}
        items = []
        for row in self["items"]:
            safe = self._overlaps.get(row["bvid"], row)
            if _anonymous(safe):
                items.append(safe)
        coverage = {
            name: public[name] if name in public else _Coverage(error=error).snapshot(self._query)
            for name in self._query.scopes
        }
        # Updates identify BVs from the previous page; the cursor belongs to that
        # old scope too. Neither may survive even if the old grants are restored.
        result = {"items": items, "coverage": coverage, "match_updates": [], "next_cursor": None}
        partial = any(lane["scanned"] or lane["complete"] for lane in public.values())
        limited = any(lane["error"] == "RATE_LIMITED" for lane in public.values())
        result["partial_error" if partial else "error"] = "RATE_LIMITED" if limited else error
        return result


@dataclass
class _Lane:
    coverage: _Coverage = field(default_factory=_Coverage)
    pending: OrderedDict[object, dict] = field(default_factory=OrderedDict)
    position: object | None = None
    positions: set[object] = field(default_factory=set)
    hits: set[tuple] = field(default_factory=set)

    def advance(self, batch: Batch) -> None:
        self.coverage.error = None
        if batch.reported_total is not None:
            self.coverage.reported_total = batch.reported_total
        self.position = batch.next_position
        if self.position is None:
            return
        if self.position in self.positions:
            # Keep confirmed rows, but do not request the same page again.
            self.coverage.error = "BAD_RESPONSE"
            self.position = None
        else:
            self.positions.add(self.position)

    def first_hit(self, bvid: str, match: dict) -> bool:
        # A repeated page can overlap an earlier one. Keep different parts,
        # visits and folders, but not another copy of the same location.
        if match["scope"] == "history":
            cid, part = match.get("cid"), match.get("page")
            if cid is None and part is None:
                part = match.get("part_title")
            key = (bvid, cid, part, match.get("view_at"))
        else:
            key = (bvid, match.get("media_id"))
        if key in self.hits:
            return False
        self.hits.add(key)
        return True


class _Search:
    def __init__(self, q: Query):
        self.query = q
        self.lanes = {scope: _Lane() for scope in q.scopes}
        self.active = deque(self.lanes)
        self.sent: set[str] = set()

    def _collect(
        self, lane: _Lane, batch: Batch, items: dict, updates: dict, page: SearchPage
    ) -> None:
        lane.advance(batch)
        for row in batch.items:
            if not (card := _card(row, self.query, lane.coverage)):
                continue
            # Scope results can wait in the page cache and then again in a lane.
            card = observed(card, batch.fetched)
            bvid = card["bvid"]
            if not bvid:
                lane.pending[object()] = card  # Unknown IDs cannot be merged by title.
            elif not lane.first_hit(bvid, row["match"]):
                continue
            elif bvid in items:
                page.merge(items[bvid], card)
            elif bvid in self.sent:
                updates.setdefault(bvid, []).extend(card["matches"])
            elif bvid in lane.pending:
                _merge(lane.pending[bvid], card)
            else:
                lane.pending[bvid] = card

    def _retire_if_drained(self, scope: str, lane: _Lane) -> None:
        if not lane.pending and lane.position is None:
            lane.coverage.complete = lane.coverage.error is None
            lane.hits.clear()
            lane.positions.clear()
            self.active.remove(scope)

    def _fail(self, scope: str, code: str) -> None:
        # All personal lanes use one ticket. Once rejected, even a buffered
        # card must not be emitted or merged into an anonymous result.
        expired = scope in PERSONAL and code == "SESSION_EXPIRED"
        affected = PERSONAL.intersection(self.active) if expired else (scope,)
        for name in affected:
            lane = self.lanes[name]
            lane.coverage.error = code
            lane.pending.clear()
            lane.position = None
            self._retire_if_drained(name, lane)

    def _emit(self, lane: _Lane, items: dict, page: SearchPage) -> None:
        key, card = lane.pending.popitem(last=False)
        items[key] = card
        if card["bvid"]:
            self.sent.add(card["bvid"])
        # Other scopes might already have the same BV waiting in a page tail.
        for name, other in self.lanes.items():
            if key in other.pending:
                page.merge(card, other.pending.pop(key))
                self._retire_if_drained(name, other)

    async def page(self, fetch: Fetch, limit: int) -> SearchPage:
        items = {}
        updates = {}
        result = SearchPage(self.query)
        while self.active and len(items) < limit:
            scope = self.active[0]
            lane = self.lanes[scope]
            # One page at most per turn: an empty or entirely filtered page
            # must neither exhaust the scope nor starve the other sources.
            if not lane.pending:
                try:
                    batch = await fetch(scope, lane.position)
                except SuiError as exc:
                    if exc.code == "RATE_LIMITED":
                        # Leave this lane at the front, at the first unread page.
                        lane.coverage.error = exc.code
                        break
                    self._fail(scope, exc.code)
                    continue
                self._collect(lane, batch, items, updates, result)
            if lane.pending:
                self._emit(lane, items, result)
            self.active.rotate(-1)
            self._retire_if_drained(scope, lane)
        coverage = {name: lane.coverage.snapshot(self.query) for name, lane in self.lanes.items()}
        result.update(
            items=list(items.values()),
            coverage=coverage,
            match_updates=[{"bvid": key, "matches": hits} for key, hits in updates.items()],
        )
        failures = [entry["error"] for entry in coverage.values() if entry["error"]]
        if failures:
            partial = any(entry["scanned"] or entry["complete"] for entry in coverage.values())
            code = "RATE_LIMITED" if "RATE_LIMITED" in failures else failures[0]
            result["partial_error" if partial else "error"] = code
        return result


class SearchFlow:
    """Single-use continuations. The caller serializes access and partitions by login."""

    def __init__(self):
        self._cursors: OrderedDict[str, _Search] = OrderedDict()

    def invalidate(self, scope: str) -> None:
        """Drop buffered pages of changed sources, including mixed-scope searches."""
        for token, search in list(self._cursors.items()):
            if scope in search.query.scopes:
                del self._cursors[token]

    def discard(self, token: str) -> None:
        self._cursors.pop(token, None)

    async def run(
        self, q: Query, fetch: Fetch, *, limit: int = 10, cursor: str | None = None
    ) -> dict:
        require(type(limit) is int and limit > 0)
        if cursor is None:
            search = _Search(q)
        else:
            if (
                not isinstance(cursor, str)
                or cursor not in self._cursors
                or self._cursors[cursor].query != q
            ):
                raise SuiError("INVALID_CURSOR")
            search = self._cursors.pop(cursor)
        result = await search.page(fetch, limit)
        token = None
        if search.active:
            token = token_urlsafe(18)
            self._cursors[token] = search
            result._flow = ref(self)
            if len(self._cursors) > _MAX_SEARCHES:
                self._cursors.popitem(last=False)
        result["next_cursor"] = token
        return result
