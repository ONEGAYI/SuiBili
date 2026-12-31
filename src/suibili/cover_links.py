"""Canonical public cover links and per-stdio link and image caches."""

import asyncio
import re
from collections import OrderedDict
from collections.abc import Collection
from time import monotonic
from weakref import WeakValueDictionary

from .favorite_access import generation

_FILE = r"[a-fA-F0-9]{32,64}\.(?:jpe?g|png|webp)"
_ARCHIVE = re.compile(rf"(?:https?:)?//(i[012])\.hdslb\.com/bfs/archive/({_FILE})")
_KEY = re.compile(rf"i[012]/{_FILE}")
_TTL = 300
_CAPACITY = 128
_IMAGE_LIMIT = 16 * 1024 * 1024


def cover_key(value: object) -> str | None:
    match = _ARCHIVE.fullmatch(value) if isinstance(value, str) else None
    return "/".join(match.groups()) if match else None


def cover_address(key: object) -> str | None:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        return None
    server, name = key.split("/")
    return f"https://{server}.hdslb.com/bfs/archive/{name}"


def cover_url(value: object) -> str | None:
    return cover_address(cover_key(value))


class _Observed(dict):
    __slots__ = ("when",)


def observed(item: dict, when: float) -> dict:
    """Carry the original observation time on a cached row, not in the MCP payload."""
    row = _Observed(item)
    row.when = when
    return row


class CoverLinks:
    """Only a new metadata response can refresh a link, never a thumbnail read."""

    def __init__(self):
        self._recent: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._removed: OrderedDict[str, float] = OrderedDict()
        self._evicted_at = float("-inf")
        self._capacity = _CAPACITY
        self._images: OrderedDict[tuple[str, bool], tuple[float, bytes]] = OrderedDict()
        self._size = 0
        self._loading = WeakValueDictionary()
        self._private_generation = None
        self._favorites_scope = None

    def _check_generation(self, favorites_scope: str | None = None):
        # Anonymous metadata is reusable. Once personal rows contribute, don't
        # let a later login or restored grant reuse the links or thumbnail cache.
        changed = self._private_generation is not None and self._private_generation != generation()
        if changed or (favorites_scope and self._favorites_scope not in (None, favorites_scope)):
            self._recent.clear()
            self._removed.clear()
            self._images.clear()
            self._evicted_at = float("-inf")
            self._size = 0
            self._capacity = _CAPACITY
            self._private_generation = None
            self._favorites_scope = None

    def loading(self, key: str, large: bool | None = None) -> asyncio.Lock:
        """Serialize matching lookups only while active. None denotes a BV metadata read."""
        return self._loading.setdefault((key, large), asyncio.Lock())

    def remember(self, result: dict) -> dict:
        self._check_generation(result.get("favorites_scope"))
        personal = {"favorites", "history", "toview"}
        if result.get("source") in personal or personal.intersection(result.get("coverage", ())):
            self._private_generation = generation()
            self._favorites_scope = result.get("favorites_scope", self._favorites_scope)
        items = result.get("items", [result])
        # Retain one complete list for the next covers call, even when the
        # MCP reader joined more than 128 rows. Shrink on the next list.
        if "items" in result:
            self._capacity = max(_CAPACITY, len(items))
        now = monotonic()
        for item in items:
            bv = item.get("bvid")
            if not bv or "cover_url" not in item:
                continue
            when = now
            if isinstance(item, _Observed):
                when = item.when
                # After eviction a newer link (or removal) may no longer be in memory.
                previous = self._recent.get(bv)
                cutoff = previous[0] if previous else self._removed.get(bv, self._evicted_at)
                if now - when >= _TTL or when <= cutoff:
                    if previous and now - previous[0] < _TTL:
                        self._recent.move_to_end(bv)
                    continue
            self._recent.pop(bv, None)
            self._removed.pop(bv, None)
            if item["cover_url"]:
                self._recent[bv] = (when, item["cover_url"])
            else:
                # A removal supersedes older pages but must not displace usable links.
                self._removed[bv] = when
        while len(self._recent) > self._capacity:
            bv, (when, _) = self._recent.popitem(last=False)
            self._removed[bv] = when
        while len(self._removed) > _CAPACITY:
            _, when = self._removed.popitem(last=False)
            self._evicted_at = max(self._evicted_at, when)
        return result

    def get(self, bv: str) -> str | None:
        self._check_generation()
        hit = self._recent.get(bv)
        return hit[1] if hit and monotonic() - hit[0] < _TTL else None

    def snapshot(self, bvids: Collection[str]) -> dict[str, str | None]:
        """Allow one batch of anonymous metadata to fit alongside its known links."""
        self._check_generation()
        self._capacity = max(self._capacity, len(bvids))
        known = {bv: self.get(bv) for bv in bvids}
        for bv, url in known.items():
            if url:
                self._recent.move_to_end(bv)
        return known

    def image(self, key: str, large: bool) -> bytes | None:
        self._check_generation()
        hit = self._images.get((key, large))
        if hit and monotonic() - hit[0] < _TTL:
            self._images.move_to_end((key, large))
            return hit[1]
        return None

    def remember_image(self, key: str, large: bool, body: bytes) -> None:
        """Only successfully decoded static images, kept compressed and per rendition."""
        self._check_generation()
        old = self._images.pop((key, large), None)
        if old:
            self._size -= len(old[1])
        self._images[key, large] = (monotonic(), body)
        self._size += len(body)
        while len(self._images) > _CAPACITY or self._size > _IMAGE_LIMIT:
            _, (_, evicted) = self._images.popitem(last=False)
            self._size -= len(evicted)
