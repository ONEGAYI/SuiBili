"""Canonical public cover links and a bounded, per-stdio metadata cache."""

import re
from collections import OrderedDict
from time import monotonic

_FILE = r"[a-fA-F0-9]{32,64}\.(?:jpe?g|png|webp)"
_ARCHIVE = re.compile(rf"(?:https?:)?//(i[012])\.hdslb\.com/bfs/archive/({_FILE})")
_KEY = re.compile(rf"i[012]/{_FILE}")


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


class CoverLinks:
    """Only a new metadata response can refresh a link, never a thumbnail read."""

    def __init__(self):
        self._recent: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def remember(self, result: dict) -> dict:
        for item in result.get("items", [result]):
            bv = item.get("bvid")
            if not bv or "cover_url" not in item:
                continue
            self._recent.pop(bv, None)
            if item["cover_url"]:
                self._recent[bv] = (monotonic(), item["cover_url"])
                if len(self._recent) > 128:
                    self._recent.popitem(last=False)
        return result

    def get(self, bv: str) -> str | None:
        hit = self._recent.get(bv)
        return hit[1] if hit and monotonic() - hit[0] < 300 else None
