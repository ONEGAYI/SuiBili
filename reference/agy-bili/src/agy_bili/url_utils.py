"""Bilibili URL, b23.tv short-link, BV/av ID, and timestamp parsing helpers."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import httpx

from agy_bili.auth import make_httpx_client

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'\]）)】]+")
_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_RE = re.compile(r"(?i)\bav(\d+)\b")
_SPACE_MID_RE = re.compile(r"space\.bilibili\.com/(\d+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html_tags(text: str) -> str:
    """Remove HTML highlight tags (e.g. `<em class='keyword'>`) and unescape entities."""
    return html.unescape(_HTML_TAG_RE.sub("", text or "")).strip()


def parse_mid(raw: str | int) -> int:
    """Parse a Bilibili user UID from a bare integer or `space.bilibili.com/<mid>` URL."""
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if s.isdigit():
        return int(s)
    m = _SPACE_MID_RE.search(s)
    if m:
        return int(m.group(1))
    raise ValueError(f"Could not extract Bilibili user mid from: {raw!r}")


def parse_media_id(raw: str | int) -> int:
    """Parse a Bilibili favorite folder media_id from a bare integer or `favlist?fid=...` URL."""
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if s.isdigit():
        return int(s)
    if s.startswith(("http://", "https://")):
        qs = parse_qs(urlparse(s).query)
        for key in ("fid", "media_id"):
            if key in qs and qs[key] and qs[key][0].isdigit():
                return int(qs[key][0])
    raise ValueError(f"Could not extract Bilibili favorite folder media_id from: {raw!r}")


@dataclass(slots=True)
class VideoTarget:
    bvid: str | None = None
    aid: int | None = None
    page: int = 1
    start_time: float | None = None
    resolved_url: str = ""


def extract_url_from_text(raw: str) -> str:
    """Extract a Bilibili URL from raw text (e.g. mobile share copy) or return stripped input."""
    text = raw.strip()
    m = _URL_IN_TEXT_RE.search(text)
    return m.group(0) if m else text


def parse_timestamp(value: str | int | float) -> float:
    """Parse seconds or `MM:SS` / `HH:MM:SS` string into float seconds."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    s = value.strip()
    if not s:
        return 0.0
    if s.endswith("s") and s[:-1].replace(".", "", 1).isdigit():
        return max(0.0, float(s[:-1]))
    parts = s.split(":")
    if len(parts) == 1:
        return max(0.0, float(parts[0]))
    if len(parts) == 2:
        return max(0.0, int(parts[0]) * 60 + float(parts[1]))
    if len(parts) == 3:
        return max(0.0, int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
    raise ValueError(f"Unsupported timestamp format: {value!r}")


def format_timestamp(seconds: float) -> str:
    """Format seconds as `MM:SS` or `H:MM:SS`."""
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_video_id_sync(url_or_id: str, *, page_override: int | None = None) -> VideoTarget:
    """Parse a direct BV/av ID or full bilibili.com URL without network calls."""
    extracted = extract_url_from_text(url_or_id)
    page = 1
    start_time: float | None = None

    if extracted.startswith(("http://", "https://")):
        parsed = urlparse(extracted)
        qs = parse_qs(parsed.query)
        if "p" in qs and qs["p"] and qs["p"][0].isdigit():
            page = max(1, int(qs["p"][0]))
        if "t" in qs and qs["t"]:
            try:
                start_time = parse_timestamp(qs["t"][0])
            except ValueError:
                start_time = None

    if page_override is not None and page_override >= 1:
        page = page_override

    bv_match = _BV_RE.search(extracted)
    if bv_match:
        return VideoTarget(
            bvid=bv_match.group(1),
            page=page,
            start_time=start_time,
            resolved_url=extracted,
        )

    av_match = _AV_RE.search(extracted)
    if av_match:
        return VideoTarget(
            aid=int(av_match.group(1)),
            page=page,
            start_time=start_time,
            resolved_url=extracted,
        )

    return VideoTarget(page=page, start_time=start_time, resolved_url=extracted)


async def resolve_video_target(
    url_or_id: str,
    *,
    page_override: int | None = None,
    client: httpx.AsyncClient | None = None,
) -> VideoTarget:
    """Resolve `b23.tv` short links, share copy, full URLs, or bare BV/av IDs."""
    extracted = extract_url_from_text(url_or_id)
    target = parse_video_id_sync(extracted, page_override=page_override)
    if target.bvid or target.aid:
        return target

    if extracted.startswith(("http://", "https://")):
        own_client = client is None
        http = make_httpx_client(timeout=15.0) if own_client else client
        try:
            resp = await http.get(extracted)
            final_url = str(resp.url)
        finally:
            if own_client:
                await http.aclose()

        resolved = parse_video_id_sync(final_url, page_override=page_override)
        if resolved.bvid or resolved.aid:
            return resolved

    raise ValueError(
        f"Could not extract a Bilibili BV or av video ID from: {url_or_id!r}"
    )
