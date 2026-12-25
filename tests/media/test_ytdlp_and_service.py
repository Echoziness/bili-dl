"""Unit tests for ytdlp_adapter (UPOS hooks, fallback, redaction) and MediaService orchestration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.core import (
    AppConfig,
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
    MediaService,
    StagedDownload,
    ytdlp_adapter,
)
from bili_dl.media import ffmpeg as ff

BV = "BV1Got26ZE5K"


def test_install_upos_extractors_is_per_instance_and_preserves_format_ids() -> None:
    import yt_dlp
    from yt_dlp.extractor import bilibili as bili_extractors

    orig_extract_formats = bili_extractors.BiliBiliIE.extract_formats
    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        idx_before = list(ydl._ies.keys()).index("BiliBili")
        stats = ytdlp_adapter._install_upos_extractors(ydl)
        idx_after = list(ydl._ies.keys()).index("BiliBili")
        assert idx_before == idx_after

        for key, base_cls in (
            ("BiliBili", bili_extractors.BiliBiliIE),
            ("BiliBiliBangumi", bili_extractors.BiliBiliBangumiIE),
            ("BilibiliCheese", bili_extractors.BilibiliCheeseIE),
        ):
            ie = ydl.get_info_extractor(key)
            assert isinstance(ie, base_cls)
            assert ie.IE_NAME == base_cls.IE_NAME
            assert ie.ie_key() == base_cls.ie_key()

        mcdn_url = (
            "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/4468-1-100026.m4s?os=bcache"
        )
        upos_url = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/4468-1-100026.m4s?os=hwo1bv"
        formats = ydl.get_info_extractor("BiliBili").extract_formats(
            {
                "support_formats": [{"quality": 80, "new_description": "1080P 高清"}],
                "dash": {
                    "video": [
                        {
                            "id": 80,
                            "baseUrl": mcdn_url,
                            "base_url": mcdn_url,
                            "backupUrl": [upos_url],
                            "backup_url": [upos_url],
                            "mimeType": "video/mp4",
                            "codecs": "av01.0.05M.08",
                            "width": 1920,
                            "height": 1080,
                            "bandwidth": 2_000_000,
                        }
                    ],
                    "audio": [],
                },
            }
        )
        assert stats.promoted_streams == 1
        assert len(formats) == 1
        assert formats[0]["url"] == upos_url
        assert formats[0]["format_id"] == "100026"

    assert bili_extractors.BiliBiliIE.extract_formats is orig_extract_formats


def test_upos_extractor_caches_subclass_and_forwards_extra_args() -> None:
    seen_args: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    class DummyBiliIE:
        IE_NAME = "DummyBili"

        @classmethod
        def ie_key(cls) -> str:
            return "DummyBili"

        def extract_formats(self, play_info: Any, *args: Any, **kwargs: Any) -> list[str]:
            seen_args.append((play_info, args, kwargs))
            return ["ok"]

    stats_a = ytdlp_adapter._CdnRewriteStats()
    stats_b = ytdlp_adapter._CdnRewriteStats()
    ie_a = ytdlp_adapter._build_upos_extractor(DummyBiliIE, stats_a)
    ie_b = ytdlp_adapter._build_upos_extractor(DummyBiliIE, stats_b)

    assert type(ie_a) is type(ie_b)
    mcdn = "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/1-1-100026.m4s"
    upos = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/1-1-100026.m4s"
    payload = {"dash": {"video": [{"id": 80, "baseUrl": mcdn, "backupUrl": [upos]}]}}
    assert ie_a.extract_formats(payload, "extra-pos", video_id=BV) == ["ok"]
    assert stats_a.promoted_streams == 1
    assert stats_b.promoted_streams == 0
    assert seen_args[0][0]["dash"]["video"][0]["baseUrl"] == upos
    assert seen_args[0][1] == ("extra-pos",)
    assert seen_args[0][2] == {"video_id": BV}


def test_download_to_staging_forwards_buffer_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import yt_dlp

    captured_params: list[dict[str, Any]] = []

    class FakeYDL:
        def __init__(self, params: dict[str, Any]) -> None:
            captured_params.append(params)
            self.cookiejar: list[Any] = []
            self._ies: dict[str, Any] = {}

        def __enter__(self) -> FakeYDL:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def add_info_extractor(self, ie: Any) -> None:
            self._ies[ie.ie_key()] = ie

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


def test_download_to_staging_falls_back_once_when_promoted_cdn_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import yt_dlp

    attempts: list[bool] = []
    part_file = tmp_path / "download.f100026.mp4.part"

    class FallbackYDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.cookiejar: list[Any] = []
            self._has_override = False

        def __enter__(self) -> FallbackYDL:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def add_info_extractor(self, _ie: Any) -> None:
            self._has_override = True

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            attempts.append(self._has_override)
            if self._has_override:
                part_file.write_bytes(b"partial-upos-bytes")
                self.params["logger"].error(
                    "HTTP Error 403 on https://upos-sz-estgoss.bilivideo.com/a.m4s?upsig=SECRET123&deadline=999"
                )
                raise yt_dlp.utils.DownloadError("HTTP Error 403")
            assert not part_file.exists()
            out = tmp_path / "download.mp4"
            out.write_bytes(b"fallback-ok")
            return {"id": BV, "title": "回退成功", "requested_downloads": [{"filepath": str(out)}]}

    def fake_install(ydl: Any) -> ytdlp_adapter._CdnRewriteStats:
        ydl.add_info_extractor(object())
        return ytdlp_adapter._CdnRewriteStats(promoted_streams=2)

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FallbackYDL)
    monkeypatch.setattr(ytdlp_adapter, "_install_upos_extractors", fake_install)

    staged = ytdlp_adapter.download_to_staging(
        f"https://www.bilibili.com/video/{BV}",
        staging_path=tmp_path,
        mode=MediaMode.VIDEO,
        format_selector=FMT_AV_DEFAULT,
    )
    assert attempts == [True, False]
    assert staged.filepath.read_bytes() == b"fallback-ok"
    assert any(w.code == "cdn_fallback" for w in staged.warnings)


@pytest.mark.parametrize(
    ("label", "promoted_count", "trigger_pp", "err_msg"),
    [
        ("unpromoted", 0, False, "HTTP Error 403 on https://x.bilivideo.com/a.m4s?upsig=TOPSECRET"),
        ("format_missing", 2, False, "ERROR: Requested format is not available."),
        ("postprocess_error", 2, True, "Postprocessing: ffmpeg exited with code 1"),
    ],
)
def test_download_to_staging_no_fallback_on_unpromoted_format_or_postprocess_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    label: str,
    promoted_count: int,
    trigger_pp: bool,
    err_msg: str,
) -> None:
    import yt_dlp

    calls = 0

    class FailYDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.cookiejar: list[Any] = []

        def __enter__(self) -> FailYDL:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if trigger_pp:
                for hook in self.params["postprocessor_hooks"]:
                    hook({"status": "started", "postprocessor": "FFmpegMerger"})
            self.params["logger"].error(err_msg)
            raise yt_dlp.utils.DownloadError(err_msg)

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FailYDL)
    monkeypatch.setattr(
        ytdlp_adapter,
        "_install_upos_extractors",
        lambda _ydl: ytdlp_adapter._CdnRewriteStats(promoted_streams=promoted_count),
    )

    with pytest.raises(MediaError) as exc_info:
        ytdlp_adapter.download_to_staging(
            f"https://www.bilibili.com/video/{BV}",
            staging_path=tmp_path,
            mode=MediaMode.VIDEO,
            format_selector=FMT_AV_DEFAULT,
        )
    assert calls == 1, f"case {label} should not trigger fallback retry"
    assert "TOPSECRET" not in exc_info.value.message


def test_media_service_multip_skip_metadata_and_partial_status(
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

    downloaded_urls: list[str] = []

    def fake_download(url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        downloaded_urls.append(url)
        staged = staging_path / "download.mp4"
        staged.write_bytes(b"fake-video-bytes")
        return StagedDownload(filepath=staged, title="多P演示", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_download)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda path, exe, **_kw: False)
    embedded_metas: list[ff.ContainerMetadata] = []
    monkeypatch.setattr(
        ff,
        "embed_media_metadata",
        lambda path, exe, meta: (embedded_metas.append(meta), True)[1],
    )
    monkeypatch.setattr(
        ff,
        "extract_audio_single_pass",
        lambda _v, _a, _exe, **_kw: (_ for _ in ()).throw(PostProcessError("extract boom")),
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

    assert downloaded_urls == [f"https://www.bilibili.com/video/{BV}?p=2"]
    assert len(embedded_metas) == 1
    assert embedded_metas[0].title == "P2 二"
    assert embedded_metas[0].album == "多P演示"
    assert embedded_metas[0].artist == "作者"
    assert res.status == TaskStatus.PARTIAL
    assert not res.ok
    assert res.error is not None and res.error.code == ErrorCode.POSTPROCESS_FAILED
    assert (out_dir / f"多P演示 [{BV}] p2.mp4").read_bytes() == b"fake-video-bytes"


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

    def fail_if_downloaded(*_a: Any, **_kw: Any) -> StagedDownload:
        raise AssertionError("yt-dlp should not run when existing video can supply missing audio")

    extracted_sources: list[Path] = []

    def fake_extract(source_video: Path, dest_audio: Path, _exe: str, **_kw: Any) -> None:
        extracted_sources.append(source_video)
        dest_audio.write_bytes(b"extracted-m4a-bytes")

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fail_if_downloaded)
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


def test_media_service_fetches_cover_cookieless_once_and_passes_to_video_and_audio(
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

    def fake_dl(_url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        p = staging_path / "download.mp4"
        p.write_bytes(b"video-bytes")
        return StagedDownload(filepath=p, title="封面内嵌测试", ext="mp4", bvid=BV)

    def fake_embed(
        _media: Path, _exe: str, _meta: Any = None, *, cover_path: Path | None = None
    ) -> bool:
        seen_covers.append(("video", cover_path))
        return True

    def fake_extract(
        _video: Path, dest: Path, _exe: str, *, metadata: Any = None, cover_path: Path | None = None
    ) -> Path:
        seen_covers.append(("audio", cover_path))
        dest.write_bytes(b"audio-bytes")
        return dest

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda *_a, **_kw: False)
    monkeypatch.setattr(ff, "embed_media_metadata", fake_embed)
    monkeypatch.setattr(ff, "extract_audio_single_pass", fake_extract)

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
    # Temporary cover cache directory is cleaned up after download completes.
    assert not seen_covers[0][1].exists()


def test_media_service_soft_degrades_when_cover_download_or_embed_fails(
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

    def fake_dl(_url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        p = staging_path / "download.mp4"
        p.write_bytes(b"video-bytes")
        return StagedDownload(filepath=p, title="软降级视频", ext="mp4", bvid=BV)

    embed_calls: list[Path | None] = []

    def fake_embed(
        _media: Path, _exe: str, _meta: Any = None, *, cover_path: Path | None = None
    ) -> bool:
        embed_calls.append(cover_path)
        return True

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda *_a, **_kw: False)
    monkeypatch.setattr(ff, "embed_media_metadata", fake_embed)

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(proxy="", transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(mode=MediaMode.VIDEO, output_dir=tmp_path / "vid"),
            http=http,
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert embed_calls == [None]
    assert any(w.code == "cover_embed_skipped" for w in res.warnings)
