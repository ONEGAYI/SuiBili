"""Validate untrusted video references and project only public, per-part fields."""

import json
import re
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from suibili import diagnostics
from suibili.contracts import SuiError
from suibili.cover_links import cover_key, cover_url

_BVID = r"BV[A-Za-z0-9]{10}"
_ID = re.compile(rf"{_BVID}|av[1-9][0-9]{{0,18}}")
_VIDEO_HOSTS = {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}


def parse_reference(ref: str) -> tuple[str, int | None]:
    """Return a video ID or a rebuilt, anonymous short URL; never relay query strings."""
    ref = ref.strip()
    if not ref or len(ref) > 4096 or any(ord(c) < 32 for c in ref):
        raise SuiError("INVALID_VIDEO")
    try:
        url = urlsplit(ref)
        pages = parse_qs(url.query, keep_blank_values=True, max_num_fields=100).get("p")
    except ValueError:
        raise SuiError("INVALID_VIDEO") from None
    page = None
    if pages:
        if len(pages) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}", pages[0]):
            raise SuiError("INVALID_PAGE")
        page = int(pages[0])

    if url.scheme == "https":
        # Compare the entire authority, excluding credentials, ports and host look-alikes.
        host = url.netloc.lower()
        if host == "b23.tv" and re.fullmatch(r"/[a-zA-Z0-9_-]{1,128}/?", url.path):
            return "https://b23.tv" + url.path, page
        if host in _VIDEO_HOSTS and url.path.startswith("/video/"):
            candidate = url.path.removeprefix("/video/").removesuffix("/")
            if _ID.fullmatch(candidate):
                return candidate, page
    elif not url.scheme and not url.netloc and _ID.fullmatch(url.path):
        return url.path, page
    raise SuiError("INVALID_VIDEO")


class _Part(BaseModel):
    model_config = ConfigDict(strict=True)
    cid: int = Field(gt=0)
    page: int | None = Field(default=None, gt=0)
    part: str
    duration: int = Field(ge=0)


class _Owner(BaseModel):
    name: str
    mid: int | None = Field(default=None, strict=True, ge=0)


class _Video(BaseModel):
    model_config = ConfigDict(strict=True)
    bvid: str = Field(pattern=rf"^{_BVID}$")
    aid: int = Field(gt=0)
    title: str
    owner: _Owner
    pages: list[_Part] = Field(min_length=1)


def metadata(
    content: bytes,
    video_id: str,
    page: int,
    *,
    session_sent: bool,
    include_ids: bool = False,
    include_cover: bool = False,
) -> dict:
    """A missing or inconsistent part must not silently resolve to another lesson."""
    try:
        payload = json.loads(content)
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise SuiError("BAD_RESPONSE")
        diagnostics.api_code(payload["code"])
        if payload["code"] in {-352, -412, -509}:
            raise SuiError("RATE_LIMITED")
        if payload["code"] in {-403, 403}:
            raise SuiError("ACCESS_DENIED")
        if payload["code"] == -101 and session_sent:
            raise SuiError("SESSION_EXPIRED")
        if payload["code"] != 0:
            raise SuiError("VIDEO_UNAVAILABLE")
        video = _Video.model_validate(payload.get("data"))
    except (ValueError, RecursionError):
        raise SuiError("BAD_RESPONSE") from None
    if video_id not in {video.bvid, f"av{video.aid}"}:
        raise SuiError("BAD_RESPONSE")
    if page > len(video.pages):
        raise SuiError("INVALID_PAGE")
    part = video.pages[page - 1]
    if part.page not in (page, None):
        raise SuiError("BAD_RESPONSE")
    result = {
        "bvid": video.bvid,
        "title": video.title,
        "cover_url": cover_url(payload["data"].get("pic")),
        "uploader": video.owner.name,
        "page": page,
        "part_title": part.part,
        "duration_sec": part.duration,
        "cid": part.cid,
    }
    if include_ids:
        result.update(aid=video.aid, mid=video.owner.mid or 0)
    if include_cover:
        result["cover_key"] = cover_key(payload["data"].get("pic"))
        result["total_duration"] = sum(part.duration for part in video.pages)
    return result
