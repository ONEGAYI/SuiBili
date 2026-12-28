"""Bounded anonymous CDN fetch. Only local, caller-owned paths leave this module."""

import re
from pathlib import Path
from typing import BinaryIO

import httpx

from suibili import diagnostics
from suibili.contracts import SuiError

from . import Network, sidx
from .api import Api
from .resolvers import Track, resolve

MAX_BYTES = 96 * 1024**2
_PROBE = 64 * 1024


def _size(response: httpx.Response, start: int, stop: int, total: int | None) -> tuple[int, int]:
    if response.is_redirect:
        raise SuiError("MEDIA_SOURCE_REJECTED")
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
    url: str,
    sink: BinaryIO,
    budget: int,
    start: int,
    stop: int,
    total: int | None = None,
) -> tuple[int, int]:
    """Range bytes are never auto-decoded, trusted by length alone, or buffered in full."""
    headers = {"Range": f"bytes={start}-{stop - 1}", "Accept-Encoding": "identity"}
    async with network._open("GET", url, headers=headers, timeout=60) as response:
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
    received, total = await _range(network, track.url, sink, budget, 0, min(probe, budget))
    if received == total:
        return received
    sink.seek(0)
    header = sink.read(received)
    selected = sidx.select(header, total, start_ms, end_ms, timestamps_ms)
    if selected is None:
        if total > budget:
            raise SuiError("MEDIA_TOO_LARGE")
        await _range(network, track.url, sink, budget - received, received, total, total)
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
        count, _ = await _range(network, track.url, sink, budget - received, begin, end, total)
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
