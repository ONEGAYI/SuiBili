"""Bilibili WBI request signing (img_key/sub_key extraction, mixin key, MD5 w_rid)."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_WBI_CACHE_TTL_SEC = 6 * 3600
_INVALID_CHARS_TABLE = str.maketrans("", "", "!'()*")


def get_mixin_key(orig: str) -> str:
    """Permute img_key + sub_key via Bilibili's WBI mixin table and take 32 chars."""
    return "".join(orig[i] for i in MIXIN_KEY_ENC_TAB if i < len(orig))[:32]


def extract_wbi_key_from_url(url: str) -> str:
    """Extract stem key from a Bilibili WBI asset URL like '.../abc123.png'."""
    tail = url.rsplit("/", 1)[-1]
    return tail.split(".", 1)[0]


def sign_wbi_params(
    params: dict[str, Any],
    img_key: str,
    sub_key: str,
    *,
    wts: int | None = None,
) -> dict[str, str]:
    """Attach `wts` and MD5 `w_rid` signature to a Bilibili query parameter dict."""
    mixin_key = get_mixin_key(img_key + sub_key)
    curr_time = int(time.time()) if wts is None else int(wts)

    filtered: dict[str, str] = {}
    for k, v in params.items():
        if v is None:
            continue
        cleaned = str(v).translate(_INVALID_CHARS_TABLE)
        filtered[str(k)] = cleaned
    filtered["wts"] = str(curr_time)

    sorted_items = sorted(filtered.items(), key=lambda kv: kv[0])
    query = urllib.parse.urlencode(sorted_items, quote_via=urllib.parse.quote)
    w_rid = hashlib.md5((query + mixin_key).encode()).hexdigest()

    result = dict(sorted_items)
    result["w_rid"] = w_rid
    return result


class WbiKeyStore:
    """Caches WBI img_key & sub_key on disk with automatic refresh."""

    def __init__(self, cache_path: Path) -> None:
        self._cache_path = cache_path
        self._mem_keys: tuple[str, str, float] | None = None

    def _load_disk(self) -> tuple[str, str, float] | None:
        if not self._cache_path.is_file():
            return None
        try:
            raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
            img_key = str(raw["img_key"])
            sub_key = str(raw["sub_key"])
            fetched_at = float(raw["fetched_at"])
            return img_key, sub_key, fetched_at
        except Exception:
            return None

    def _save_disk(self, img_key: str, sub_key: str, fetched_at: float) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"img_key": img_key, "sub_key": sub_key, "fetched_at": fetched_at}
        self._cache_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    async def get_keys(
        self, client: httpx.AsyncClient, *, force_refresh: bool = False
    ) -> tuple[str, str]:
        now = time.time()
        if not force_refresh:
            cached = self._mem_keys or self._load_disk()
            if cached and (now - cached[2]) < _WBI_CACHE_TTL_SEC:
                self._mem_keys = cached
                return cached[0], cached[1]

        resp = await client.get("https://api.bilibili.com/x/web-interface/nav")
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        wbi_img = data.get("wbi_img") or {}
        img_url = wbi_img.get("img_url", "")
        sub_url = wbi_img.get("sub_url", "")
        if not img_url or not sub_url:
            raise RuntimeError("Failed to fetch WBI signing keys from Bilibili nav API.")

        img_key = extract_wbi_key_from_url(img_url)
        sub_key = extract_wbi_key_from_url(sub_url)
        self._mem_keys = (img_key, sub_key, now)
        self._save_disk(img_key, sub_key, now)
        return img_key, sub_key
