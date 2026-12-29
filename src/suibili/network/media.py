"""Bounded anonymous CDN fetch. Only local, caller-owned paths leave this module."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urljoin, urlsplit

import httpx

from suibili import diagnostics
from suibili.contracts import SuiError

from . import Network, sidx
from .api import Api
from .resolvers import Track, _trusted, resolve

MAX_BYTES = 96 * 1024**2
_PROBE = 64 * 1024
_MAX_REDIRECTS = 3


def _redirect_target(response: httpx.Response, current: str) -> str | None:
    locations = response.headers.get_list("location")
    if response.status_code not in (301, 302, 303, 307, 308) or len(locations) != 1:
        return None
    location = locations[0]
    if (
        not location
        or len(location) > 16384
        or not location.isascii()
        or not location.isprintable()
        or any(char in location for char in (" ", "\\", "#"))
        or location.startswith("///")
    ):
        return None
    try:
        raw = urlsplit(location)
        if raw.scheme and not raw.netloc:
            return None
        target = urljoin(current, location)
        parts = urlsplit(target)
        if (
            parts.scheme != "https"
            or parts.username is not None
            or not parts.hostname
            or len(target) > 16384
            or parts.path != urlsplit(current).path
            or (parts.port not in (None, 443) and not _trusted(target))
        ):
            return None
    except ValueError:
        return None
    return target


class _Route:
    """Keep one bounded route per track, including the index and later byte ranges."""

    def __init__(self, track: Track):
        if not _trusted(track.url):
            raise SuiError("MEDIA_SOURCE_REJECTED")
        self.url = track.url
        self.backups = tuple(url for url in track.backups if _trusted(url))
        self.visited = {track.url}

    def redirect(self, response: httpx.Response) -> None:
        target = _redirect_target(response, self.url)
        if target is None:
            diagnostics.media_redirect("invalid")
            raise SuiError("MEDIA_SOURCE_REJECTED", reason="MEDIA_REDIRECT_INVALID")

        trusted = _trusted(target)
        kind = "trusted_cdn" if trusted else "external"
        if target in self.visited:
            diagnostics.media_redirect(kind)
            raise SuiError("MEDIA_SOURCE_REJECTED", reason="MEDIA_REDIRECT_LOOP")
        if len(self.visited) > _MAX_REDIRECTS:
            diagnostics.media_redirect(kind)
            raise SuiError("MEDIA_SOURCE_REJECTED", reason="MEDIA_REDIRECT_LIMIT")
        if not trusted:
            # Do not contact an external Location. Use only a prevalidated alternate
            # from the same representation and path, preferring another CDN host.
            current = urlsplit(self.url)
            target = min(
                (
                    u
                    for u in self.backups
                    if u not in self.visited and urlsplit(u).path == current.path
                ),
                key=lambda u: urlsplit(u).hostname == current.hostname,
                default=None,
            )
            if target is None:
                diagnostics.media_redirect(kind)
                raise SuiError("MEDIA_SOURCE_REJECTED", reason="MEDIA_REDIRECT_UNTRUSTED")
        diagnostics.media_redirect(kind, backup=not trusted)
        self.visited.add(target)
        self.url = target


@asynccontextmanager
async def _open_range(
    network: Network, route: _Route, headers: dict[str, str]
) -> AsyncIterator[httpx.Response]:
    while True:
        async with network._open("GET", route.url, headers=headers, timeout=60) as response:
            if not response.is_redirect:
                yield response
                return
            route.redirect(response)


def _size(response: httpx.Response, start: int, stop: int, total: int | None) -> tuple[int, int]:
    if response.status_code not in (200, 206):
        raise SuiError("HTTP_ERROR")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise SuiError("BAD_RESPONSE")
    length = response.headers.get("content-length")
    if length is not None and not re.fullmatch(r"[0-9]{1,18}", length):
        raise SuiError("BAD_RESPONSE")
    if response.status_code == 200:
        if start or "content-range" in response.headers:
            raise SuiError("BAD_RESPONSE")
        if not length:
            raise SuiError("MEDIA_TOO_LARGE")
        return int(length), int(length)

    match = re.fullmatch(
        r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18})",
        response.headers.get("content-range", ""),
    )
    if not match:
        raise SuiError("BAD_RESPONSE")
    left, right, size = map(int, match.groups())
    count = right + 1 - left
    if (
        left != start
        or right + 1 != min(stop, size)
        or total not in (None, size)
        or (length is not None and count != int(length))
    ):
        raise SuiError("BAD_RESPONSE")
    return count, size


async def _range(
    network: Network,
    url: str | _Route,
    sink: BinaryIO,
    budget: int,
    start: int,
    stop: int,
    total: int | None = None,
) -> tuple[int, int]:
    """Range bytes are never auto-decoded, trusted by length alone, or buffered in full."""
    headers = {"Range": f"bytes={start}-{stop - 1}", "Accept-Encoding": "identity"}
    route = _Route(Track(url)) if isinstance(url, str) else url
    async with _open_range(network, route, headers) as response:
        length, size = _size(response, start, stop, total)
        if length <= 0:
            raise SuiError("BAD_RESPONSE")
        if length > budget:
            raise SuiError("MEDIA_TOO_LARGE")
        written = 0
        async for chunk in response.aiter_bytes(chunk_size=65536):
            written += len(chunk)
            if written > length:
                raise SuiError("BAD_RESPONSE")
            try:
                sink.write(chunk)
            except OSError:
                raise SuiError("MEDIA_OUTPUT_ERROR") from None
        if written != length:
            raise SuiError("BAD_RESPONSE")
        return written, size


async def _download(
    network: Network,
    track: Track,
    sink: BinaryIO,
    budget: int,
    start_ms: int,
    end_ms: int,
    timestamps_ms: list[int] | None,
) -> int:
    if budget <= 0:
        raise SuiError("MEDIA_TOO_LARGE")
    probe = track.index_end if track.index_end and track.index_end <= 1024**2 else _PROBE
    route = _Route(track)
    received, total = await _range(network, route, sink, budget, 0, min(probe, budget))
    if received == total:
        return received
    sink.seek(0)
    header = sink.read(received)
    selected = sidx.select(header, total, start_ms, end_ms, timestamps_ms)
    if selected is None:
        if total > budget:
            raise SuiError("MEDIA_TOO_LARGE")
        await _range(network, route, sink, budget - received, received, total, total)
        return total

    # The original index's byte offsets are stale once intervening fragments are
    # omitted. Ignore that box; moof/tfdt still contain the absolute timestamps.
    sink.truncate(selected.ranges[0][0])
    sink.seek(selected.index + 4)
    sink.write(b"free")
    sink.seek(selected.ranges[0][0])
    for begin, end in selected.ranges:
        if begin < len(header):
            sink.write(header[begin:end])
            begin = min(end, len(header))
        if begin == end:
            continue
        if end - begin > budget - received:
            raise SuiError("MEDIA_TOO_LARGE")
        count, _ = await _range(network, route, sink, budget - received, begin, end, total)
        received += count
    return received


async def fetch_streams(
    api: Api,
    detail: dict,
    directory: Path,
    *,
    video: bool,
    audio: bool,
    resolver: str = "native",
    start_ms: int,
    end_ms: int,
    timestamps_ms: list[int] | None = None,
) -> dict:
    """Resolve one verified part. Caller owns the temporary directory on success."""
    if (
        type(start_ms) is not int
        or type(end_ms) is not int
        or not 0 <= start_ms <= end_ms
        or type(video) is not bool
        or type(audio) is not bool
        or not (video or audio)
        or (
            timestamps_ms is not None
            and (
                not isinstance(timestamps_ms, list)
                or len(timestamps_ms) > 32
                or any(type(t) is not int or not start_ms <= t <= end_ms for t in timestamps_ms)
            )
        )
    ):
        raise SuiError("INVALID_REQUEST")
    kinds = [kind for kind, required in (("video", video), ("audio", audio)) if required]
    diagnostics.stage("playurl")
    streams = await resolve(api, detail, kinds, resolver)
    diagnostics.stage("media_fetch")
    created = {}
    received = 0
    completed = False
    try:
        for kind, track in streams.items():
            path = directory / f"{kind}.m4s"
            with path.open("x+b") as sink:
                created[kind] = path
                received += await _download(
                    api._network,
                    track,
                    sink,
                    MAX_BYTES - received,
                    start_ms,
                    end_ms,
                    None if audio else timestamps_ms,
                )
        completed = True
        return {
            "video": created.get("video"),
            "audio": created.get("audio"),
            "bytes_received": received,
        }
    except OSError:
        raise SuiError("MEDIA_OUTPUT_ERROR") from None
    finally:
        if not completed:
            for path in created.values():
                path.unlink(missing_ok=True)
