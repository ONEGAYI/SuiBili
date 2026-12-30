"""Short-lived parsed timelines; the caller owns one dictionary per access context."""

from copy import deepcopy
from dataclasses import dataclass, field
from time import monotonic

from suibili.contracts import ReadingApi
from suibili.network.video import parse_reference


@dataclass
class _Read:
    started: float
    aliases: set[tuple]
    # A later refresh can finish (or fail) before this request resolves its BV.
    newer: set[tuple] | None = field(default_factory=set)
    snapshot: tuple[dict, list[dict]] | None = None


class Continuation:
    """Only resume an existing query. A fresh read invalidates it even if fetching fails."""

    def __init__(
        self, cache: dict | None, api: ReadingApi, url: str, cursor: str | None, *scope: object
    ):
        self.cache = cache
        self.snapshot: tuple[dict, list[dict]] | None = None
        if cache is None:
            return
        # Match both the original reference and the canonical BV/part returned by the API.
        # Parsing the reference strips tracking parameters and validates the requested part.
        ref, page = parse_reference(url)
        if page is None and ref.startswith(("BV", "av")):
            page = 1  # Short links can supply a different part in the redirect.
        reference = ref, page
        context = (api.authenticated, *scope)
        now = monotonic()
        self.key = context, reference
        for key, entry in tuple(cache.items()):
            if not 0 <= now - entry.started < 300:
                del cache[key]
            elif cursor is not None and context == key[0] and reference in entry.aliases:
                if entry.snapshot is not None:
                    self.snapshot = entry.snapshot
                    return

        # Dict insertion order records request order, not response order.
        self.entry = _Read(now, {reference})
        cache.pop(self.key, None)
        cache[self.key] = self.entry
        self._claim()
        if len(cache) > 4:
            del cache[next(iter(cache))]

    def _claim(self) -> None:
        for key, older in tuple(self.cache.items()):
            if older is self.entry:
                break
            if key[0] != self.key[0]:
                continue
            if self.entry.aliases & older.aliases:
                del self.cache[key]
            elif older.newer is not None:
                older.newer.update(self.entry.aliases)

    def bind(self, video: dict) -> None:
        """Resolve short/av references before awaiting the player or XML."""
        if not self._owns_entry():
            return
        self.entry.aliases.add((video["bvid"], video["page"]))
        if video.get("aid"):
            self.entry.aliases.add((f"av{video['aid']}", video["page"]))
        if self.entry.newer and self.entry.aliases & self.entry.newer:
            del self.cache[self.key]
        else:
            self._claim()
        self.entry.newer = None

    def _owns_entry(self) -> bool:
        return (
            self.cache is not None
            and self.snapshot is None
            and self.cache.get(self.key) is self.entry
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._owns_entry() and self.entry.snapshot is None:
            del self.cache[self.key]

    def page(self, header: dict, rows: list[dict], page: dict) -> dict:
        result = header | page
        if self.snapshot is None:
            if not page["next_cursor"] or not self._owns_entry():
                return result
            self.entry.snapshot = header, rows
        # Copy the visible page, not the entire timeline. Clients may edit their results.
        return deepcopy(result)
