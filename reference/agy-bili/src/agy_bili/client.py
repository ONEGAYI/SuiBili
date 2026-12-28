"""High-level async Bilibili client: metadata, subtitles, comments, danmaku, and FFmpeg media."""

from __future__ import annotations

import asyncio
import datetime
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw

from agy_bili.auth import (
    DEFAULT_USER_AGENT,
    AuthManager,
    get_data_dir,
    get_proxy_settings,
)
from agy_bili.peaks import detect_danmaku_peaks, parse_danmaku_xml
from agy_bili.transcript import SubtitleCue, slice_transcript
from agy_bili.url_utils import (
    format_timestamp,
    parse_media_id,
    parse_mid,
    parse_timestamp,
    resolve_video_target,
    strip_html_tags,
)
from agy_bili.wbi import WbiKeyStore, sign_wbi_params

_CACHE_TTL_SEC = 3600
_MEDIA_TTL_SEC = 7 * 86400
_MAX_DESC_CHARS = 1500


def _fmt_unix(ts: int | float | None) -> str:
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")


def _norm_cover(raw: Any) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return url


def _find_ffmpeg() -> str | None:
    """Locate ffmpeg on PATH, with common Windows package-manager fallbacks."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        user_prof = os.environ.get("USERPROFILE", "")
        candidates = [
            Path(local_app) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe" if local_app else None,
            Path(user_prof) / "scoop" / "shims" / "ffmpeg.exe" if user_prof else None,
            Path(r"C:\ProgramData\chocolatey\bin\ffmpeg.exe"),
            Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        ]
        for cand in candidates:
            if cand and cand.is_file():
                return str(cand)
    return None


def _select_best_subtitle(
    subtitles: list[dict[str, Any]], *, preferred_lang: str | None = None
) -> dict[str, Any] | None:
    """Prefer requested language if given; else human Chinese > AI Chinese > English > first."""
    if not subtitles:
        return None

    pref = preferred_lang.strip().lower() if preferred_lang else ""

    def _priority(item: dict[str, Any]) -> tuple[int, str]:
        lan = str(item.get("lan") or "").lower()
        if pref:
            if lan == pref or lan == f"ai-{pref}":
                return (-2, lan)
            if pref in lan:
                return (-1, lan)
        if lan in ("zh-cn", "zh-hans", "zh-hk", "zh-tw"):
            return (0, lan)
        if lan == "ai-zh":
            return (1, lan)
        if lan.startswith("zh"):
            return (2, lan)
        if lan.startswith("en") or lan == "ai-en":
            return (3, lan)
        return (4, lan)

    ordered = sorted(subtitles, key=_priority)
    return ordered[0]


class BiliClient:
    """Async Bilibili API client with WBI signing, cookie auto-refresh, and disk cache."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir if data_dir is not None else get_data_dir()
        self.auth = AuthManager(self.data_dir)
        self.wbi = WbiKeyStore(self.data_dir / "wbi-cache.json")
        self.cache_dir = self.data_dir / "cache"
        self.media_dir = self.data_dir / "media"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        p = self.cache_dir / f"{key}.json"
        if not p.is_file():
            return None
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            if (time.time() - float(payload.get("_cached_at", 0))) < _CACHE_TTL_SEC:
                return payload.get("data")
        except Exception:
            return None
        return None

    def _write_cache(self, key: str, data: dict[str, Any]) -> None:
        p = self.cache_dir / f"{key}.json"
        p.write_text(
            json.dumps({"_cached_at": time.time(), "data": data}, ensure_ascii=False),
            encoding="utf-8",
        )

    def cleanup_storage(self, *, max_age_sec: float = _MEDIA_TTL_SEC, force_all: bool = False) -> dict[str, Any]:
        """Remove expired (or all) cached metadata and extracted FFmpeg media files."""
        now = time.time()
        removed_files = 0
        freed_bytes = 0

        for directory in (self.cache_dir, self.media_dir):
            if not directory.is_dir():
                continue
            for item in directory.rglob("*"):
                if not item.is_file():
                    continue
                try:
                    st = item.stat()
                    if force_all or (now - st.st_mtime) >= max_age_sec:
                        freed_bytes += st.st_size
                        item.unlink()
                        removed_files += 1
                except OSError:
                    pass
            for sub in sorted(directory.rglob("*"), reverse=True):
                if sub.is_dir():
                    try:
                        sub.rmdir()
                    except OSError:
                        pass

        return {
            "removed_files": removed_files,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        }

    async def _build_authed_client(self, state: Any, *, timeout: float = 20.0) -> httpx.AsyncClient:
        extra = None if state.is_logged_in else await self.auth.ensure_anon_cookies()
        return self.auth.build_client(state, timeout=timeout, extra_cookies=extra)

    async def _wbi_get(
        self, client: httpx.AsyncClient, url: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        img_key, sub_key = await self.wbi.get_keys(client)
        signed = sign_wbi_params(params, img_key, sub_key)
        resp = await client.get(url, params=signed)
        resp.raise_for_status()
        data = resp.json()

        # Retry once with fresh WBI keys if Bilibili signals risk/signature mismatch
        if data.get("code") in (-352, -403):
            img_key, sub_key = await self.wbi.get_keys(client, force_refresh=True)
            signed = sign_wbi_params(params, img_key, sub_key)
            resp = await client.get(url, params=signed)
            resp.raise_for_status()
            data = resp.json()
        return data

    async def fetch_video_bundle(
        self,
        url_or_id: str,
        *,
        page: int | None = None,
        lang: str | None = None,
        refresh_cache: bool = False,
    ) -> dict[str, Any]:
        """Fetch and cache video metadata, chapters, and complete subtitle cues."""
        self.cleanup_storage()
        state, refresh_info = await self.auth.ensure_fresh_session()
        lang_tag = f"_{lang.strip().lower()}" if lang and lang.strip() else ""
        async with await self._build_authed_client(state, timeout=20.0) as client:
            target = await resolve_video_target(url_or_id, page_override=page, client=client)
            cache_id = f"video_{target.bvid or target.aid}_p{target.page}{lang_tag}"
            if not refresh_cache:
                cached = self._read_cache(cache_id)
                if cached is not None and (cached.get("logged_in") or not state.is_logged_in):
                    return cached

            view_params: dict[str, Any] = {}
            if target.bvid:
                view_params["bvid"] = target.bvid
            elif target.aid:
                view_params["aid"] = target.aid

            view_resp = await client.get(
                "https://api.bilibili.com/x/web-interface/view", params=view_params
            )
            view_resp.raise_for_status()
            view_json = view_resp.json()
            if view_json.get("code") != 0 or not view_json.get("data"):
                raise RuntimeError(
                    f"Bilibili view API error (code={view_json.get('code')}): {view_json.get('message')}"
                )

            v = view_json["data"]
            bvid = str(v["bvid"])
            aid = int(v["aid"])
            pages_raw = v.get("pages") or []
            part_idx = max(0, min(target.page - 1, len(pages_raw) - 1)) if pages_raw else 0
            selected_part = pages_raw[part_idx] if pages_raw else {}
            cid = int(selected_part.get("cid") or v.get("cid"))
            part_duration = int(selected_part.get("duration") or v.get("duration") or 0)

            # Fetch player/wbi/v2 for chapters and subtitles
            chapters: list[dict[str, Any]] = []
            cues_raw: list[dict[str, Any]] = []
            subtitle_source = "none"
            subtitle_tracks: list[str] = []
            subtitle_note = ""

            try:
                p2 = await self._wbi_get(
                    client,
                    "https://api.bilibili.com/x/player/wbi/v2",
                    {"bvid": bvid, "cid": cid, "aid": aid},
                )
                p2_data = p2.get("data") or {}

                for vp in p2_data.get("view_points") or []:
                    chapters.append(
                        {
                            "from": float(vp.get("from") or 0),
                            "to": float(vp.get("to") or 0),
                            "time": format_timestamp(float(vp.get("from") or 0)),
                            "title": str(vp.get("content") or ""),
                        }
                    )

                subs = ((p2_data.get("subtitle") or {}).get("subtitles")) or []
                subtitle_tracks = [
                    f"{s.get('lan')} ({s.get('lan_doc')})" for s in subs if s.get("lan")
                ]
                chosen = _select_best_subtitle(subs, preferred_lang=lang)
                if chosen and chosen.get("subtitle_url"):
                    sub_url = str(chosen["subtitle_url"])
                    if sub_url.startswith("//"):
                        sub_url = "https:" + sub_url
                    sub_resp = await client.get(sub_url)
                    sub_resp.raise_for_status()
                    body = sub_resp.json().get("body") or []
                    for item in body:
                        text = str(item.get("content") or "").strip()
                        if text:
                            cues_raw.append(
                                {
                                    "start": float(item.get("from") or 0.0),
                                    "end": float(item.get("to") or 0.0),
                                    "text": text,
                                }
                            )
                    subtitle_source = f"{chosen.get('lan')} ({chosen.get('lan_doc')})"
                elif not state.is_logged_in:
                    subtitle_note = (
                        "No anonymous subtitles returned. Bilibili restricts AI subtitles (ai-zh) "
                        "to logged-in accounts — run bili_login(action='start') once to unlock."
                    )
                else:
                    subtitle_note = (
                        "This video has no CC or AI subtitles on Bilibili. Use bili_media(mode='audio') "
                        "to download a lightweight audio track for direct listening."
                    )
            except Exception as exc:
                subtitle_note = f"Subtitle fetch warning: {exc}"

            # Fetch official Bilibili AI summary/outline when available (fail-safe)
            ai_summary: dict[str, Any] | None = None
            try:
                owner_mid = int((v.get("owner") or {}).get("mid") or 0)
                ai_res = await self._wbi_get(
                    client,
                    "https://api.bilibili.com/x/web-interface/view/conclusion/get",
                    {"bvid": bvid, "cid": cid, "up_mid": owner_mid},
                )
                ai_data = ai_res.get("data") or {}
                if ai_res.get("code") == 0 and ai_data.get("code") == 0:
                    mr = ai_data.get("model_result") or {}
                    summary_text = str(mr.get("summary") or "").strip()
                    outlines: list[dict[str, Any]] = []
                    for sec_item in mr.get("outline") or []:
                        pts = [
                            {
                                "time": format_timestamp(float(pt.get("timestamp") or 0)),
                                "content": str(pt.get("content") or "").strip(),
                            }
                            for pt in (sec_item.get("part_outline") or [])
                            if str(pt.get("content") or "").strip()
                        ]
                        outlines.append(
                            {
                                "title": str(sec_item.get("title") or "").strip(),
                                "time": format_timestamp(float(sec_item.get("timestamp") or 0)),
                                "points": pts,
                            }
                        )
                    if summary_text or outlines:
                        ai_summary = {"summary": summary_text, "outline": outlines}
            except Exception:
                ai_summary = None

            raw_desc = str(v.get("desc") or "").strip()
            if len(raw_desc) > _MAX_DESC_CHARS:
                raw_desc = raw_desc[:_MAX_DESC_CHARS] + "...(truncated)"

            stat = v.get("stat") or {}
            owner = v.get("owner") or {}
            bundle = {
                "bvid": bvid,
                "aid": aid,
                "cid": cid,
                "url": f"https://www.bilibili.com/video/{bvid}/?p={part_idx + 1}",
                "title": str(v.get("title") or ""),
                "uploader": str(owner.get("name") or ""),
                "uploader_mid": int(owner.get("mid") or 0),
                "pubdate": _fmt_unix(v.get("pubdate")),
                "duration_sec": part_duration,
                "duration_text": format_timestamp(part_duration),
                "part": part_idx + 1,
                "total_parts": len(pages_raw) or 1,
                "part_title": str(selected_part.get("part") or ""),
                "pages": [
                    {
                        "page": int(p.get("page") or idx + 1),
                        "part": str(p.get("part") or ""),
                        "duration": format_timestamp(float(p.get("duration") or 0)),
                    }
                    for idx, p in enumerate(pages_raw[:30])
                ],
                "desc": raw_desc,
                "stats": {
                    "view": int(stat.get("view") or 0),
                    "like": int(stat.get("like") or 0),
                    "coin": int(stat.get("coin") or 0),
                    "favorite": int(stat.get("favorite") or 0),
                    "share": int(stat.get("share") or 0),
                    "reply": int(stat.get("reply") or 0),
                    "danmaku": int(stat.get("danmaku") or 0),
                },
                "chapters": chapters,
                "ai_summary": ai_summary,
                "subtitle_source": subtitle_source,
                "subtitle_tracks": subtitle_tracks,
                "subtitle_note": subtitle_note,
                "cues": cues_raw,
                "logged_in": state.is_logged_in,
                "session_refresh": refresh_info,
            }
            self._write_cache(cache_id, bundle)
            return bundle

    async def extract_video(
        self,
        url_or_id: str,
        *,
        page: int | None = None,
        lang: str | None = None,
        overview: bool = False,
        cursor: int = 0,
        max_chars: int = 4500,
        at_time: str | int | float | None = None,
        window_sec: float = 30.0,
        query: str | None = None,
        refresh_cache: bool = False,
    ) -> dict[str, Any]:
        """Extract video metadata, chapters, and a bounded transcript slice."""
        bundle = await self.fetch_video_bundle(
            url_or_id, page=page, lang=lang, refresh_cache=refresh_cache
        )
        cues = [
            SubtitleCue(start=c["start"], end=c["end"], text=c["text"])
            for c in bundle.get("cues") or []
        ]
        at_sec = parse_timestamp(at_time) if at_time is not None else None
        transcript_slice = slice_transcript(
            cues,
            overview=overview,
            cursor=cursor,
            max_chars=max_chars,
            at_sec=at_sec,
            window_sec=window_sec,
            query=query,
        )

        out = {k: v for k, v in bundle.items() if k != "cues"}
        out["transcript"] = transcript_slice
        return out

    async def fetch_comments(
        self,
        url_or_id: str,
        *,
        sort: str = "hot",
        limit: int = 20,
        include_replies: bool = True,
        replies_per_comment: int = 3,
    ) -> dict[str, Any]:
        """Fetch pinned, hot, or latest comments + nested replies for a Bilibili video."""
        bundle = await self.fetch_video_bundle(url_or_id)
        aid = int(bundle["aid"])
        state, _ = await self.auth.ensure_fresh_session()

        mode = 2 if sort.lower() in ("latest", "time", "new") else 3
        limit = max(1, min(limit, 50))

        def _format_reply(r: dict[str, Any], *, with_sub: bool) -> dict[str, Any]:
            member = r.get("member") or {}
            content = (r.get("content") or {}).get("message") or ""
            item: dict[str, Any] = {
                "rpid": int(r.get("rpid") or 0),
                "author": str(member.get("uname") or ""),
                "time": _fmt_unix(r.get("ctime")),
                "likes": int(r.get("like") or 0),
                "reply_count": int(r.get("rcount") or 0),
                "content": str(content).strip(),
            }
            if with_sub:
                subs = r.get("replies") or []
                item["top_replies"] = [
                    _format_reply(sub, with_sub=False)
                    for sub in subs[:replies_per_comment]
                ]
            return item

        async with await self._build_authed_client(state, timeout=20.0) as client:
            pinned: list[dict[str, Any]] = []
            comments: list[dict[str, Any]] = []
            seen_rpids: set[int] = set()
            next_offset = ""
            max_pages = 3

            for page_idx in range(max_pages):
                params: dict[str, Any] = {
                    "oid": aid,
                    "type": 1,
                    "mode": mode,
                    "pagination_str": json.dumps({"offset": next_offset}, separators=(",", ":")),
                    "plat": 1,
                    "seek_rpid": "",
                    "web_location": "1315875",
                }
                res = await self._wbi_get(
                    client, "https://api.bilibili.com/x/v2/reply/wbi/main", params
                )
                if res.get("code") != 0 and page_idx == 0:
                    fb = await client.get(
                        "https://api.bilibili.com/x/v2/reply",
                        params={"type": 1, "oid": aid, "sort": 0 if mode == 2 else 2, "ps": min(limit, 20), "pn": 1},
                    )
                    fb.raise_for_status()
                    res = fb.json()

                if res.get("code") != 0:
                    if page_idx == 0:
                        raise RuntimeError(
                            f"Bilibili comments API error (code={res.get('code')}): {res.get('message')}"
                        )
                    break

                data = res.get("data") or {}
                if page_idx == 0:
                    top_replies_raw = (data.get("top_replies") or []) or (
                        [data["upper"]["top"]] if (data.get("upper") or {}).get("top") else []
                    )
                    pinned = [
                        _format_reply(r, with_sub=include_replies)
                        for r in top_replies_raw
                        if r
                    ]

                raw_list = data.get("replies") or []
                if not raw_list:
                    break

                for r in raw_list:
                    rpid = int(r.get("rpid") or 0)
                    if rpid and rpid in seen_rpids:
                        continue
                    seen_rpids.add(rpid)
                    comments.append(_format_reply(r, with_sub=include_replies))
                    if len(comments) >= limit:
                        break

                if len(comments) >= limit:
                    break

                cursor_info = data.get("cursor") or {}
                if cursor_info.get("is_end"):
                    break
                next_offset = str(
                    (cursor_info.get("pagination_reply") or {}).get("next_offset") or ""
                )
                if not next_offset:
                    break

            # Bilibili's hot endpoint (mode=3) omits inline sub-replies; hydrate top ones on demand.
            if include_replies and replies_per_comment > 0:
                targets = [
                    c
                    for c in (pinned + comments)
                    if c.get("reply_count", 0) > 0 and not c.get("top_replies")
                ][:8]

                async def _hydrate_sub(item: dict[str, Any]) -> None:
                    try:
                        sub_resp = await client.get(
                            "https://api.bilibili.com/x/v2/reply/reply",
                            params={
                                "type": 1,
                                "oid": aid,
                                "root": item["rpid"],
                                "ps": replies_per_comment,
                                "pn": 1,
                            },
                        )
                        sub_json = sub_resp.json()
                        if sub_json.get("code") == 0:
                            subs = (sub_json.get("data") or {}).get("replies") or []
                            item["top_replies"] = [
                                _format_reply(s, with_sub=False)
                                for s in subs[:replies_per_comment]
                            ]
                    except Exception:
                        pass

                if targets:
                    await asyncio.gather(*(_hydrate_sub(t) for t in targets))

            return {
                "bvid": bundle["bvid"],
                "title": bundle["title"],
                "sort": "latest" if mode == 2 else "hot",
                "logged_in": state.is_logged_in,
                "total_reply_count": bundle["stats"]["reply"],
                "returned_count": len(comments),
                "pinned": pinned,
                "comments": comments,
                "note": (
                    ""
                    if state.is_logged_in
                    else "Anonymous mode may return fewer or older comments. Run bili_login for full latest comments."
                ),
            }

    async def _fetch_danmaku_entries(self, cid: int) -> list[tuple[float, str]]:
        """Download and parse raw danmaku XML entries for a video cid."""
        state = self.auth.load_state()
        async with self.auth.build_client(state, timeout=15.0) as client:
            resp = await client.get(f"https://comment.bilibili.com/{cid}.xml")
            resp.raise_for_status()
        return parse_danmaku_xml(resp.content)

    async def fetch_danmaku(
        self, url_or_id: str, *, page: int | None = None, limit: int = 80
    ) -> dict[str, Any]:
        """Fetch and evenly sample on-screen danmaku for a video part."""
        bundle = await self.fetch_video_bundle(url_or_id, page=page)
        cid = int(bundle["cid"])
        entries = await self._fetch_danmaku_entries(cid)

        total = len(entries)
        limit = max(1, min(limit, 200))
        if total > limit:
            step = (total - 1) / float(limit - 1)
            sampled = [entries[int(round(i * step))] for i in range(limit)]
        else:
            sampled = entries

        return {
            "bvid": bundle["bvid"],
            "part": bundle["part"],
            "total_danmaku": total,
            "sampled_count": len(sampled),
            "danmaku": [f"[{format_timestamp(sec)}] {txt}" for sec, txt in sampled],
        }

    async def _get_play_streams(
        self, client: httpx.AsyncClient, bvid: str, cid: int
    ) -> tuple[str | None, str | None]:
        """Fetch lightweight DASH video URL and audio URL via WBI playurl API."""
        res = await self._wbi_get(
            client,
            "https://api.bilibili.com/x/player/wbi/playurl",
            {"bvid": bvid, "cid": cid, "qn": 64, "fnval": 16, "fourk": 0},
        )
        if res.get("code") != 0:
            raise RuntimeError(
                f"Bilibili playurl API error (code={res.get('code')}): {res.get('message')}"
            )
        data = res.get("data") or {}
        dash = data.get("dash") or {}

        video_url: str | None = None
        audio_url: str | None = None

        videos = dash.get("video") or []
        if videos:
            # Pick a crisp but bandwidth-friendly stream (prefer 720p/480p avc1/hevc)
            videos_sorted = sorted(
                videos,
                key=lambda v: (
                    abs(int(v.get("height") or 720) - 720),
                    int(v.get("bandwidth") or 0),
                ),
            )
            video_url = videos_sorted[0].get("baseUrl") or videos_sorted[0].get("base_url")

        audios = dash.get("audio") or []
        if audios:
            audios_sorted = sorted(audios, key=lambda a: int(a.get("bandwidth") or 0))
            audio_url = audios_sorted[0].get("baseUrl") or audios_sorted[0].get("base_url")

        if not video_url and data.get("durl"):
            video_url = data["durl"][0].get("url")

        return video_url, audio_url

    async def extract_media(
        self,
        url_or_id: str,
        *,
        mode: str = "frames",
        timestamps: list[str | int | float] | None = None,
        start_time: str | int | float | None = None,
        duration_sec: float = 30.0,
        count: int = 6,
        page: int | None = None,
    ) -> dict[str, Any]:
        """Extract on-demand keyframes, storyboard grids, lightweight audio (.m4a), or short clips (.mp4)."""
        ffmpeg_bin = _find_ffmpeg()
        if not ffmpeg_bin:
            raise RuntimeError(
                "FFmpeg was not found on PATH. Install FFmpeg to use frame/audio/clip extraction."
            )

        bundle = await self.fetch_video_bundle(url_or_id, page=page)
        bvid = str(bundle["bvid"])
        cid = int(bundle["cid"])
        state, _ = await self.auth.ensure_fresh_session()

        async with self.auth.build_client(state, timeout=20.0) as client:
            video_url, audio_url = await self._get_play_streams(client, bvid, cid)

        cookie_line = f"Cookie: {state.cookie_header()}\r\n" if state.cookies else ""
        ff_headers = (
            f"Referer: https://www.bilibili.com/\r\n"
            f"User-Agent: {DEFAULT_USER_AGENT}\r\n"
            f"{cookie_line}"
        )

        out_dir = self.media_dir / f"{bvid}_p{bundle['part']}"
        out_dir.mkdir(parents=True, exist_ok=True)

        # Honor direct-first proxy policy for FFmpeg HTTP stream fetches too
        proxy_cfg = get_proxy_settings()
        ff_env = dict(os.environ)
        if proxy_cfg["mode"] == "direct":
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                ff_env.pop(k, None)
        elif proxy_cfg["proxy"]:
            ff_env["http_proxy"] = str(proxy_cfg["proxy"])
            ff_env["https_proxy"] = str(proxy_cfg["proxy"])

        if mode == "frames":
            if not video_url:
                raise RuntimeError("No playable video stream returned by Bilibili playurl API.")
            ts_list = [parse_timestamp(t) for t in (timestamps or [5.0])]
            ts_list = ts_list[:8]
            frames: list[dict[str, Any]] = []
            for sec in ts_list:
                out_jpg = out_dir / f"frame_{int(round(sec))}s.jpg"
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-headers",
                    ff_headers,
                    "-ss",
                    f"{sec:.2f}",
                    "-i",
                    video_url,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale='min(1280,iw)':-2",
                    "-q:v",
                    "3",
                    str(out_jpg),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, env=ff_env)
                if proc.returncode != 0 or not out_jpg.is_file():
                    raise RuntimeError(f"FFmpeg frame capture failed at {sec}s: {proc.stderr.strip()}")
                frames.append(
                    {
                        "seconds": sec,
                        "time": format_timestamp(sec),
                        "path": str(out_jpg),
                        "bytes": out_jpg.stat().st_size,
                    }
                )
            return {
                "bvid": bvid,
                "mode": "frames",
                "frames": frames,
                "hint": "Inspect any saved frame using read_file(Path=...) with ImageOptions.",
            }

        if mode == "audio":
            stream_url = audio_url or video_url
            if not stream_url:
                raise RuntimeError("No audio stream returned by Bilibili playurl API.")
            start_s = parse_timestamp(start_time) if start_time is not None else 0.0
            tag = f"audio_{int(round(start_s))}s" if start_time is not None else "audio_full"
            out_m4a = out_dir / f"{tag}.m4a"
            cmd = [ffmpeg_bin, "-y", "-loglevel", "error", "-headers", ff_headers]
            if start_time is not None:
                cmd += ["-ss", f"{start_s:.2f}"]
            cmd += ["-i", stream_url]
            if start_time is not None and duration_sec > 0:
                cmd += ["-t", f"{min(duration_sec, 600.0):.2f}"]
            cmd += ["-vn", "-c:a", "aac", "-b:a", "64k", str(out_m4a)]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=ff_env)
            if proc.returncode != 0 or not out_m4a.is_file():
                raise RuntimeError(f"FFmpeg audio extraction failed: {proc.stderr.strip()}")
            return {
                "bvid": bvid,
                "mode": "audio",
                "path": str(out_m4a),
                "bytes": out_m4a.stat().st_size,
                "hint": "Listen directly via read_file(Path=..., AudioOptions=...) without needing local Whisper.",
            }

        if mode == "clip":
            if not video_url:
                raise RuntimeError("No video stream returned by Bilibili playurl API.")
            start_s = parse_timestamp(start_time) if start_time is not None else 0.0
            dur_s = max(3.0, min(float(duration_sec), 120.0))
            out_mp4 = out_dir / f"clip_{int(round(start_s))}s_{int(round(dur_s))}s.mp4"
            cmd = [
                ffmpeg_bin,
                "-y",
                "-loglevel",
                "error",
                "-headers",
                ff_headers,
                "-ss",
                f"{start_s:.2f}",
                "-t",
                f"{dur_s:.2f}",
                "-i",
                video_url,
            ]
            if audio_url:
                cmd += [
                    "-headers",
                    ff_headers,
                    "-ss",
                    f"{start_s:.2f}",
                    "-t",
                    f"{dur_s:.2f}",
                    "-i",
                    audio_url,
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                ]
            cmd += [
                "-vf",
                "scale='min(960,iw)':-2",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-c:a",
                "aac",
                "-b:a",
                "64k",
                "-movflags",
                "+faststart",
                str(out_mp4),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=ff_env)
            if proc.returncode != 0 or not out_mp4.is_file():
                raise RuntimeError(f"FFmpeg clip extraction failed: {proc.stderr.strip()}")
            return {
                "bvid": bvid,
                "mode": "clip",
                "start_time": format_timestamp(start_s),
                "duration_sec": dur_s,
                "path": str(out_mp4),
                "bytes": out_mp4.stat().st_size,
                "hint": "Inspect this clip natively via read_file(Path=..., VideoOptions=...).",
            }

        if mode in ("storyboard", "peaks"):
            if not video_url:
                raise RuntimeError("No playable video stream returned by Bilibili playurl API.")
            tile_count = max(2, min(int(count), 9))
            total_dur = max(1.0, float(bundle.get("duration_sec") or 60.0))

            peaks_meta: list[dict[str, Any]] = []
            total_danmaku = 0
            win_start = 0.0
            if mode == "peaks":
                try:
                    dm_entries = await self._fetch_danmaku_entries(cid)
                except Exception:
                    dm_entries = []
                total_danmaku = len(dm_entries)
                peaks_meta = detect_danmaku_peaks(dm_entries, total_dur, count=tile_count)
                ts_list = [float(p["seconds"]) for p in peaks_meta]
            else:
                if start_time is not None:
                    win_start = min(parse_timestamp(start_time), max(0.0, total_dur - 1.0))
                    win_end = min(total_dur - 0.5, win_start + max(4.0, float(duration_sec)))
                else:
                    win_start = total_dur * 0.05 if total_dur > 20 else 0.5
                    win_end = (
                        total_dur * 0.95
                        if total_dur > 20
                        else max(win_start + 1.0, total_dur - 0.5)
                    )
                if win_end <= win_start:
                    win_end = min(total_dur, win_start + 1.0)
                step = (win_end - win_start) / float(tile_count - 1) if tile_count > 1 else 0.0
                ts_list = [round(win_start + i * step, 2) for i in range(tile_count)]

            tile_paths: list[tuple[int, float, Path]] = []
            for idx, sec in enumerate(ts_list):
                tile_jpg = out_dir / f"_tile_{mode}_{idx}_{int(round(sec))}s.jpg"
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-headers",
                    ff_headers,
                    "-ss",
                    f"{sec:.2f}",
                    "-i",
                    video_url,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=480:-2",
                    "-q:v",
                    "4",
                    str(tile_jpg),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, env=ff_env)
                if proc.returncode == 0 and tile_jpg.is_file():
                    tile_paths.append((idx, sec, tile_jpg))

            if not tile_paths:
                raise RuntimeError(f"FFmpeg failed to capture any frames for mode={mode!r}.")

            cols = 3 if len(tile_paths) >= 5 else 2
            rows = math.ceil(len(tile_paths) / cols)
            loaded_tiles: list[tuple[int, float, Image.Image]] = []
            try:
                for orig_idx, sec, p in tile_paths:
                    with Image.open(p) as im:
                        loaded_tiles.append((orig_idx, sec, im.convert("RGB")))

                tile_w = max(im.width for _, _, im in loaded_tiles)
                tile_h = max(im.height for _, _, im in loaded_tiles)
                pad = 8
                canvas_w = cols * tile_w + (cols + 1) * pad
                canvas_h = rows * tile_h + (rows + 1) * pad
                canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 22, 30))
                draw = ImageDraw.Draw(canvas)

                for grid_idx, (orig_idx, sec, tile_im) in enumerate(loaded_tiles):
                    r_idx, c_idx = divmod(grid_idx, cols)
                    x = pad + c_idx * (tile_w + pad)
                    y = pad + r_idx * (tile_h + pad)
                    canvas.paste(tile_im, (x, y))
                    if mode == "peaks" and orig_idx < len(peaks_meta):
                        pm = peaks_meta[orig_idx]
                        if pm["source"] == "danmaku_peak":
                            label = f"{format_timestamp(sec)}  #{pm['rank']} ({pm['danmaku_count']}dm)"
                            pill_bg = (159, 18, 57) if pm["rank"] <= 2 else (15, 23, 42)
                        else:
                            label = format_timestamp(sec)
                            pill_bg = (15, 23, 42)
                    else:
                        label = format_timestamp(sec)
                        pill_bg = (15, 23, 42)
                    box_w = max(58, len(label) * 7 + 16)
                    draw.rectangle([x + 6, y + 6, x + 6 + box_w, y + 28], fill=pill_bg)
                    draw.text((x + 13, y + 11), label, fill=(248, 250, 252))

                if mode == "peaks":
                    out_grid = out_dir / f"peaks_{len(loaded_tiles)}x.jpg"
                else:
                    out_grid = out_dir / f"storyboard_{int(round(win_start))}s_{len(loaded_tiles)}x.jpg"
                canvas.save(out_grid, format="JPEG", quality=86)
            finally:
                for _, _, p in tile_paths:
                    try:
                        p.unlink()
                    except OSError:
                        pass

            result: dict[str, Any] = {
                "bvid": bvid,
                "mode": mode,
                "grid": f"{cols}x{rows}",
                "timestamps": [format_timestamp(sec) for _, sec, _ in tile_paths],
                "path": str(out_grid),
                "bytes": out_grid.stat().st_size,
                "hint": (
                    "Inspect this danmaku-peak contact sheet via read_file(Path=...) to see the video's highest-engagement moments before zooming in with mode='frames'."
                    if mode == "peaks"
                    else "Inspect this single contact-sheet image via read_file(Path=...) to scan the video visually before zooming into specific timestamps with mode='frames'."
                ),
            }
            if mode == "peaks":
                captured_indices = {orig_idx for orig_idx, _, _ in tile_paths}
                result["total_danmaku"] = total_danmaku
                result["peaks"] = [
                    peaks_meta[i] for i in range(len(peaks_meta)) if i in captured_indices
                ]
            return result

        raise ValueError(
            f"Unsupported media mode: {mode!r}. Use 'frames', 'storyboard', 'peaks', 'audio', or 'clip'."
        )

    async def search_videos(
        self,
        keyword: str,
        *,
        sort: str = "relevance",
        limit: int = 10,
        page: int = 1,
    ) -> dict[str, Any]:
        """Search Bilibili videos via WBI-signed search API."""
        order_map = {
            "relevance": "totalrank",
            "totalrank": "totalrank",
            "latest": "pubdate",
            "pubdate": "pubdate",
            "views": "click",
            "click": "click",
            "danmaku": "dm",
            "dm": "dm",
            "favorites": "stow",
            "stow": "stow",
        }
        order = order_map.get(sort.strip().lower(), "totalrank")
        limit = max(1, min(int(limit), 30))
        page = max(1, int(page))

        state, _ = await self.auth.ensure_fresh_session()
        async with await self._build_authed_client(state, timeout=20.0) as client:
            res = await self._wbi_get(
                client,
                "https://api.bilibili.com/x/web-interface/wbi/search/type",
                {
                    "search_type": "video",
                    "keyword": keyword.strip(),
                    "order": order,
                    "page": page,
                    "page_size": limit,
                },
            )
            if res.get("code") != 0:
                raise RuntimeError(
                    f"Bilibili search API error (code={res.get('code')}): {res.get('message')}"
                )
            data = res.get("data") or {}
            raw_items = data.get("result") or []
            results: list[dict[str, Any]] = []
            for item in raw_items[:limit]:
                bvid = str(item.get("bvid") or "")
                desc = strip_html_tags(str(item.get("description") or ""))
                if len(desc) > 220:
                    desc = desc[:220] + "..."
                results.append(
                    {
                        "bvid": bvid,
                        "url": f"https://www.bilibili.com/video/{bvid}/" if bvid else str(item.get("arcurl") or ""),
                        "title": strip_html_tags(str(item.get("title") or "")),
                        "author": str(item.get("author") or ""),
                        "cover": _norm_cover(item.get("pic")),
                        "mid": int(item.get("mid") or 0),
                        "pubdate": _fmt_unix(item.get("pubdate")),
                        "duration": str(item.get("duration") or ""),
                        "views": int(item.get("play") or 0),
                        "favorites": int(item.get("favorites") or 0),
                        "comments": int(item.get("review") or 0),
                        "desc": desc,
                    }
                )
            return {
                "keyword": keyword.strip(),
                "sort": order,
                "page": page,
                "total_results": int(data.get("numResults") or len(results)),
                "returned_count": len(results),
                "results": results,
            }

    async def list_videos(
        self,
        *,
        source: str = "toview",
        target: str | int | None = None,
        sort: str = "latest",
        limit: int = 15,
        page: int = 1,
    ) -> dict[str, Any]:
        """Read-only feed reader for Watch Later (`toview`), Favorites (`fav`), or UP uploads (`user`)."""
        src = source.strip().lower()
        limit = max(1, min(int(limit), 30))
        page = max(1, int(page))
        state, _ = await self.auth.ensure_fresh_session()

        async with await self._build_authed_client(state, timeout=20.0) as client:
            if src == "history":
                if not state.is_logged_in:
                    raise RuntimeError("Watch History requires QR login. Run bili_login(action='start').")
                resp = await client.get(
                    "https://api.bilibili.com/x/web-interface/history/cursor",
                    params={"ps": min(limit, 30), "type": "archive"},
                )
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("code") != 0:
                    raise RuntimeError(
                        f"Bilibili history API error (code={payload.get('code')}): {payload.get('message')}"
                    )
                raw_list = (payload.get("data") or {}).get("list") or []
                items = []
                for entry in raw_list[:limit]:
                    h = entry.get("history") or {}
                    bvid = str(h.get("bvid") or "")
                    prog = int(entry.get("progress") or 0)
                    dur = int(entry.get("duration") or 0)
                    items.append(
                        {
                            "bvid": bvid,
                            "url": f"https://www.bilibili.com/video/{bvid}/" if bvid else "",
                            "title": str(entry.get("title") or ""),
                            "uploader": str(entry.get("author_name") or ""),
                            "cover": _norm_cover(entry.get("cover")),
                            "duration": format_timestamp(dur),
                            "progress_sec": prog,
                            "progress_text": "finished" if prog < 0 else format_timestamp(prog),
                            "watched_at": _fmt_unix(entry.get("view_at")),
                        }
                    )
                return {
                    "source": "history",
                    "returned_count": len(items),
                    "videos": items,
                }

            if src == "toview":
                if not state.is_logged_in:
                    raise RuntimeError("Watch Later (toview) requires QR login. Run bili_login(action='start').")
                resp = await client.get("https://api.bilibili.com/x/v2/history/toview/web")
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("code") != 0:
                    raise RuntimeError(
                        f"Bilibili toview API error (code={payload.get('code')}): {payload.get('message')}"
                    )
                raw_list = (payload.get("data") or {}).get("list") or []
                start = (page - 1) * limit
                sliced = raw_list[start : start + limit]
                items = []
                for v in sliced:
                    bvid = str(v.get("bvid") or "")
                    owner = v.get("owner") or {}
                    stat = v.get("stat") or {}
                    items.append(
                        {
                            "bvid": bvid,
                            "url": f"https://www.bilibili.com/video/{bvid}/" if bvid else "",
                            "title": str(v.get("title") or ""),
                            "uploader": str(owner.get("name") or ""),
                            "cover": _norm_cover(v.get("pic")),
                            "duration": format_timestamp(float(v.get("duration") or 0)),
                            "pubdate": _fmt_unix(v.get("pubdate")),
                            "added_at": _fmt_unix(v.get("add_at")),
                            "views": int(stat.get("view") or 0),
                        }
                    )
                return {
                    "source": "toview",
                    "total_count": len(raw_list),
                    "page": page,
                    "returned_count": len(items),
                    "videos": items,
                }

            if src == "user":
                if target is None or not str(target).strip():
                    raise ValueError("source='user' requires `target` (UP user UID or space.bilibili.com URL).")
                mid = parse_mid(target)
                order_map = {"latest": "pubdate", "pubdate": "pubdate", "views": "click", "click": "click", "favorites": "stow", "stow": "stow"}
                order = order_map.get(sort.strip().lower(), "pubdate")
                res = await self._wbi_get(
                    client,
                    "https://api.bilibili.com/x/space/wbi/arc/search",
                    {"mid": mid, "ps": limit, "pn": page, "order": order},
                )
                if res.get("code") != 0:
                    raise RuntimeError(
                        f"Bilibili user videos API error (code={res.get('code')}): {res.get('message')}"
                    )
                data = res.get("data") or {}
                vlist = ((data.get("list") or {}).get("vlist")) or []
                total_cnt = int((data.get("page") or {}).get("count") or len(vlist))
                items = []
                for v in vlist[:limit]:
                    bvid = str(v.get("bvid") or "")
                    items.append(
                        {
                            "bvid": bvid,
                            "url": f"https://www.bilibili.com/video/{bvid}/" if bvid else "",
                            "title": str(v.get("title") or ""),
                            "uploader": str(v.get("author") or ""),
                            "cover": _norm_cover(v.get("pic")),
                            "duration": str(v.get("length") or ""),
                            "pubdate": _fmt_unix(v.get("created")),
                            "views": int(v.get("play") or 0),
                            "comments": int(v.get("comment") or 0),
                        }
                    )
                return {
                    "source": "user",
                    "mid": mid,
                    "sort": order,
                    "total_count": total_cnt,
                    "page": page,
                    "returned_count": len(items),
                    "videos": items,
                }

            if src == "fav":
                if target is None or not str(target).strip():
                    if not state.is_logged_in or not state.mid:
                        raise RuntimeError("Listing your own favorite folders requires QR login (or pass a public folder media_id in `target`).")
                    resp = await client.get(
                        "https://api.bilibili.com/x/v3/fav/folder/created/list-all",
                        params={"up_mid": state.mid},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    if payload.get("code") != 0:
                        raise RuntimeError(
                            f"Bilibili fav folders API error (code={payload.get('code')}): {payload.get('message')}"
                        )
                    folders = (payload.get("data") or {}).get("list") or []
                    return {
                        "source": "fav_folders",
                        "total_folders": len(folders),
                        "folders": [
                            {
                                "media_id": int(f.get("id") or 0),
                                "title": str(f.get("title") or ""),
                                "media_count": int(f.get("media_count") or 0),
                            }
                            for f in folders
                        ],
                        "hint": "Pass any folder's `media_id` as `target` to list videos inside that folder.",
                    }

                media_id = parse_media_id(target)
                resp = await client.get(
                    "https://api.bilibili.com/x/v3/fav/resource/list",
                    params={"media_id": media_id, "ps": min(limit, 20), "pn": page, "platform": "web"},
                )
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("code") != 0:
                    raise RuntimeError(
                        f"Bilibili fav resource API error (code={payload.get('code')}): {payload.get('message')}"
                    )
                data = payload.get("data") or {}
                info = data.get("info") or {}
                medias = data.get("medias") or []
                items = []
                for m in medias[:limit]:
                    bvid = str(m.get("bvid") or m.get("bv_id") or "")
                    upper = m.get("upper") or {}
                    cnt = m.get("cnt_info") or {}
                    items.append(
                        {
                            "bvid": bvid,
                            "url": f"https://www.bilibili.com/video/{bvid}/" if bvid else "",
                            "title": str(m.get("title") or ""),
                            "uploader": str(upper.get("name") or ""),
                            "cover": _norm_cover(m.get("cover")),
                            "duration": format_timestamp(float(m.get("duration") or 0)),
                            "fav_time": _fmt_unix(m.get("fav_time")),
                            "views": int(cnt.get("play") or 0),
                        }
                    )
                return {
                    "source": "fav",
                    "media_id": media_id,
                    "folder_title": str(info.get("title") or ""),
                    "total_count": int(info.get("media_count") or len(items)),
                    "page": page,
                    "returned_count": len(items),
                    "videos": items,
                }

        raise ValueError(
            f"Unsupported list source: {source!r}. Use 'history', 'toview', 'fav', or 'user'."
        )

    async def export_markdown_note(
        self,
        url_or_id: str,
        *,
        page: int | None = None,
        include_comments: bool = True,
        comment_limit: int = 8,
    ) -> str:
        """Render a clean, Obsidian/Notion-ready Markdown note with metadata, chapters, transcript, and comments."""
        bundle = await self.fetch_video_bundle(url_or_id, page=page)
        title = bundle["title"].replace('"', "'")
        lines = [
            "---",
            f'title: "{title}"',
            f"bvid: {bundle['bvid']}",
            f"uploader: {bundle['uploader']}",
            f"pubdate: {bundle['pubdate']}",
            f"duration: {bundle['duration_text']}",
            f"url: {bundle['url']}",
            "---",
            "",
            f"# {bundle['title']}",
            "",
            f"- **UP 主**：{bundle['uploader']} · **发布时间**：{bundle['pubdate']} · **时长**：{bundle['duration_text']}",
            f"- **链接**：{bundle['url']}",
            f"- **字幕来源**：{bundle['subtitle_source']}",
            "",
        ]

        if bundle.get("desc"):
            lines += ["## 视频简介", "", bundle["desc"], ""]

        if bundle.get("ai_summary"):
            ai_sum = bundle["ai_summary"]
            lines += ["## B 站官方 AI 摘要", ""]
            if ai_sum.get("summary"):
                lines += [ai_sum["summary"], ""]
            for sec_item in ai_sum.get("outline") or []:
                lines.append(f"### `{sec_item['time']}` {sec_item['title']}")
                for pt in sec_item.get("points") or []:
                    lines.append(f"- `{pt['time']}` {pt['content']}")
                lines.append("")

        if bundle.get("chapters"):
            lines += ["## 章节导航", ""]
            for ch in bundle["chapters"]:
                lines.append(f"- `{ch['time']}` {ch['title']}")
            lines.append("")

        cues = bundle.get("cues") or []
        lines += ["## 完整字幕文稿", ""]
        if cues:
            for c in cues:
                lines.append(f"- `[{format_timestamp(c['start'])}]` {c['text']}")
        else:
            lines.append(bundle.get("subtitle_note") or "（该视频暂无可用字幕）")
        lines.append("")

        if include_comments:
            try:
                hot = await self.fetch_comments(url_or_id, sort="hot", limit=comment_limit)
                latest = await self.fetch_comments(url_or_id, sort="latest", limit=comment_limit)
                lines += ["## 精选热评", ""]
                for item in hot.get("pinned", []) + hot.get("comments", []):
                    lines.append(
                        f"- **{item['author']}**（{item['time']} · 👍 {item['likes']}）：{item['content'].replace(chr(10), ' ')}"
                    )
                lines += ["", "## 最新评论（时效与避坑参考）", ""]
                for item in latest.get("comments", []):
                    lines.append(
                        f"- **{item['author']}**（{item['time']}）：{item['content'].replace(chr(10), ' ')}"
                    )
                lines.append("")
            except Exception as exc:
                lines += ["## 评论区", "", f"（评论拉取失败：{exc}）", ""]

        return "\n".join(lines)

    async def doctor(self) -> dict[str, Any]:
        """Run end-to-end health check of auth, WBI reachability, FFmpeg, and local storage."""
        status = await self.auth.get_status(verify_remote=True)
        ffmpeg_path = _find_ffmpeg()
        wbi_ok = False
        wbi_err = ""
        try:
            async with self.auth.build_client(timeout=12.0) as client:
                await self.wbi.get_keys(client, force_refresh=True)
            wbi_ok = True
        except Exception as exc:
            wbi_err = str(exc)

        cache_files = list(self.cache_dir.glob("*.json"))
        media_files = [p for p in self.media_dir.rglob("*") if p.is_file()]
        media_bytes = sum(p.stat().st_size for p in media_files)
        proxy_cfg = get_proxy_settings()
        return {
            "data_dir": str(self.data_dir),
            "proxy_mode": proxy_cfg["mode"],
            "proxy_url": proxy_cfg["proxy"] or "",
            "auth": status,
            "wbi_keys_ok": wbi_ok,
            "wbi_error": wbi_err,
            "ffmpeg_path": ffmpeg_path or "",
            "ffmpeg_ok": bool(ffmpeg_path),
            "cached_videos": len(cache_files),
            "media_files": len(media_files),
            "media_mb": round(media_bytes / (1024 * 1024), 2),
        }
