"""Synthetic HTTP ranges and locally generated, original fragment fixtures only."""

import asyncio
import json
import logging
import re
import shutil
import struct
import subprocess

import httpx
import pytest

from suibili import diagnostics
from suibili.contracts import SuiError
from suibili.network import Api, Network, media

pytestmark = pytest.mark.asyncio
BV = "BV1EygA6KExn"
DETAIL = {"bvid": BV, "cid": 42, "page": 2, "duration_sec": 30}
VIDEO = "https://upos.example.bilivideo.com/upgcxcode/42-1-64.m4s?token=private-video"
AUDIO = "https://cn-test.bilivideo.cn:4483/upgcxcode/42-1-30216.m4s?token=private-audio"
SELECTION = {"video": True, "audio": False, "start_ms": 18200, "end_ms": 19500}
NAV = {
    "code": -101,
    "data": {
        "wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        }
    },
}


def dash(video=VIDEO, audio=AUDIO):
    return {
        "video": [{"baseUrl": video, "height": 720, "bandwidth": 1000}],
        "audio": [{"base_url": audio, "bandwidth": 400}],
    }


def mock_api(streams, media_handler, *, code=0, anonymous=False):
    def handle(req):
        assert req.method == "GET"
        if req.url.host == "api.bilibili.com":
            if req.url.path == "/x/web-interface/nav":
                assert "cookie" not in req.headers
                return httpx.Response(200, json=NAV)
            assert req.url.path == "/x/player/wbi/playurl"
            assert req.url.params["bvid"] == BV and req.url.params["cid"] == "42"
            assert "w_rid" in req.url.params
            assert req.headers.get("cookie") == (None if anonymous else "SESSDATA=fake")
            return httpx.Response(200, json={"code": code, "data": {"dash": streams}})
        assert "cookie" not in req.headers and "authorization" not in req.headers
        assert req.headers["range"].startswith("bytes=")
        return media_handler(req)

    cookies = {} if anonymous else {"SESSDATA": "fake", "bili_jct": "unused"}
    return Api(Network(transport=httpx.MockTransport(handle)), cookies)


def forbidden(_):
    pytest.fail("unexpected network request")


def ranged(req, content):
    first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", req.headers["range"]).groups())
    end = min(len(content), last + 1)
    assert first < end
    return httpx.Response(
        206,
        content=content[first:end],
        headers={"Content-Range": f"bytes {first}-{end - 1}/{len(content)}"},
    )


async def test_video_only_chooses_light_720_and_keeps_secrets_local(tmp_path, caplog):
    streams = dash()
    streams["video"] += [
        {"baseUrl": "https://x.bilivideo.com/larger.m4s", "height": 1080, "bandwidth": 3000},
        {"baseUrl": "https://x.bilivideo.com/same.m4s", "height": 720, "bandwidth": 2000},
    ]
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return ranged(req, b"short-fake-video")

    with caplog.at_level(logging.DEBUG):
        result = await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
    assert seen == [VIDEO]
    assert result["video"].read_bytes() == b"short-fake-video"
    assert result["audio"] is None
    assert result["bytes_received"] == 16
    assert "private-video" not in str(result) + caplog.text


async def test_preflight_selects_safe_backup_in_same_representation_only(tmp_path):
    streams = dash("https://edge.example.org:4483/v.m4s", "https://edge.bilivideo.cn:8083/a.m4s")
    streams["video"][0]["backupUrl"] = ["http://bad.bilivideo.com/v.m4s", VIDEO]
    streams["audio"][0]["backup_url"] = [None, AUDIO]
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return httpx.Response(200, content=b"track")

    result = await media.fetch_streams(
        mock_api(streams, handle), DETAIL, tmp_path, **dict(SELECTION, audio=True)
    )
    assert seen == [VIDEO, AUDIO]
    assert result["bytes_received"] == 10


async def test_backup_is_not_used_after_a_denied_request(tmp_path):
    streams = dash()
    streams["video"][0]["backupUrl"] = ["https://backup.bilivideo.com/v.m4s"]
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return httpx.Response(403)

    with pytest.raises(SuiError, match="^ACCESS_DENIED$"):
        await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
    assert seen == [VIDEO]


async def test_untrusted_backups_do_not_cross_identity_or_drm_boundary(tmp_path):
    streams = dash("https://example.org/v.m4s")
    streams["video"][0]["backup_url"] = ["https://edge.bilivideo.cn:8083/v.m4s"]
    streams["video"].extend(
        [
            {"baseUrl": VIDEO, "height": 1080, "has_drm": True},
            {"baseUrl": VIDEO, "height": 1080, "cid": 43},
            {"baseUrl": VIDEO, "height": 1080, "bvid": "BV1EygA6KExm"},
            {"baseUrl": AUDIO, "height": 1080, "mime_type": "audio/mp4"},
        ]
    )
    with pytest.raises(SuiError, match="^MEDIA_SOURCE_REJECTED$"):
        await media.fetch_streams(mock_api(streams, forbidden), DETAIL, tmp_path, **SELECTION)


async def test_native_preflight_ranks_only_safe_representations(tmp_path):
    v = "https://edge.bilivideo.cn:8082/v.m4s"
    a = "https://edge.bilivideo.cn:8082/a.m4s"
    streams = dash("https://edge.example.org:4483/v.m4s", "https://edge.example.org:4483/a.m4s")
    streams["video"].extend(
        [
            {"base_url": VIDEO, "height": 720, "drm_tech_type": 1},
            {"base_url": v, "height": 480},
        ]
    )
    streams["audio"].append({"baseUrl": a, "bandwidth": 500})
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return httpx.Response(200, content=b"track")

    await media.fetch_streams(
        mock_api(streams, handle), DETAIL, tmp_path, **dict(SELECTION, audio=True)
    )
    assert seen == [v, a]


async def test_audio_only_uses_separate_low_bandwidth_track(tmp_path):
    streams = dash()
    streams["audio"].insert(0, {"baseUrl": "https://x.bilivideo.com/hq.m4s", "bandwidth": 10000})

    def handle(req):
        assert str(req.url) == AUDIO
        return httpx.Response(200, content=b"audio")

    options = dict(SELECTION, audio=True, video=False)
    res = await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **options)
    assert res["audio"].read_bytes() == b"audio"
    assert res["video"] is None and res["bytes_received"] == 5


@pytest.mark.parametrize(
    "url",
    [
        "http://a.bilivideo.com/video.m4s",
        "https://example.org/video.m4s",
        "https://a.bilivideo.com.example.org/video.m4s",
        "https://x@a.bilivideo.com/video.m4s",
        "https://127.0.0.1/video.m4s",
        "https://a.bilivideo.cn:9001/video.m4s",
        "https://a.bilivideo.com:8082/video.m4s",
        "http://a.bilivideo.cn:8082/video.m4s",
        "https://a.mountaintoys.cn:4483/video.m4s",
        "file:///clip",
        "https://a.bilivideo.com/stream.m3u8",
    ],
)
async def test_untrusted_source_is_not_requested(tmp_path, url):
    with pytest.raises(SuiError, match="^MEDIA_SOURCE_REJECTED$"):
        await media.fetch_streams(
            mock_api(dash(video=url), forbidden), DETAIL, tmp_path, **SELECTION
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "status,code",
    [
        (302, "MEDIA_SOURCE_REJECTED"),
        (403, "ACCESS_DENIED"),
        (429, "RATE_LIMITED"),
    ],
)
async def test_untrusted_redirect_or_access_error_stops(tmp_path, status, code):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(status, headers={"Location": "https://example.org/"})

    with pytest.raises(SuiError, match=f"^{code}$"):
        await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert len(calls) == 1 and not list(tmp_path.iterdir())


MIRROR = VIDEO.replace("upos.example", "mirror")
EXTERNAL = VIDEO.replace("upos.example.bilivideo.com", "dispatch.example.org")


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_media_redirect_preserves_range_and_pins_final_url(tmp_path, status):
    streams, data = indexed_pair(0)
    seen = []

    def handle(req):
        seen.append((str(req.url), req.headers["range"]))
        assert req.headers["accept-encoding"] == "identity"
        if len(seen) == 1:
            return httpx.Response(status, headers={"Location": MIRROR, "Set-Cookie": "secret=x"})
        if len(seen) == 2:
            return httpx.Response(307, headers={"Location": "?final=1"})
        return ranged(req, data)

    result = await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
    final = MIRROR.split("?")[0] + "?final=1"
    assert [u for u, _ in seen] == [VIDEO, MIRROR, final, final]
    assert [r for _, r in seen[:3]] == ["bytes=0-51"] * 3
    assert seen[3][1].startswith("bytes=52-")
    assert result["video"].read_bytes() == data
    assert result["bytes_received"] == len(data)


async def test_external_dispatch_uses_only_verified_same_track_backup(tmp_path):
    streams = dash()
    streams["video"][0]["backupUrl"] = [
        VIDEO,
        VIDEO.replace("private-video", "same-dispatcher"),
        EXTERNAL,
        MIRROR.replace("64.m4s", "other.m4s"),
        MIRROR,
    ]
    seen = []

    def handle(req):
        seen.append(str(req.url))
        if str(req.url) == VIDEO:
            return httpx.Response(302, headers={"Location": EXTERNAL})
        return ranged(req, b"original")

    with diagnostics.operation(tmp_path, "media"):
        result = await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
        diagnostics.stage("ffmpeg")
    assert seen == [VIDEO, MIRROR]
    assert result["video"].read_bytes() == b"original"
    row = diagnostics.recent(tmp_path)[-1]
    assert row["media_redirects"] == 1 and row["media_backups"] == 1
    assert row["media_redirect_target"] == "external"
    assert "example.org" not in str(row) and "private" not in str(row)


async def test_range_never_opens_an_external_start_or_forged_backup(tmp_path):
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return httpx.Response(302, headers={"Location": EXTERNAL})

    network = Network(transport=httpx.MockTransport(handle))
    with (tmp_path / "test").open("w+b") as sink:
        with pytest.raises(SuiError, match="^MEDIA_SOURCE_REJECTED$"):
            await media._range(network, EXTERNAL, sink, 16, 0, 16)
        assert not seen
        track = media.Track(VIDEO, backups=(EXTERNAL,))
        with pytest.raises(SuiError, match="^MEDIA_SOURCE_REJECTED$"):
            await media._download(network, track, sink, 16, 0, 1000, None)
    assert seen == [VIDEO]


@pytest.mark.parametrize(
    "status,code", [(403, "ACCESS_DENIED"), (412, "RATE_LIMITED"), (429, "RATE_LIMITED")]
)
async def test_redirect_never_retries_denial_or_rate_limit(tmp_path, status, code):
    streams = dash()
    streams["video"][0]["backup_url"] = [VIDEO.replace("upos.example", "unused")]
    seen = []

    def handle(req):
        seen.append(str(req.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": MIRROR})
        return httpx.Response(status)

    with pytest.raises(SuiError, match=f"^{code}$"):
        await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
    assert seen == [VIDEO, MIRROR] and not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "locations,reason",
    [
        ([], "MEDIA_REDIRECT_INVALID"),
        ([MIRROR, EXTERNAL], "MEDIA_REDIRECT_INVALID"),
        (["http://mirror.bilivideo.com/a.m4s"], "MEDIA_REDIRECT_INVALID"),
        ([MIRROR.replace(".com/", ".com:9000/")], "MEDIA_REDIRECT_INVALID"),
        ([MIRROR.replace("https://", "https://user@")], "MEDIA_REDIRECT_INVALID"),
        ([MIRROR + "#fragment"], "MEDIA_REDIRECT_INVALID"),
        (["https://[bad"], "MEDIA_REDIRECT_INVALID"),
        ([MIRROR.replace("64.m4s", "other.m4s")], "MEDIA_REDIRECT_INVALID"),
        ([EXTERNAL], "MEDIA_REDIRECT_UNTRUSTED"),
        ([VIDEO], "MEDIA_REDIRECT_LOOP"),
    ],
)
async def test_redirect_requires_single_safe_location_on_every_hop(tmp_path, locations, reason):
    seen = []

    def handle(req):
        seen.append(str(req.url))
        targets = [MIRROR] if len(seen) == 1 else locations
        return httpx.Response(302, headers=[("Location", u) for u in targets])

    with pytest.raises(SuiError, match="^MEDIA_SOURCE_REJECTED$") as exc:
        with diagnostics.operation(tmp_path, "media"):
            await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert exc.value.reason == reason
    row = diagnostics.recent(tmp_path)[-1]
    assert row["reason"] == reason and row["media_redirects"] == 2
    assert row["http_status"] == 302 and "private" not in str(row)
    assert seen == [VIDEO, MIRROR] and not (tmp_path / "video.m4s").exists()


async def test_redirect_chain_has_hard_limit_and_never_reads_redirect_bodies(tmp_path):
    seen = []
    closed = []

    class Unread(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("redirect body must not be read")
            yield b""

        async def aclose(self):
            closed.append(True)

    def handle(req):
        assert len(closed) == len(seen)
        seen.append(str(req.url))
        assert len(seen) <= 4
        return httpx.Response(302, headers={"Location": f"?next={len(seen)}"}, stream=Unread())

    with pytest.raises(SuiError) as exc:
        await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert exc.value.reason == "MEDIA_REDIRECT_LIMIT"
    assert len(closed) == 4 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("status,code", [(200, "MEDIA_TOO_LARGE"), (206, "BAD_RESPONSE")])
async def test_redirect_still_checks_final_budget_and_range(tmp_path, monkeypatch, status, code):
    monkeypatch.setattr(media, "MAX_BYTES", 5)

    def handle(req):
        if str(req.url) == VIDEO:
            return httpx.Response(302, headers={"Location": MIRROR})
        if status == 206:
            return httpx.Response(206, headers={"Content-Range": "bytes 1-5/6"}, content=b"wrong")
        return httpx.Response(200, content=b"larger")

    with pytest.raises(SuiError, match=f"^{code}$"):
        await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert not list(tmp_path.iterdir())


async def test_playurl_failure_does_not_switch_resolver(tmp_path):
    with pytest.raises(SuiError, match="^RATE_LIMITED$"):
        await media.fetch_streams(
            mock_api(dash(), forbidden, code=-352), DETAIL, tmp_path, **SELECTION
        )


async def test_missing_separate_audio_does_not_pull_video(tmp_path):
    with pytest.raises(SuiError, match="^MEDIA_UNAVAILABLE$"):
        await media.fetch_streams(
            mock_api({"video": dash()["video"]}, forbidden),
            DETAIL,
            tmp_path,
            **dict(SELECTION, audio=True),
        )


@pytest.mark.parametrize(
    "status,headers,code",
    [
        (200, {}, "MEDIA_TOO_LARGE"),
        (200, {"Content-Length": str(97 * 1024**2)}, "MEDIA_TOO_LARGE"),
        (206, {"Content-Range": "bytes 1-2/3"}, "BAD_RESPONSE"),
        (206, {"Content-Range": "bytes 0-2/*"}, "BAD_RESPONSE"),
        (206, {"Content-Range": "bytes 0-2/3", "Content-Encoding": "gzip"}, "BAD_RESPONSE"),
    ],
)
async def test_unbounded_or_inconsistent_size_stops_before_reading(tmp_path, status, headers, code):
    class RejectRead(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("should not read unapproved stream")
            yield b""

    def handle(req):
        return httpx.Response(status, headers=headers, stream=RejectRead())

    with pytest.raises(SuiError, match=f"^{code}$"):
        await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert not list(tmp_path.iterdir())


async def test_combined_tracks_share_one_budget_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "MAX_BYTES", 20)

    def handle(req):
        return httpx.Response(200, content=b"x" * 12)

    with pytest.raises(SuiError, match="^MEDIA_TOO_LARGE$"):
        await media.fetch_streams(
            mock_api(dash(), handle), DETAIL, tmp_path, **dict(SELECTION, audio=True)
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("error", [asyncio.CancelledError, httpx.ReadTimeout])
async def test_mid_stream_cleanup_including_other_tracks(tmp_path, error):
    class Interrupt(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise error("private-audio")

    def handle(req):
        if str(req.url) == VIDEO:
            return httpx.Response(200, content=b"video")
        return httpx.Response(200, headers={"Content-Length": "100"}, stream=Interrupt())

    expected = asyncio.CancelledError if error is asyncio.CancelledError else SuiError
    with pytest.raises(expected) as exc:
        await media.fetch_streams(
            mock_api(dash(), handle), DETAIL, tmp_path, **dict(SELECTION, audio=True)
        )
    assert not list(tmp_path.iterdir())
    if error is httpx.ReadTimeout:
        assert "private" not in str(exc.value)


async def test_short_or_oversent_body_is_rejected(tmp_path):
    def handle(req):
        return httpx.Response(200, headers={"Content-Length": "3"}, content=b"bad-body")

    with pytest.raises(SuiError, match="^BAD_RESPONSE$"):
        await media.fetch_streams(mock_api(dash(), handle), DETAIL, tmp_path, **SELECTION)
    assert not list(tmp_path.iterdir())


async def test_yt_dlp_is_anonymous_metadata_only(tmp_path, monkeypatch):
    class Process:
        returncode = 0
        stdout = asyncio.StreamReader()

        async def wait(self):
            return 0

    info = {
        "id": BV + "_p2",
        "formats": [
            {
                "url": "https://edge.mountaintoys.cn:4483/v.m4s",
                "acodec": "none",
                "vcodec": "avc1",
                "ext": "mp4",
                "height": 720,
                "tbr": 120,
            },
            {
                "url": VIDEO,
                "acodec": "none",
                "vcodec": "avc1",
                "ext": "mp4",
                "height": 720,
                "has_drm": True,
                "tbr": 100,
            },
            {
                "url": "https://edge.bilivideo.cn:8082/v.m4s",
                "acodec": "none",
                "vcodec": "avc1",
                "ext": "mp4",
                "height": 720,
                "tbr": 450,
            },
            {"url": AUDIO, "acodec": "mp4a", "vcodec": "none", "ext": "m4a", "tbr": 55},
        ],
    }
    Process.stdout.feed_data(json.dumps(info).encode())
    Process.stdout.feed_eof()
    calls = []

    async def spawn(*argv, **kwargs):
        calls.append(argv)
        assert argv[-1] == f"https://www.bilibili.com/video/{BV}/?p=2"
        assert {
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-cookies",
            "--no-cache-dir",
            "--dump-single-json",
            "--no-playlist",
        } <= set(argv)
        assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
        assert "SUIBILI_HOME" not in kwargs["env"]
        assert "private" not in str(argv)
        return Process()

    monkeypatch.setattr(shutil, "which", lambda _: "yt-dlp.exe")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    def handle(req):
        assert (
            str(req.url) == "https://edge.bilivideo.cn:8082/v.m4s" and "cookie" not in req.headers
        )
        return httpx.Response(200, content=b"short")

    api = Api(Network(transport=httpx.MockTransport(handle)))
    result = await media.fetch_streams(api, DETAIL, tmp_path, resolver="yt-dlp", **SELECTION)
    assert len(calls) == 1 and result["video"].read_bytes() == b"short"


@pytest.mark.parametrize("change", [{"bvid": "not a video"}, {"page": -1}, {"cid": False}])
async def test_unverified_identity_stops_before_resolver(tmp_path, change, monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: pytest.fail("spawn"))
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await media.fetch_streams(
            mock_api(dash(), forbidden, anonymous=True),
            {**DETAIL, **change},
            tmp_path,
            resolver="yt-dlp",
            **SELECTION,
        )


def indexed_pair(origin_ms):
    """Two local SIDX boxes, each describing only its own subsegment."""

    def box(start, length):
        return struct.pack(
            ">I4sIIIQQHHIII",
            52,
            b"sidx",
            1 << 24,
            1,
            90000,
            start * 90,
            0,
            0,
            1,
            512,
            length * 90,
            0,
        )

    first = box(origin_ms, 1000)
    data = first + b"a" * 512 + box(origin_ms + 1000, 9000) + b"b" * 512
    streams = dash()
    streams["video"][0]["SegmentBase"] = {"indexRange": f"0-{len(first) - 1}"}
    return streams, data


@pytest.mark.parametrize(
    "origin,start,end,marks",
    [
        (0, 0, 10_000, None),  # A continuous clip extends past the first index.
        (0, 500, 9001, [500, 9000]),  # A hit on the first point must not hide the second.
        (0, 1000, 1001, [1000]),  # Index end is exclusive for a single frame.
        (0, 1250, 1300, None),  # Only pre-roll overlaps.
        (100, 0, 1, [0]),  # Only post-roll overlaps.
        (100, 50, 501, None),  # The beginning of the interval is not covered.
    ],
)
async def test_incomplete_index_requires_bounded_full_track(tmp_path, origin, start, end, marks):
    streams, data = indexed_pair(origin)
    result = await media.fetch_streams(
        mock_api(streams, lambda req: ranged(req, data)),
        DETAIL,
        tmp_path,
        video=True,
        audio=False,
        start_ms=start,
        end_ms=end,
        timestamps_ms=marks,
    )
    assert result["bytes_received"] == len(data)
    assert result["video"].read_bytes() == data


async def test_incomplete_index_fails_before_over_budget_tail(tmp_path, monkeypatch):
    streams, data = indexed_pair(0)
    monkeypatch.setattr(media, "MAX_BYTES", len(data) - 1)
    seen = []

    def handle(req):
        seen.append(req.headers["range"])
        return ranged(req, data)

    with pytest.raises(SuiError, match="^MEDIA_TOO_LARGE$"):
        await media.fetch_streams(
            mock_api(streams, handle),
            DETAIL,
            tmp_path,
            video=True,
            audio=False,
            start_ms=0,
            end_ms=10_000,
        )
    assert seen == ["bytes=0-51"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("marks", [None, [0, 999]])
async def test_exact_index_end_does_not_require_padding_coverage(tmp_path, marks):
    streams, data = indexed_pair(0)
    result = await media.fetch_streams(
        mock_api(streams, lambda req: ranged(req, data)),
        DETAIL,
        tmp_path,
        video=True,
        audio=False,
        start_ms=0,
        end_ms=1000,
        timestamps_ms=marks,
    )
    assert result["bytes_received"] == 52 + 512


async def test_indexed_ranges_use_requested_time_not_whole_video(tmp_path):
    init = struct.pack(">I4s", 8, b"ftyp")
    boxes = [bytes([i]) * 10000 for i in range(30)]
    sidx = struct.pack(
        ">I4sIIIIIHH", 32 + 12 * len(boxes), b"sidx", 0, 1, 1000, 0, 0, 0, len(boxes)
    ) + b"".join(struct.pack(">III", len(b), 1000, 0) for b in boxes)
    index_end = len(init) + len(sidx)
    content = init + sidx + b"".join(boxes)
    streams = dash()
    streams["video"][0]["SegmentBase"] = {"indexRange": f"{len(init)}-{index_end - 1}"}
    seen = []

    def handle(req):
        seen.append(req.headers["range"])
        return ranged(req, content)

    result = await media.fetch_streams(mock_api(streams, handle), DETAIL, tmp_path, **SELECTION)
    output = result["video"].read_bytes()
    assert seen[0] == f"bytes=0-{index_end - 1}"
    assert boxes[18] in output and boxes[19] in output and boxes[0] in output
    assert boxes[10] not in output and boxes[26] not in output
    assert result["bytes_received"] < len(content) // 3


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires local FFmpeg")
@pytest.mark.parametrize("case", ["video", "audio", "sparse"])
async def test_discontinuous_fragment_seek_matches_original(tmp_path, case):
    # Original local test patterns: no external media or account.
    track = "video" if case == "sparse" else case
    source = tmp_path / "fixture.mp4"
    ffmpeg = [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    is_video = track == "video"
    signal = (
        [
            "testsrc2=size=160x96:rate=10:duration=30",
            "-c:v",
            "libx264",
            "-g",
            "10",
            "-sc_threshold",
            "0",
        ]
        if is_video
        else [
            "anoisesrc=sample_rate=16000:duration=30:seed=7",
            "-c:a",
            "aac",
            "-b:a",
            "48k",
            "-frag_duration",
            "1000000",
        ]
    )
    subprocess.run(
        [
            *ffmpeg,
            "-f",
            "lavfi",
            "-i",
            *signal,
            "-movflags",
            "+frag_keyframe+empty_moov+default_base_moof+global_sidx",
            str(source),
        ],
        timeout=15,
        check=True,
    )
    content = source.read_bytes()
    index = content.index(b"sidx") - 4
    end = index + int.from_bytes(content[index : index + 4], "big")
    streams = dash()
    streams[track][0]["segment_base"] = {"index_range": f"{index}-{end - 1}"}
    api = mock_api(streams, lambda req: ranged(req, content))
    options = dict(SELECTION, video=is_video, audio=not is_video)
    if case == "sparse":
        options.update(timestamps_ms=[29999, 18200, 120, 18200], start_ms=120, end_ms=30000)
    result = await media.fetch_streams(api, DETAIL, tmp_path, **options)
    assert result["bytes_received"] < len(content) // 2

    def decode(path, stamp):
        args = ["-frames:v", "1", "-f", "rawvideo"] if is_video else ["-t", "0.1", "-f", "s16le"]
        if case == "sparse":
            args = ["-vf", "fps=1:start_time=0:round=up:eof_action=pass", *args]
        return subprocess.run(
            [
                *ffmpeg,
                *(["-noaccurate_seek"] if case == "sparse" else []),
                "-ss",
                f"{stamp / 1000:.3f}",
                "-f",
                "mov",
                "-protocol_whitelist",
                "file",
                "-i",
                str(path),
                *args,
                "pipe:1",
            ],
            capture_output=True,
            timeout=12,
            check=True,
        ).stdout

    for stamp in sorted(set(options.get("timestamps_ms", [18200]))):
        original = decode(source, stamp)
        selected = decode(result[track], stamp)
        assert original and len(original) == len(selected)
        assert original == selected


@pytest.mark.parametrize("marks", [[18199], [19501], [False], [18200] * 33])
async def test_sparse_points_must_be_within_window(tmp_path, marks):
    with pytest.raises(SuiError, match="^INVALID_REQUEST$"):
        await media.fetch_streams(
            mock_api(dash(), forbidden), DETAIL, tmp_path, **SELECTION, timestamps_ms=marks
        )
