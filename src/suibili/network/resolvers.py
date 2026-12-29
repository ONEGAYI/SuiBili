"""DASH metadata only. Never forward a signed media URL to an external program."""

import asyncio
import json
import math
import os
import re
import shutil
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from suibili.contracts import SuiError

from .api import Api

_CDN = re.compile(r"(?:[a-z0-9-]{1,63}\.)+bilivideo\.(?:(?:com|cn)(?::(?:443|4483))?|cn:8082)")


@dataclass(frozen=True)
class Track:
    url: str = field(repr=False)
    index_end: int | None = None
    backups: tuple[str, ...] = field(default=(), repr=False)


def _trusted(url: object) -> bool:
    if not isinstance(url, str) or not url.isascii() or not url.isprintable() or len(url) > 16384:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return not (
        parts.scheme != "https"
        or not _CDN.fullmatch(parts.netloc.lower())
        or parts.fragment
        or " " in url
        or "\\" in url
        or not parts.path.lower().endswith((".m4s", ".m4a", ".mp4"))
    )


def _sources(entry: dict) -> tuple[str, ...]:
    # Keep addresses inside this DASH representation. Never synthesize a signed URL.
    candidates = [entry.get(key) for key in ("baseUrl", "base_url", "url")]
    for key in ("backupUrl", "backup_url"):
        backups = entry.get(key)
        if isinstance(backups, list):
            candidates.extend(backups)
    return tuple(dict.fromkeys(url for url in candidates if _trusted(url)))


def _positive(value) -> float:
    if type(value) in (int, float) and 0 < value <= 10**12:
        return value
    return math.inf


def _choose(entries: list, kind: str, *, bvid: str, cid: int) -> Track:
    def quality(entry: dict) -> tuple[float, float]:
        edge = min(_positive(entry.get("width")), _positive(entry.get("height")))
        bandwidth = _positive(entry.get("bandwidth") or entry.get("tbr"))
        return abs(edge - 720) if kind == "video" else 0, bandwidth

    if not isinstance(entries, list) or not entries:
        raise SuiError("MEDIA_UNAVAILABLE")
    usable = [
        (item, sources)
        for item in entries
        if isinstance(item, dict)
        and not item.get("has_drm")
        and not item.get("drm_tech_type")
        and item.get("bvid", bvid) == bvid
        and item.get("cid", cid) == cid
        and (item.get("mimeType") or item.get("mime_type") or f"{kind}/mp4") == f"{kind}/mp4"
        and (sources := _sources(item))
    ]
    if not usable:
        raise SuiError("MEDIA_SOURCE_REJECTED")
    selected, sources = min(usable, key=lambda pair: quality(pair[0]))
    segment = selected.get("SegmentBase") or selected.get("segment_base")
    end = None
    if isinstance(segment, dict):
        index = segment.get("indexRange") or segment.get("index_range")
        if isinstance(index, str) and re.fullmatch(r"[0-9]{1,10}-[0-9]{1,10}", index):
            end = int(index.split("-")[1]) + 1
    return Track(sources[0], end, sources[1:])


async def _yt_dlp(bvid: str, page: int) -> dict:
    executable = shutil.which("yt-dlp")
    if not executable:
        raise SuiError("RESOLVER_UNAVAILABLE")
    # Independent of host credentials, Python paths, configuration and proxy variables.
    env = {
        k: os.environ[k]
        for k in ("SystemRoot", "PATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP")
        if k in os.environ
    }
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-remote-components",
            "--no-cookies",
            "--no-cookies-from-browser",
            "--no-cache-dir",
            "--no-playlist",
            "--no-check-formats",
            "--proxy",
            "",
            "--encoding",
            "utf-8",
            "--socket-timeout",
            "15",
            "--retries",
            "0",
            "--extractor-retries",
            "0",
            "--use-extractors",
            "BiliBili",
            "--skip-download",
            "--dump-single-json",
            "--",
            f"https://www.bilibili.com/video/{bvid}/?p={page}",
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise SuiError("RESOLVER_UNAVAILABLE") from None
    try:
        async with asyncio.timeout(45):
            body = bytearray()
            while chunk := await process.stdout.read(65536):
                body.extend(chunk)
                if len(body) > 4 * 1024**2:
                    raise SuiError("BAD_RESPONSE")
            if await process.wait():
                raise SuiError("RESOLVER_UNAVAILABLE")
            info = json.loads(body)
    except TimeoutError:
        raise SuiError("MEDIA_TIMEOUT") from None
    except (RecursionError, ValueError, OSError):
        raise SuiError("BAD_RESPONSE") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.communicate()
    if not isinstance(info, dict) or not isinstance(info.get("formats"), list):
        raise SuiError("BAD_RESPONSE")
    if info.get("id") != f"{bvid}_p{page}" and not (page == 1 and info.get("id") == bvid):
        raise SuiError("MEDIA_SOURCE_REJECTED")
    if info.get("is_live") or info.get("availability") not in (None, "public", "unlisted"):
        raise SuiError("ACCESS_DENIED")
    formats = [f for f in info["formats"] if isinstance(f, dict)]
    return {
        "video": [f for f in formats if f.get("ext") == "mp4" and f.get("acodec") == "none"],
        "audio": [
            f for f in formats if f.get("ext") in ("m4a", "mp4") and f.get("vcodec") == "none"
        ],
    }


async def resolve(api: Api, detail: dict, tracks: list[str], resolver: str) -> dict[str, Track]:
    bvid, page, cid = detail.get("bvid"), detail.get("page"), detail.get("cid")
    if (
        not isinstance(bvid, str)
        or not re.fullmatch(r"BV[a-zA-Z0-9]{10}", bvid)
        or type(page) is not int
        or not 0 < page < 10**6
        or type(cid) is not int
        or not 0 < cid < 2**63
    ):
        raise SuiError("INVALID_REQUEST")

    if resolver == "native":
        data = await api.get("playurl", bvid=bvid, cid=cid, qn=64, fnval=16, fourk=0)
        if data.get("is_preview") or data.get("has_drm"):
            raise SuiError("ACCESS_DENIED")
        if data.get("cid", cid) != cid or data.get("bvid", bvid) != bvid:
            raise SuiError("MEDIA_SOURCE_REJECTED")
        dash = data.get("dash")
    elif resolver == "yt-dlp" and not api.authenticated:
        dash = await _yt_dlp(bvid, page)
    else:
        raise SuiError("INVALID_REQUEST")
    if not isinstance(dash, dict):
        raise SuiError("MEDIA_UNAVAILABLE")
    return {kind: _choose(dash.get(kind), kind, bvid=bvid, cid=cid) for kind in tracks}
