"""Offline unit tests for native WBI playurl selection and Range-resuming stream downloader."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.core import (
    AudioCodecPreference,
    BiliHttpClient,
    CancelledError,
    CancelToken,
    MediaError,
    MediaMode,
    MediaRequest,
    ProgressEvent,
    QualityPreference,
    VideoCodecPreference,
    WbiSigner,
)
from bili_dl.media import playurl, stream


def _sample_play_info() -> dict[str, Any]:
    return {
        "dash": {
            "video": [
                {
                    "id": 120,
                    "baseUrl": "https://xy1x2x3x4xy.mcdn.bilivideo.cn/4k-hevc.m4s",
                    "backupUrl": ["https://upos-sz-mirrorhwo1.bilivideo.com/4k-hevc.m4s"],
                    "codecs": "hev1.1.6.L150.90",
                    "codecid": 12,
                    "width": 3840,
                    "height": 2160,
                    "bandwidth": 8_000_000,
                },
                {
                    "id": 80,
                    "baseUrl": "https://upos-sz-mirrorcoso1.bilivideo.com/1080-av1.m4s",
                    "backupUrl": [],
                    "codecs": "av01.0.08M.08",
                    "codecid": 13,
                    "width": 1920,
                    "height": 1080,
                    "bandwidth": 2_200_000,
                },
                {
                    "id": 80,
                    "baseUrl": "https://upos-sz-estgoss.bilivideo.com/1080-avc.m4s",
                    "backupUrl": [],
                    "codecs": "avc1.640032",
                    "codecid": 7,
                    "width": 1920,
                    "height": 1080,
                    "bandwidth": 3_000_000,
                },
                {
                    "id": 64,
                    "baseUrl": "https://upos-sz-estgoss.bilivideo.com/720-avc.m4s",
                    "backupUrl": [],
                    "codecs": "avc1.64001f",
                    "codecid": 7,
                    "width": 1280,
                    "height": 720,
                    "bandwidth": 1_200_000,
                },
            ],
            "audio": [
                {
                    "id": 30280,
                    "baseUrl": "https://xy9x9x9x9xy.mcdn.bilivideo.cn/aac192.m4s",
                    "backupUrl": ["https://upos-sz-estgoss.bilivideo.com/aac192.m4s"],
                    "codecs": "mp4a.40.2",
                    "bandwidth": 192_000,
                },
                {
                    "id": 30216,
                    "baseUrl": "https://upos-sz-estgoss.bilivideo.com/aac64.m4s",
                    "backupUrl": [],
                    "codecs": "mp4a.40.2",
                    "bandwidth": 64_000,
                },
            ],
            "dolby": {
                "audio": [
                    {
                        "id": 30250,
                        "baseUrl": "https://upos-sz-estgoss.bilivideo.com/dolby.m4s",
                        "backupUrl": [],
                        "codecs": "ec-3",
                        "bandwidth": 384_000,
                    }
                ]
            },
            "flac": {
                "audio": {
                    "id": 30251,
                    "baseUrl": "https://xy2x2x2x2xy.mcdn.bilivideo.cn/flac.m4s",
                    "backupUrl": ["https://upos-sz-mirrorhwo1.bilivideo.com/flac.m4s"],
                    "codecs": "fLaC",
                    "bandwidth": 1_500_000,
                }
            },
        }
    }


def test_select_play_plan_quality_codec_and_cdn_ranking() -> None:
    info = _sample_play_info()

    # Best + ANY picks 4K video (UPOS promoted first) + FLAC audio (UPOS promoted first)
    best = playurl.select_play_plan(info, MediaRequest(mode=MediaMode.VIDEO))
    assert best.video is not None and best.audio is not None
    assert best.video.height == 2160
    assert best.video.urls[0].startswith("https://upos-sz-mirrorhwo1.bilivideo.com/")
    assert best.video.urls[-1].startswith("https://xy1x2x3x4xy.mcdn.bilivideo.cn/")
    assert best.audio.is_flac is True
    assert best.audio.urls[0].startswith("https://upos-sz-mirrorhwo1.bilivideo.com/")

    # 1080p + AV1 + AAC
    plan_1080 = playurl.select_play_plan(
        info,
        MediaRequest(
            mode=MediaMode.VIDEO,
            quality=QualityPreference.FHD_1080,
            vcodec=VideoCodecPreference.AV1,
            acodec=AudioCodecPreference.AAC,
        ),
    )
    assert plan_1080.video is not None and plan_1080.audio is not None
    assert plan_1080.video.codecid == 13
    assert plan_1080.audio.stream_id == 30280
    assert plan_1080.audio.urls[0].startswith("https://upos-sz-estgoss.bilivideo.com/")

    # 720p + requested AV1 (unavailable at 720p) soft-falls back to 720p AVC
    plan_720 = playurl.select_play_plan(
        info,
        MediaRequest(
            mode=MediaMode.VIDEO,
            quality=QualityPreference.HD_720,
            vcodec=VideoCodecPreference.AV1,
        ),
    )
    assert plan_720.video is not None
    assert plan_720.video.height == 720 and plan_720.video.codecid == 7

    # Audio-only skips video selection
    audio_only = playurl.select_play_plan(
        info, MediaRequest(mode=MediaMode.AUDIO, acodec=AudioCodecPreference.FLAC)
    )
    assert audio_only.video is None
    assert audio_only.audio is not None and audio_only.audio.is_flac is True


def test_select_play_plan_handles_single_durl_and_requests_fallback_for_multisegment() -> None:
    single_durl = {
        "format": "mp4720",
        "durl": [
            {
                "url": "https://xy1x1x1x1xy.mcdn.bilivideo.cn/single.mp4",
                "backup_url": ["https://upos-sz-estgoss.bilivideo.com/single.mp4"],
            }
        ],
    }
    plan = playurl.select_play_plan(single_durl, MediaRequest(mode=MediaMode.VIDEO))
    assert plan.single_file_urls[0] == "https://upos-sz-estgoss.bilivideo.com/single.mp4"
    assert plan.single_file_ext == "mp4"

    # Multi-segment legacy durl or empty dash must request compatibility fallback
    with pytest.raises(playurl.NativeFallbackRequired):
        playurl.select_play_plan(
            {"durl": [{"url": "https://a/1.flv"}, {"url": "https://a/2.flv"}]},
            MediaRequest(mode=MediaMode.VIDEO),
        )
    with pytest.raises(playurl.NativeFallbackRequired):
        playurl.select_play_plan({"dash": {"video": [], "audio": []}}, MediaRequest())


def test_fetch_play_info_signs_with_wbi_and_unwraps_data() -> None:
    seen_params: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                },
            )
        if request.url.path == "/x/player/wbi/playurl":
            seen_params.update(dict(request.url.params))
            return httpx.Response(200, json={"code": 0, "data": _sample_play_info()})
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        wbi = WbiSigner(http)
        data = playurl.fetch_play_info(wbi, bvid="BV1ra411d7xU", cid=12345)

    assert "dash" in data
    assert seen_params["bvid"] == "BV1ra411d7xU"
    assert seen_params["cid"] == "12345"
    assert seen_params["fnval"] == "4048"
    assert "w_rid" in seen_params and "wts" in seen_params


def test_download_stream_cookieless_cdn_failover_and_range_resume(tmp_path: Path) -> None:
    payload = b"0123456789" * 1024  # 10 KiB
    calls: list[tuple[str, dict[str, str]]] = []
    attempt_num = 0

    class PartialDropStream(httpx.SyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        def __iter__(self):
            yield self._data
            raise httpx.ReadError("simulated mid-stream disconnect")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt_num
        attempt_num += 1
        headers = {k.lower(): v for k, v in request.headers.items()}
        calls.append((request.url.host or "", headers))

        # First URL (primary UPOS) fails with 403 twice -> failover to second URL
        if request.url.host == "upos-fail.bilivideo.com":
            return httpx.Response(403, text="forbidden")

        # Second URL (backup UPOS): drops after 2048 bytes on first try, resumes via Range on retry
        if "range" not in headers:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(payload))},
                stream=PartialDropStream(payload[:2048]),
            )
        assert headers["range"] == "bytes=2048-"
        return httpx.Response(
            206,
            headers={
                "Content-Range": f"bytes 2048-{len(payload) - 1}/{len(payload)}",
                "Content-Length": str(len(payload) - 2048),
            },
            content=payload[2048:],
        )

    events: list[Any] = []
    dest = tmp_path / "video.m4s"
    with BiliHttpClient(
        cookies={"SESSDATA": "top-secret-cookie"},
        transport=httpx.MockTransport(handler),
    ) as http:
        res = stream.download_stream(
            http,
            [
                "https://upos-fail.bilivideo.com/v.m4s?upsig=SECRET",
                "https://upos-ok.bilivideo.com/v.m4s?upsig=SECRET2",
            ],
            dest,
            referer="https://www.bilibili.com/video/BV1ra411d7xU",
            label="视频流",
            on_event=events.append,
        )

    assert dest.read_bytes() == payload
    assert res.bytes_written == len(payload)
    assert res.used_url_index == 1
    assert res.used_fallback_cdn is True
    # 403 switches immediately to the backup CDN without wasting a second request on the 403 host.
    assert [host for host, _ in calls] == [
        "upos-fail.bilivideo.com",
        "upos-ok.bilivideo.com",
        "upos-ok.bilivideo.com",
    ]
    assert all("cookie" not in hdrs for _, hdrs in calls)
    assert any(isinstance(ev, ProgressEvent) and ev.completed == len(payload) for ev in events)


def test_download_stream_resets_partial_file_on_http_416(tmp_path: Path) -> None:
    payload = b"fresh-full-payload"
    dest = tmp_path / "stale.m4s"
    dest.write_bytes(b"stale-oversized-bytes-from-previous-attempt")
    seen_ranges: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen_ranges.append(rng)
        if rng is not None:
            return httpx.Response(416)
        return httpx.Response(200, headers={"Content-Length": str(len(payload))}, content=payload)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(http, ["https://upos-sz-estgoss.bilivideo.com/v.m4s"], dest)

    assert res.bytes_written == len(payload)
    assert dest.read_bytes() == payload
    assert seen_ranges == ["bytes=43-", None]


def test_download_stream_honors_cancel_and_redacts_errors(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with (
        BiliHttpClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200))) as http,
        pytest.raises(CancelledError),
    ):
        stream.download_stream(
            http,
            ["https://upos-sz-estgoss.bilivideo.com/a.m4s?upsig=LEAK"],
            tmp_path / "a.m4s",
            cancel=token,
        )

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    with (
        BiliHttpClient(transport=httpx.MockTransport(fail_handler)) as http,
        pytest.raises(MediaError) as exc_info,
    ):
        stream.download_stream(
            http,
            ["https://upos-sz-estgoss.bilivideo.com/a.m4s?upsig=SUPERSECRET"],
            tmp_path / "b.m4s",
        )
    assert "SUPERSECRET" not in exc_info.value.message
    assert "502" in exc_info.value.message


def test_fetch_play_info_retries_once_on_wbi_403() -> None:
    nav_calls = 0
    play_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal nav_calls, play_calls
        if request.url.path == "/x/web-interface/nav":
            nav_calls += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                },
            )
        if request.url.path == "/x/player/wbi/playurl":
            play_calls += 1
            if play_calls == 1:
                return httpx.Response(200, json={"code": -403, "message": "stale"})
            return httpx.Response(200, json={"code": 0, "data": _sample_play_info()})
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        data = playurl.fetch_play_info(WbiSigner(http), bvid="BV1ra411d7xU", cid=12345)
    assert "dash" in data
    assert nav_calls == 2 and play_calls == 2


def test_download_stream_resets_when_failover_cdn_reports_mismatched_total(tmp_path: Path) -> None:
    full_payload = b"ABCDEFGH" * 256  # 2048 bytes
    seen: list[tuple[str, str | None]] = []

    class DropAfterHalf(httpx.SyncByteStream):
        def __iter__(self):
            yield b"X" * 512
            raise httpx.ReadError("drop")

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen.append((request.url.host or "", rng))
        if request.url.host == "cdn1.bilivideo.com":
            return httpx.Response(
                200,
                headers={"Content-Length": "1024"},
                stream=DropAfterHalf(),
            )
        if rng is not None:
            # Backup CDN has a different total length (2048 vs 1024): must trigger reset & retry.
            return httpx.Response(
                206,
                headers={"Content-Range": f"bytes 512-{len(full_payload) - 1}/{len(full_payload)}"},
                content=full_payload[512:],
            )
        return httpx.Response(
            200, headers={"Content-Length": str(len(full_payload))}, content=full_payload
        )

    dest = tmp_path / "mismatch.m4s"
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(
            http,
            ["https://cdn1.bilivideo.com/v.m4s", "https://cdn2.bilivideo.com/v.m4s"],
            dest,
        )

    assert res.bytes_written == len(full_payload)
    assert dest.read_bytes() == full_payload
    assert ("cdn2.bilivideo.com", None) in seen


def test_download_stream_switches_to_backup_on_sustained_low_speed_with_range_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 3 MiB payload (> 2 MiB remaining threshold) so slow-node switch triggers.
    chunk = b"A" * (64 * 1024)
    total_size = 48 * len(chunk)  # 3 MiB
    full_payload = chunk * 48
    now = [0.0]

    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])

    class SlowFirstNodeStream(httpx.SyncByteStream):
        def __iter__(self):
            # Warmup (t=0 -> t=3.5s) + slow window (t=3.5s -> t=8.0s): only 128 KiB in 4.5s (~28 KiB/s).
            now[0] = 0.5
            yield chunk
            now[0] = 3.5
            yield chunk
            now[0] = 8.0
            yield chunk
            # Must have switched away before yielding the rest of the file.
            raise AssertionError("slow node was not aborted for failover")

    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen.append((request.url.host or "", rng))
        if request.url.host == "slow.bilivideo.com":
            return httpx.Response(
                200,
                headers={"Content-Length": str(total_size)},
                stream=SlowFirstNodeStream(),
            )
        assert rng is not None and rng.startswith("bytes=")
        offset = int(rng.removeprefix("bytes=").rstrip("-"))
        return httpx.Response(
            206,
            headers={
                "Content-Range": f"bytes {offset}-{total_size - 1}/{total_size}",
                "Content-Length": str(total_size - offset),
            },
            content=full_payload[offset:],
        )

    dest = tmp_path / "video.m4s"
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(
            http,
            ["https://slow.bilivideo.com/v.m4s", "https://fast.bilivideo.com/v.m4s"],
            dest,
        )

    assert res.bytes_written == total_size
    assert res.used_url_index == 1 and res.used_fallback_cdn is True
    assert dest.read_bytes() == full_payload
    assert seen == [
        ("slow.bilivideo.com", None),
        ("fast.bilivideo.com", f"bytes={3 * len(chunk)}-"),
    ]


def test_download_stream_does_not_abort_slow_last_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = b"B" * (64 * 1024)
    total_size = 40 * len(chunk)  # 2.5 MiB
    now = [0.0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])

    class SlowOnlyNodeStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(40):
                now[0] += 1.0  # 64 KiB/s (< 512 KiB/s), but no backup URL exists
                yield chunk

    dest = tmp_path / "only.m4s"
    with BiliHttpClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Length": str(total_size)},
                stream=SlowOnlyNodeStream(),
            )
        )
    ) as http:
        res = stream.download_stream(http, ["https://only-slow.bilivideo.com/v.m4s"], dest)

    assert res.bytes_written == total_size
    assert res.used_url_index == 0 and res.used_fallback_cdn is False


def test_download_stream_never_slow_switches_from_upos_into_pcdn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = b"C" * (64 * 1024)
    total_size = 40 * len(chunk)  # 2.5 MiB
    now = [0.0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    seen_hosts: list[str] = []

    class SlowUposStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(40):
                now[0] += 1.0  # 64 KiB/s (< 512 KiB/s)
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host or "")
        return httpx.Response(
            200,
            headers={"Content-Length": str(total_size)},
            stream=SlowUposStream(),
        )

    dest = tmp_path / "stay_upos.m4s"
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(
            http,
            [
                "https://upos-sz-mirrorhw.bilivideo.com/v.m4s",
                "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v.m4s",
            ],
            dest,
        )

    assert res.bytes_written == total_size
    assert res.used_url_index == 0 and res.used_fallback_cdn is False
    assert seen_hosts == ["upos-sz-mirrorhw.bilivideo.com"]


def test_download_stream_reuses_slow_healthy_upos_before_pcdn_when_backup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = b"D" * (64 * 1024)
    total_size = 48 * len(chunk)  # 3 MiB
    full_payload = chunk * 48
    now = [0.0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    seen_hosts: list[str] = []

    class SlowChunkStream(httpx.SyncByteStream):
        def __init__(self, start_offset: int) -> None:
            self._start = start_offset

        def __iter__(self):
            pos = self._start
            while pos < total_size:
                now[0] += 1.0  # 64 KiB/s (< 512 KiB/s)
                piece = full_payload[pos : pos + len(chunk)]
                pos += len(piece)
                yield piece

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        seen_hosts.append(host)
        if host == "upos-slow.bilivideo.com":
            rng = request.headers.get("range")
            if rng and rng.startswith("bytes="):
                start = int(rng.split("=", 1)[1].split("-", 1)[0])
                return httpx.Response(
                    206,
                    headers={"Content-Range": f"bytes {start}-{total_size - 1}/{total_size}"},
                    stream=SlowChunkStream(start),
                )
            return httpx.Response(
                200,
                headers={"Content-Length": str(total_size)},
                stream=SlowChunkStream(0),
            )
        if host == "upos-broken.bilivideo.com":
            return httpx.Response(502)
        raise AssertionError("PCDN must not be touched when healthy slow UPOS can finish")

    dest = tmp_path / "recover_slow.m4s"
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(
            http,
            [
                "https://upos-slow.bilivideo.com/v.m4s",
                "https://upos-broken.bilivideo.com/v.m4s",
                "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v.m4s",
            ],
            dest,
        )

    assert res.bytes_written == total_size
    assert dest.read_bytes() == full_payload
    assert seen_hosts[0] == "upos-slow.bilivideo.com"
    assert "upos-broken.bilivideo.com" in seen_hosts
    assert seen_hosts[-1] == "upos-slow.bilivideo.com"


def test_download_stream_rejects_empty_or_truncated_206_without_total_and_invalid_range(
    tmp_path: Path,
) -> None:
    # 1) 206 resume without total length (`/*`) returning 0 bytes or fewer bytes than declared
    #    in Content-Range MUST NOT silently succeed with a truncated partial file.
    partial_dest = tmp_path / "trunc206.m4s"
    partial_dest.write_bytes(b"A" * 2048)

    def empty_206_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") == "bytes=2048-":
            return httpx.Response(
                206,
                headers={"Content-Range": "bytes 2048-4095/*"},
                content=b"",
            )
        return httpx.Response(502)

    with (
        BiliHttpClient(transport=httpx.MockTransport(empty_206_handler)) as http,
        pytest.raises(MediaError),
    ):
        stream.download_stream(
            http,
            ["https://upos-sz-estgoss.bilivideo.com/v.m4s"],
            partial_dest,
        )

    short_dest = tmp_path / "short206.m4s"
    short_dest.write_bytes(b"A" * 2048)

    def short_206_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") == "bytes=2048-":
            return httpx.Response(
                206,
                headers={"Content-Range": "bytes 2048-4095/*"},
                content=b"B" * 512,  # declared 2048 bytes, only delivered 512
            )
        return httpx.Response(502)

    with (
        BiliHttpClient(transport=httpx.MockTransport(short_206_handler)) as http,
        pytest.raises(MediaError),
    ):
        stream.download_stream(
            http,
            ["https://upos-sz-estgoss.bilivideo.com/v.m4s"],
            short_dest,
        )

    # 2) Malformed Content-Range with end < start resets partial file and downloads cleanly.
    payload = b"Z" * 1024
    bad_range_dest = tmp_path / "badrange.m4s"
    bad_range_dest.write_bytes(b"stale" * 100)
    seen_ranges: list[str | None] = []

    def inverted_range_handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen_ranges.append(rng)
        if rng is not None:
            return httpx.Response(
                206,
                headers={"Content-Range": "bytes 500-100/1024"},
                content=b"",
            )
        return httpx.Response(200, headers={"Content-Length": str(len(payload))}, content=payload)

    with BiliHttpClient(transport=httpx.MockTransport(inverted_range_handler)) as http:
        res = stream.download_stream(
            http,
            ["https://upos-sz-estgoss.bilivideo.com/v.m4s"],
            bad_range_dest,
        )
    assert res.bytes_written == len(payload)
    assert bad_range_dest.read_bytes() == payload
    assert seen_ranges == ["bytes=500-", None]
