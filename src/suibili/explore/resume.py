"""One split server page per active public search. Cursors still work without it."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic

from suibili.contracts import SuiError
from suibili.cover_links import observed

from .pages import Page


@dataclass
class Cards:
    when: float
    number: int = 0
    entries: list[dict] = field(default_factory=list)
    more: bool = False

    def remember(
        self, page: Page, entries: list[dict], more: bool, project: Callable[[dict], dict]
    ) -> None:
        try:
            cards = [project(item) for item in entries]
        except SuiError as exc:
            # A malformed row outside the requested slice must not break this read.
            # Keep neither raw rows nor failures; the cursor can still fetch that page.
            if exc.code != "BAD_RESPONSE":
                raise
            return
        self.when = monotonic()
        self.number, self.entries, self.more = page.number, cards, more

    def copy(self, item: dict) -> dict:
        # Both projections are flat. Reading a cached card must not renew its cover.
        return observed(item, self.when) if "cover_url" in item else item.copy()


@contextmanager
def resume(cache: dict | None, page: Page, cursor: str | None) -> Iterator[Cards | None]:
    if cache is None:
        yield None
        return
    now = monotonic()
    for key, cards in tuple(cache.items()):
        if not 0 <= now - cards.when < 300:
            del cache[key]
    current = cache.pop(page.scope, None)
    if cursor is not None and current is not None and current.number:
        cache[page.scope] = current
        yield current
        return
    # Reserve by query fingerprint before the first await. A failed refresh drops
    # the old page, and a late result cannot overwrite a more recent refresh.
    cache[page.scope] = cards = Cards(now)
    try:
        yield cards
    finally:
        if cache.get(page.scope) is cards and not cards.number:
            del cache[page.scope]
        # Only a real split consumes a slot, not an empty, failed or complete read.
        saved = [key for key, saved_page in cache.items() if saved_page.number]
        if len(saved) > 4:
            del cache[saved[0]]
