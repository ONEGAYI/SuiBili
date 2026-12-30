"""Read one validated Bilibili part without persisting media or per-account data."""

from suibili.contracts import ReadingApi, SuiError

from .continuation import Continuation
from .timeline import LANGUAGE, Selection, intervals, summary

__all__ = ["extract", "window_cues"]


def _track(tracks: list, lang: str | None) -> dict | None:
    """Match the requested track first; prefer human Chinese to Chinese AI by default."""
    choices = []
    requested = lang.lower() if lang else None
    for track in tracks:
        if not isinstance(track, dict):
            continue
        name, url = track.get("lan"), track.get("subtitle_url")
        if not isinstance(name, str) or not LANGUAGE.fullmatch(name):
            continue
        if not isinstance(url, str) or not url.strip():
            continue
        tag = name.lower()
        base = tag.removeprefix("ai-").split("-")[0]
        automatic = tag.startswith("ai-")
        if requested:
            if requested != tag and requested != base:
                continue
            priority = (requested != tag, automatic)
        else:
            priority = (base != "zh", base != "en", automatic)
        choices.append((priority, track))
    return min(choices, key=lambda entry: entry[0])[1] if choices else None


def _failure(exc: SuiError) -> str:
    return {
        "LOGIN_REQUIRED": "login_required",
        "ACCESS_DENIED": "forbidden",
        "RATE_LIMITED": "rate_limited",
    }.get(exc.code, "unavailable")


def _numeric_id(raw: object) -> int | None:
    if type(raw) is int:
        return raw
    if isinstance(raw, str) and len(raw) <= 20 and raw.isascii() and raw.isdecimal():
        return int(raw)
    return None


def _same_part(player: dict, video: dict) -> bool:
    if "bvid" in player and player["bvid"] != video["bvid"]:
        return False
    return all(
        key not in player or _numeric_id(player[key]) == video[key] for key in ("aid", "cid")
    )


async def _empty_track_status(api: ReadingApi, player: dict) -> str:
    """A local ticket alone cannot prove that the player saw a logged-in viewer."""
    if not api.authenticated:
        return "login_required"
    flags = [player[k] for k in ("isLogin", "is_login") if k in player]
    if any(flag is False for flag in flags):
        return "login_required"
    if "login_mid" in player:
        mid = _numeric_id(player["login_mid"])
        if mid is None or mid < 0:
            return "unavailable"
        if mid == 0:
            return "login_required"
        flags.append(True)
    if not flags:
        flags.append((await api.get("profile")).get("isLogin"))
    if all(flag is True for flag in flags):
        return "none"
    return "login_required" if flags[0] is False else "unavailable"


async def _read_player(
    api: ReadingApi,
    video: dict,
    selection: Selection | None,
    result: dict,
) -> str:
    player = await api.get("player", bvid=video["bvid"], cid=video["cid"], aid=video["aid"])
    if not _same_part(player, video):
        raise SuiError("BAD_RESPONSE")
    result["chapters"] = intervals(player.get("view_points"), chapters=True)
    info = player.get("subtitle")
    tracks = info.get("subtitles") if isinstance(info, dict) else None
    if player.get("need_login_subtitle"):
        return "login_required"
    if not isinstance(tracks, list):
        return "unavailable"
    if not tracks:
        return await _empty_track_status(api, player)
    selected = _track(tracks, selection.lang if selection else None)
    if selected is None:
        return "unavailable"

    document = await api.subtitle(selected["subtitle_url"])
    rows = intervals(document.get("body"))
    if not rows:
        return "unavailable"
    language = selected["lan"]
    result["items"] = selection.filter(rows) if selection else rows
    result["language"] = language
    result["source"] = "platform_ai" if language.lower().startswith("ai-") else "manual"
    return "available"


async def window_cues(
    api: ReadingApi, video: dict, start_ms: int, end_ms: int
) -> tuple[str, str | None, list[dict]]:
    """One validated track, not a sampled overview or a first page."""
    result: dict = {}
    status = await _read_player(api, video, None, result)
    cues = [
        {**cue, "language": result.get("language")}
        for cue in result.get("items", [])
        if cue["start_ms"] < end_ms and cue["end_ms"] > start_ms
    ]
    return status, result.get("source"), cues


async def extract(
    api: ReadingApi,
    url: str,
    *,
    mode: str = "overview",
    lang: str | None = None,
    query: str | None = None,
    at_ms: int | None = None,
    window_ms: int = 30000,
    cursor: str | None = None,
    limit: int = 30,
    cache: dict | None = None,
) -> dict:
    """Sample overview, or page chronologically through a filtered subtitle timeline."""
    selection = Selection(mode, lang, query, at_ms, window_ms, cursor, limit)
    with Continuation(cache, api, url, cursor, "subtitles", lang, query, at_ms, window_ms) as chain:
        if chain.snapshot is not None:
            header, rows = chain.snapshot
        else:
            video = await api.detail(url)
            chain.bind(video)
            header = await _load(api, video, selection)
            if header["subtitle_status"] != "available":
                return header
            rows = header.pop("items")
        page = selection.page(rows, header, header["language"])
        return chain.page(header, rows, page)


async def _load(api: ReadingApi, video: dict, selection: Selection) -> dict:
    result = {
        "timeline_version": 1,
        "bvid": video["bvid"],
        "cid": video["cid"],
        "page": video["page"],
        "title": video["title"],
        "part_title": video["part_title"],
        "duration_sec": video["duration_sec"],
        "url": f"https://www.bilibili.com/video/{video['bvid']}/?p={video['page']}",
        "mode": "overview" if selection.sample else "page",
        "chapters": [],
        "summary": None,
        "source": None,
        "language": None,
        "items": [],
        "total": 0,
        "next_cursor": None,
    }
    try:
        status = await _read_player(api, video, selection, result)
    except SuiError as exc:
        if exc.code in ("SESSION_EXPIRED", "INVALID_REQUEST", "INVALID_CURSOR"):
            raise
        status = _failure(exc)
        result["subtitle_error"] = exc.code
    result["subtitle_status"] = status

    # Summary is optional: pages do not repeatedly ask for the same introduction.
    if (
        selection.sample
        and status != "rate_limited"
        and result.get("subtitle_error") != "BAD_RESPONSE"
    ):
        try:
            data = await api.get(
                "summary", bvid=video["bvid"], cid=video["cid"], up_mid=video["mid"]
            )
            result["summary"] = summary(data)
            if data.get("code") == -101 and status == "none":
                result["subtitle_status"] = "login_required"
        except SuiError as exc:
            result["summary_error"] = exc.code
            if exc.code in ("SESSION_EXPIRED", "LOGIN_REQUIRED") and status == "none":
                result["subtitle_status"] = "login_required"
    return result
