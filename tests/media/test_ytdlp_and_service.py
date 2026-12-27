"""Unit tests for clean hook-free ytdlp_adapter and MediaService (native DASH + fallback)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.core import (
    AppConfig,
    ArtifactKind,
    AudioCodecPreference,
    BiliHttpClient,
    ConflictPolicy,
    ErrorCode,
    MediaError,
    MediaMode,
    MediaRequest,
    NetworkConfig,
    PostProcessError,
    TaskStatus,
)
from bili_dl.media import (
    FMT_AV_DEFAULT,
    DashStream,
    MediaService,
    NativeFallbackRequired,
    PlayPlan,
    StagedDownload,
    StreamDownloadResult,
    playurl,
    stream,
    ytdlp_adapter,
)
from bili_dl.media import ffmpeg as ff

BV = "BV1Got26ZE5K"


def test_download_to_staging_forwards_buffer_timeout_and_redacts_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import yt_dlp

    captured_params: list[dict[str, Any]] = []

    class FakeYDL:
        def __init__(self, params: dict[str, Any]) -> None:
            captured_params.append(params)
            self.cookiejar: list[Any] = []

        def __enter__(self) -> FakeYDL:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            assert download is True
            out = tmp_path / "download.mp4"
            out.write_bytes(b"ok-bytes")
            return {"id": BV, "title": "演示", "requested_downloads": [{"filepath": str(out)}]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)

    staged = ytdlp_adapter.download_to_staging(
        f"https://www.bilibili.com/video/{BV}",
        staging_path=tmp_path,
        mode=MediaMode.VIDEO,
        format_selector=FMT_AV_DEFAULT,
        timeout=23.5,
    )
    assert staged.filepath == tmp_path / "download.mp4"
    assert captured_params[0]["buffersize"] == ytdlp_adapter.DEFAULT_BUFFERSIZE
    assert captured_params[0]["socket_timeout"] == 23.5

    class FailYDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.cookiejar: list[Any] = []

        def __enter__(self) -> FailYDL:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            self.params["logger"].error(
                "HTTP Error 403 on https://x.bilivideo.com/a.m4s?upsig=TOPSECRET"
            )
            raise yt_dlp.utils.DownloadError("HTTP Error 403")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FailYDL)
    with pytest.raises(MediaError) as exc_info:
        ytdlp_adapter.download_to_staging(
            f"https://www.bilibili.com/video/{BV}",
            staging_path=tmp_path,
            mode=MediaMode.VIDEO,
            format_selector=FMT_AV_DEFAULT,
        )
    assert "TOPSECRET" not in exc_info.value.message


def test_media_service_native_dash_multip_skip_single_pass_mux_and_partial_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 1001,
                        "bvid": BV,
                        "title": "多P演示",
                        "owner": {"name": "作者"},
                        "pages": [
                            {"page": 1, "cid": 11, "part": "一"},
                            {"page": 2, "cid": 22, "part": "二"},
                        ],
                    },
                },
            )
        return httpx.Response(404)

    fetched_cids: list[int] = []

    def fake_fetch(_wbi: Any, *, bvid: str, cid: int) -> dict[str, Any]:
        assert bvid == BV
        fetched_cids.append(cid)
        return {"dash": {}}

    monkeypatch.setattr(playurl, "fetch_play_info", fake_fetch)
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda _info, _req: PlayPlan(
            video=DashStream(stream_id=80, urls=("https://upos-sz-estgoss.bilivideo.com/v.m4s",)),
            audio=DashStream(
                stream_id=30280, urls=("https://upos-sz-estgoss.bilivideo.com/a.m4s",)
            ),
        ),
    )

    def fake_stream(_http: Any, _urls: Any, dest: Path, **_kw: Any) -> StreamDownloadResult:
        dest.write_bytes(b"stream-bytes")
        return StreamDownloadResult(dest, 12, 0, False)

    monkeypatch.setattr(stream, "download_stream", fake_stream)
    monkeypatch.setattr(
        ytdlp_adapter,
        "download_to_staging",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("yt-dlp must not run on UGC DASH")),
    )

    muxed_metas: list[ff.ContainerMetadata] = []

    def fake_mux(
        _v: Path,
        _a: Path | None,
        out: Path,
        _exe: str,
        *,
        metadata: ff.ContainerMetadata | None = None,
        cover_path: Path | None = None,
    ) -> Path:
        if metadata is not None:
            muxed_metas.append(metadata)
        out.write_bytes(b"muxed-mp4-bytes")
        return out

    monkeypatch.setattr(ff, "mux_dash_streams", fake_mux)
    monkeypatch.setattr(
        ff,
        "repair_audio_container",
        lambda *_a, **_kw: (_ for _ in ()).throw(PostProcessError("audio remux boom")),
    )

    out_dir = tmp_path / "videos"
    audio_dir = tmp_path / "audio"
    out_dir.mkdir()
    audio_dir.mkdir()
    (out_dir / f"多P演示 [{BV}] p1.mp4").write_bytes(b"already-here")
    (audio_dir / f"多P演示 [{BV}] p1.m4a").write_bytes(b"already-here-audio")

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.ALL,
                output_dir=out_dir,
                audio_dir=audio_dir,
                conflict=ConflictPolicy.SKIP,
                parts="all",
            ),
            http=http,
        )

    assert fetched_cids == [22]
    assert len(muxed_metas) == 1
    assert muxed_metas[0].title == "P2 二"
    assert muxed_metas[0].album == "多P演示"
    assert muxed_metas[0].artist == "作者"
    assert res.status == TaskStatus.PARTIAL
    assert not res.ok
    assert res.error is not None and res.error.code == ErrorCode.POSTPROCESS_FAILED
    assert (out_dir / f"多P演示 [{BV}] p2.mp4").read_bytes() == b"muxed-mp4-bytes"


def test_media_service_structural_fallback_emits_warning_and_uses_ytdlp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 1,
                        "bvid": BV,
                        "title": "旧版FLV回退",
                        "owner": {"name": "作者"},
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(playurl, "fetch_play_info", lambda *_a, **_kw: {"durl": []})
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda *_a, **_kw: (_ for _ in ()).throw(NativeFallbackRequired("非标准 DASH")),
    )

    ytdlp_urls: list[str] = []

    def fake_ytdlp(url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        ytdlp_urls.append(url)
        p = staging_path / "download.mp4"
        p.write_bytes(b"fallback-mp4")
        return StagedDownload(filepath=p, title="旧版FLV回退", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_ytdlp)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda *_a, **_kw: False)
    monkeypatch.setattr(ff, "embed_media_metadata", lambda *_a, **_kw: True)

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV, MediaRequest(mode=MediaMode.VIDEO, output_dir=tmp_path / "out"), http=http
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert ytdlp_urls == [f"https://www.bilibili.com/video/{BV}"]
    assert any(w.code == "native_dash_fallback" for w in res.warnings)


def test_media_service_all_skip_reuses_existing_video_for_missing_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 2002,
                        "bvid": BV,
                        "title": "复用视频",
                        "owner": {"name": "作者"},
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        playurl,
        "fetch_play_info",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not fetch playurl")),
    )
    monkeypatch.setattr(
        ytdlp_adapter,
        "download_to_staging",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not invoke yt-dlp")),
    )

    extracted_sources: list[Path] = []

    def fake_extract(source_video: Path, dest_audio: Path, _exe: str, **_kw: Any) -> None:
        extracted_sources.append(source_video)
        dest_audio.write_bytes(b"extracted-m4a-bytes")

    monkeypatch.setattr(ff, "extract_audio_single_pass", fake_extract)

    out_dir = tmp_path / "videos"
    audio_dir = tmp_path / "audio"
    out_dir.mkdir()
    audio_dir.mkdir()
    existing_video = out_dir / f"复用视频 [{BV}].mp4"
    existing_video.write_bytes(b"existing-video-bytes")

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.ALL,
                output_dir=out_dir,
                audio_dir=audio_dir,
                conflict=ConflictPolicy.SKIP,
            ),
            http=http,
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert extracted_sources == [existing_video]
    assert res.artifacts[0].skipped is True
    assert res.artifacts[1].path == audio_dir / f"复用视频 [{BV}].m4a"
    assert res.artifacts[1].path.read_bytes() == b"extracted-m4a-bytes"


def test_media_service_threads_timeout_and_honors_embed_metadata_opt_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded_timeouts: list[float] = []

    def fake_dl(
        _url: str, *, staging_path: Path, timeout: float = 0.0, **_kw: Any
    ) -> StagedDownload:
        recorded_timeouts.append(timeout)
        p = staging_path / "download.mp4"
        p.write_bytes(b"vid")
        return StagedDownload(filepath=p, title="不写元数据", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda _p, _e, **_kw: False)
    monkeypatch.setattr(
        ff,
        "embed_media_metadata",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not embed metadata")),
    )

    svc = MediaService(AppConfig(network=NetworkConfig(timeout=31.0)), ffmpeg_bin="ffmpeg")
    res = svc.download(
        "http://127.0.0.1:9999/test.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=tmp_path / "out", embed_metadata=False),
    )
    assert res.status == TaskStatus.SUCCEEDED
    assert recorded_timeouts == [31.0]


def test_media_service_fetches_cover_cookieless_once_and_passes_to_native_video_and_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cover_requests: list[dict[str, str]] = []
    seen_covers: list[tuple[str, Path | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 1,
                        "bvid": BV,
                        "title": "封面内嵌测试",
                        "owner": {"name": "作者"},
                        "pic": "https://i0.hdslb.com/bfs/archive/pic.jpg",
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        if request.url.host == "i0.hdslb.com":
            cover_requests.append({k.lower(): v for k, v in request.headers.items()})
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0fakejpeg")
        return httpx.Response(404)

    monkeypatch.setattr(playurl, "fetch_play_info", lambda *_a, **_kw: {"dash": {}})
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda *_a, **_kw: PlayPlan(
            video=DashStream(stream_id=80, urls=("https://upos-sz-estgoss.bilivideo.com/v.m4s",)),
            audio=DashStream(
                stream_id=30280, urls=("https://upos-sz-estgoss.bilivideo.com/a.m4s",)
            ),
        ),
    )

    def fake_stream(_http: Any, _urls: Any, dest: Path, **_kw: Any) -> StreamDownloadResult:
        dest.write_bytes(b"raw-stream")
        return StreamDownloadResult(dest, 10, 0, False)

    def fake_mux(
        _v: Path,
        _a: Path | None,
        out: Path,
        _exe: str,
        *,
        metadata: Any = None,
        cover_path: Path | None = None,
    ) -> Path:
        seen_covers.append(("video", cover_path))
        out.write_bytes(b"video-bytes")
        return out

    def fake_repair_audio(
        _src: Path,
        _exe: str,
        *,
        dest: Path | None = None,
        metadata: Any = None,
        cover_path: Path | None = None,
    ) -> Path:
        assert dest is not None
        seen_covers.append(("audio", cover_path))
        dest.write_bytes(b"audio-bytes")
        return dest

    monkeypatch.setattr(stream, "download_stream", fake_stream)
    monkeypatch.setattr(ff, "mux_dash_streams", fake_mux)
    monkeypatch.setattr(ff, "repair_audio_container", fake_repair_audio)

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(
        proxy="", cookies={"SESSDATA": "secret"}, transport=httpx.MockTransport(handler)
    ) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.ALL,
                output_dir=tmp_path / "vid",
                audio_dir=tmp_path / "aud",
            ),
            http=http,
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert len(cover_requests) == 1
    assert "cookie" not in cover_requests[0]
    assert len(seen_covers) == 2
    assert seen_covers[0][0] == "video" and seen_covers[0][1] is not None
    assert seen_covers[1] == ("audio", seen_covers[0][1])
    assert not seen_covers[0][1].exists()


def test_media_service_soft_degrades_when_cover_download_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 2,
                        "bvid": BV,
                        "title": "软降级视频",
                        "owner": {"name": "作者"},
                        "pic": "https://i0.hdslb.com/bfs/archive/missing.jpg",
                        "pages": [{"page": 1, "cid": 22, "part": "P1"}],
                    },
                },
            )
        if request.url.host == "i0.hdslb.com":
            return httpx.Response(404, text="not found")
        return httpx.Response(404)

    monkeypatch.setattr(playurl, "fetch_play_info", lambda *_a, **_kw: {"dash": {}})
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda *_a, **_kw: PlayPlan(
            video=DashStream(stream_id=80, urls=("https://upos-sz-estgoss.bilivideo.com/v.m4s",)),
            audio=None,
        ),
    )
    monkeypatch.setattr(
        stream,
        "download_stream",
        lambda _h, _u, dest, **_kw: (
            dest.write_bytes(b"v"),
            StreamDownloadResult(dest, 1, 0, False),
        )[1],
    )

    mux_covers: list[Path | None] = []

    def fake_mux(
        _v: Path,
        _a: Path | None,
        out: Path,
        _exe: str,
        *,
        metadata: Any = None,
        cover_path: Path | None = None,
    ) -> Path:
        mux_covers.append(cover_path)
        out.write_bytes(b"video-bytes")
        return out

    monkeypatch.setattr(ff, "mux_dash_streams", fake_mux)

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(proxy="", transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(mode=MediaMode.VIDEO, output_dir=tmp_path / "vid"),
            http=http,
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert mux_covers == [None]
    assert any(w.code == "cover_embed_skipped" for w in res.warnings)


def test_fmt_av_default_prefers_dash_over_single_file() -> None:
    assert ytdlp_adapter.FMT_AV_DEFAULT == "bv+ba/b"
    assert ytdlp_adapter.build_format_selector(MediaRequest()) == "bv+ba/b"


def test_media_service_all_without_ffmpeg_returns_partial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_dl(_url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        p = staging_path / "download.mp4"
        p.write_bytes(b"vid")
        return StagedDownload(filepath=p, title="无FFmpeg", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)

    svc = MediaService(AppConfig(), ffmpeg_bin=None, resolve_ffmpeg=False)
    res = svc.download(
        "http://127.0.0.1:9999/test.mp4",
        MediaRequest(
            mode=MediaMode.ALL,
            output_dir=tmp_path / "vid",
            audio_dir=tmp_path / "aud",
        ),
    )
    assert res.status == TaskStatus.PARTIAL
    assert len(res.artifacts) == 1 and res.artifacts[0].kind == ArtifactKind.VIDEO
    assert res.error is not None and res.error.code == ErrorCode.DEPENDENCY_MISSING


def test_media_service_skips_audio_extraction_for_audioless_mp4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import struct

    def _box(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", len(payload) + 8, kind) + payload

    video_only_mp4 = _box(
        b"moov",
        _box(b"trak", _box(b"mdia", _box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12))),
    )

    def fake_dl(_url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        p = staging_path / "download.mp4"
        p.write_bytes(video_only_mp4)
        return StagedDownload(filepath=p, title="无音轨视频", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda *_a, **_kw: False)
    monkeypatch.setattr(ff, "embed_media_metadata", lambda *_a, **_kw: False)
    monkeypatch.setattr(
        ff,
        "extract_audio_single_pass",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must skip audio-less MP4")),
    )

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    res = svc.download(
        "http://127.0.0.1:9999/silent.mp4",
        MediaRequest(
            mode=MediaMode.ALL,
            output_dir=tmp_path / "vid",
            audio_dir=tmp_path / "aud",
            embed_metadata=False,
        ),
    )
    assert res.status == TaskStatus.SUCCEEDED
    assert len(res.artifacts) == 1 and res.artifacts[0].kind == ArtifactKind.VIDEO
    assert any(w.code == "no_audio_track" for w in res.warnings)


def test_media_service_multipart_failure_preserves_published_artifacts_as_partial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 55,
                        "bvid": BV,
                        "title": "多P部分失败",
                        "owner": {"name": "作者"},
                        "pages": [
                            {"page": 1, "cid": 101, "part": "第一集"},
                            {"page": 2, "cid": 102, "part": "第二集"},
                        ],
                    },
                },
            )
        return httpx.Response(404)

    def fake_play_info(_wbi: Any, *, bvid: str, cid: int) -> dict[str, Any]:
        if cid == 102:
            raise MediaError(ErrorCode.DOWNLOAD_FAILED, "P2 播放地址不可用")
        return {"dash": {}}

    monkeypatch.setattr(playurl, "fetch_play_info", fake_play_info)
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda *_a, **_kw: PlayPlan(
            video=DashStream(stream_id=80, urls=("https://upos-sz-estgoss.bilivideo.com/v.m4s",)),
            audio=None,
        ),
    )
    monkeypatch.setattr(
        stream,
        "download_stream",
        lambda _h, _u, dest, **_kw: (
            dest.write_bytes(b"v"),
            StreamDownloadResult(dest, 1, 0, False),
        )[1],
    )
    monkeypatch.setattr(
        ff,
        "mux_dash_streams",
        lambda _v, _a, out, _e, **_kw: (out.write_bytes(b"p1-video"), out)[1],
    )

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(proxy="", transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.VIDEO,
                parts="1,2",
                output_dir=tmp_path / "vid",
                embed_metadata=False,
            ),
            http=http,
        )

    assert res.status == TaskStatus.PARTIAL
    assert len(res.artifacts) == 1
    assert res.artifacts[0].path.exists()
    assert res.error is not None and "P2" in res.error.message


def test_is_local_test_url_rejects_spoofed_localhost_hostnames() -> None:
    from bili_dl.media.service import _is_local_test_url

    assert _is_local_test_url("http://127.0.0.1:8080/clip.mp4") is True
    assert _is_local_test_url("http://localhost/clip.mp4") is True
    assert _is_local_test_url("http://localhost.evil.com/clip.mp4") is False
    assert _is_local_test_url("http://127.0.0.1.evil.com/clip.mp4") is False
    assert _is_local_test_url("https://localhost/clip.mp4") is False


def test_lazy_cover_cache_forwards_max_bytes_limit_to_stream_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bili_dl.media.postprocess import MAX_EMBED_COVER_BYTES, LazyCoverCache

    seen_limits: list[int] = []
    warnings: list[tuple[str, str]] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "content-type": "image/jpeg",
                "content-length": str(MAX_EMBED_COVER_BYTES + 1),
            },
            content=b"x",
        )

    with BiliHttpClient(proxy="", transport=httpx.MockTransport(handler)) as http:
        pub = http.public()
        real_get_bytes = pub.get_bytes

        def spy_get_bytes(url: str, **kwargs: Any) -> tuple[bytes, str]:
            seen_limits.append(kwargs["max_bytes"])
            return real_get_bytes(url, **kwargs)

        monkeypatch.setattr(pub, "get_bytes", spy_get_bytes)
        with LazyCoverCache(
            enabled=True,
            ffmpeg_bin="ffmpeg",
            http=http,
            proxy="",
            timeout=10.0,
            add_warning=lambda code, msg: warnings.append((code, msg)),
        ) as cache:
            assert cache.get("https://i0.hdslb.com/bfs/archive/huge.jpg") is None

    assert seen_limits == [MAX_EMBED_COVER_BYTES]
    assert warnings and warnings[0][0] == "cover_embed_skipped"


def test_skip_all_mode_with_mismatched_acodec_checks_local_video_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bili_dl.media import isobmff

    video_dir = tmp_path / "vid"
    audio_dir = tmp_path / "aud"
    video_dir.mkdir()
    existing_mp4 = video_dir / f"编码演示 [{BV}].mp4"
    existing_mp4.write_bytes(b"existing-aac-mp4")

    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 5555,
                        "bvid": BV,
                        "title": "编码演示",
                        "owner": {"name": "UP"},
                        "pages": [{"page": 1, "cid": 701, "part": "P1"}],
                    },
                },
            )
        return httpx.Response(404)

    probe_calls: list[Path] = []
    monkeypatch.setattr(
        isobmff,
        "audio_sample_entries",
        lambda path: (probe_calls.append(path), frozenset({b"mp4a"}))[1],
    )
    monkeypatch.setattr(playurl, "fetch_play_info", lambda *_a, **_kw: {"dash": {}})
    monkeypatch.setattr(
        playurl,
        "select_play_plan",
        lambda *_a, **_kw: PlayPlan(
            video=None,
            audio=DashStream(
                stream_id=30251, urls=("https://upos-sz-estgoss.bilivideo.com/a.m4s",)
            ),
        ),
    )
    monkeypatch.setattr(
        stream,
        "download_stream",
        lambda _h, _u, dest, **_kw: (
            dest.write_bytes(b"flac-audio"),
            StreamDownloadResult(dest, 10, 0, False),
        )[1],
    )
    monkeypatch.setattr(ff, "repair_audio_container", lambda p, *_a, **_kw: p)

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(proxy="", transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.ALL,
                acodec=AudioCodecPreference.FLAC,
                conflict=ConflictPolicy.SKIP,
                output_dir=video_dir,
                audio_dir=audio_dir,
                embed_metadata=False,
            ),
            http=http,
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert probe_calls == [existing_mp4]
    assert len(res.artifacts) == 2
    assert res.artifacts[0].kind == ArtifactKind.VIDEO and res.artifacts[0].skipped is True
    assert res.artifacts[1].kind == ArtifactKind.AUDIO and res.artifacts[1].skipped is False
