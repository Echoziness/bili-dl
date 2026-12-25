"""Unit tests for bili_dl.media (format selectors, FFmpeg discovery/CFA, MediaService flows)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.core import (
    AppConfig,
    AudioCodecPreference,
    BiliHttpClient,
    ConflictPolicy,
    ErrorCode,
    MediaError,
    MediaMode,
    MediaRequest,
    NetworkConfig,
    PostProcessError,
    QualityPreference,
    TaskStatus,
    VideoCodecPreference,
)
from bili_dl.media import (
    FMT_AUDIO_DEFAULT,
    FMT_AV_DEFAULT,
    MediaService,
    StagedDownload,
    build_format_selector,
    cdn,
    isobmff,
    ytdlp_adapter,
)
from bili_dl.media import (
    ffmpeg as ff,
)

BV = "BV1Got26ZE5K"


def test_build_format_selector_matrix() -> None:
    assert build_format_selector(MediaRequest(mode=MediaMode.ALL)) == FMT_AV_DEFAULT
    assert build_format_selector(MediaRequest(mode=MediaMode.AUDIO)) == FMT_AUDIO_DEFAULT
    assert (
        build_format_selector(MediaRequest(mode=MediaMode.AUDIO, acodec=AudioCodecPreference.FLAC))
        == "ba[acodec*=flac]/ba[ext=m4a]/ba"
    )
    assert (
        build_format_selector(
            MediaRequest(
                mode=MediaMode.VIDEO,
                quality=QualityPreference.FHD_1080,
                vcodec=VideoCodecPreference.HEVC,
                acodec=AudioCodecPreference.AAC,
            )
        )
        == "bv[height<=1080][vcodec^=hev]+ba[acodec*=mp4a]/b[height<=1080][vcodec^=hev]/bv+ba/b"
    )
    assert (
        build_format_selector(
            MediaRequest(mode=MediaMode.ALL, format_override="bestvideo+bestaudio")
        )
        == "bestvideo+bestaudio"
    )


def test_find_ffmpeg_honors_and_validates_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", "/missing/ffmpeg")
    monkeypatch.setattr(ff.shutil, "which", lambda cmd: None)
    assert ff.find_ffmpeg() is None

    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", "/custom/ffmpeg")
    monkeypatch.setattr(ff.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(
        ff.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, b"", b"broken"),
    )
    assert ff.find_ffmpeg() is None

    monkeypatch.setattr(
        ff.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, b"ffmpeg 7.1", b""),
    )
    assert ff.find_ffmpeg() == "/custom/ffmpeg"


def test_ffmpeg_diagnostics_decode_unicode_and_cfa_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    audio = tmp_path / "测试🌟.m4a"
    audio.write_bytes(b"0" * 100)

    def fake_run(args: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        assert _kw["encoding"] == "utf-8" and _kw["errors"] == "replace"
        return subprocess.CompletedProcess(args, 1, "", "Error opening 损坏文件\ufffd")

    monkeypatch.setattr(ff.subprocess, "run", fake_run)
    monkeypatch.setattr(ff.sys, "platform", "win32")
    monkeypatch.setattr(ff, "_cfa_enabled", lambda: True)

    with pytest.raises(PostProcessError) as exc_info:
        ff.repair_audio_container(audio, "ffmpeg")
    assert "受控文件夹访问" in exc_info.value.message
    assert "docs/usage.md" in exc_info.value.message
    assert audio.read_bytes() == b"0" * 100


def test_isobmff_nonexistent_and_non_mp4(tmp_path: Path) -> None:
    missing = tmp_path / "missing.m4a"
    assert isobmff.has_flac_sample_entry(missing) is False
    assert isobmff.top_level_boxes(missing) == []
    junk = tmp_path / "junk.m4a"
    junk.write_bytes(b"not-a-mp4")
    assert isobmff.has_flac_sample_entry(junk) is False


def test_media_service_multip_skip_and_partial_status(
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

    out_dir = tmp_path / "videos"
    audio_dir = tmp_path / "audio"
    out_dir.mkdir()
    audio_dir.mkdir()
    # Pre-create part 1 so SKIP skips part 1 without hitting yt-dlp!
    (out_dir / f"多P演示 [{BV}] p1.mp4").write_bytes(b"already-here")
    (audio_dir / f"多P演示 [{BV}] p1.m4a").write_bytes(b"already-here-audio")

    # Simulate audio extraction failure on part 2 -> TaskStatus.PARTIAL (not SUCCEEDED!)
    monkeypatch.setattr(
        ff,
        "extract_audio_single_pass",
        lambda _v, _a, _exe, **_kw: (_ for _ in ()).throw(PostProcessError("extract boom")),
    )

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
    assert len(res.artifacts) == 2
    assert res.artifacts[0].skipped is True
    assert res.artifacts[0].path == existing_video
    assert res.artifacts[1].skipped is False
    assert res.artifacts[1].path == audio_dir / f"复用视频 [{BV}].m4a"
    assert res.artifacts[1].path.read_bytes() == b"extracted-m4a-bytes"


def test_pcdn_and_upos_url_classification() -> None:
    pcdn_urls = [
        "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/123-1-30080.m4s?os=bcache",
        "https://mcdn.bilivideo.com/v1/resource/123.m4s",
        "https://edge.mcdn.bilivideo.net/v1/resource/123.m4s",
        "https://b-baaa4jp77h.edge.mountaintoys.cn/upgcxcode/04/123.m4s?os=mcdn",
        "https://12345.v1d.szbdyd.com/upgcxcode/04/123.m4s",
        "https://node1.ppio.bilivideo.com/upgcxcode/04/123.m4s",
        "https://xy58x144x119x130xy.future-edge.example.cn/v1/resource/123.m4s",
        "https://pcdn-gz.biliapi.net/upgcxcode/04/123.m4s",
        "https://114.114.114.114:4480/v1/resource/123.m4s",
        "https://cn-jsnt-ct-01-01.bilivideo.com/upgcxcode/04/123.m4s?os=mcdn",
    ]
    for url in pcdn_urls:
        assert cdn.is_pcdn_url(url) is True, url
        assert cdn.is_upos_url(url) is False, url

    upos_urls = [
        "https://upos-sz-estgoss.bilivideo.com/upgcxcode/04/123-1-30080.m4s?os=estgoss",
        "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/04/123-1-30080.m4s?os=hwo1bv",
        "https://upos-sz-mirrorcoso1.bilivideo.cn/upgcxcode/04/123.m4s",
        "https://upos-hz-mirrorakam.akamaized.net/upgcxcode/04/123.m4s?os=akam",
    ]
    for url in upos_urls:
        assert cdn.is_upos_url(url) is True, url
        assert cdn.is_pcdn_url(url) is False, url

    # Non-PCDN regional bcache, loopback test server, and label-boundary non-matches.
    non_pcdn_non_upos = [
        "https://cn-hbyc-ct-01-05.bilivideo.com/upgcxcode/04/123.m4s?os=bcache",
        "https://notmcdn.bilivideo.cn/upgcxcode/04/123.m4s",
        "https://upos-fake.mcdn.bilivideo.cn/v1/resource/123.m4s",
        "https://upos-untrusted.example.com/upgcxcode/04/123.m4s",
        "http://127.0.0.1:8080/video.mp4",
        "ftp://upos-sz-estgoss.bilivideo.com/file.m4s",
        "not-a-url",
    ]
    assert cdn.is_upos_url(non_pcdn_non_upos[2]) is False
    assert cdn.is_pcdn_url(non_pcdn_non_upos[2]) is True
    for url in (
        non_pcdn_non_upos[0],
        non_pcdn_non_upos[1],
        non_pcdn_non_upos[3],
        non_pcdn_non_upos[4],
        non_pcdn_non_upos[5],
        non_pcdn_non_upos[6],
    ):
        assert cdn.is_pcdn_url(url) is False, url
        assert cdn.is_upos_url(url) is False, url


def test_prefer_commercial_url_priority_and_preservation() -> None:
    mcdn = "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/1-1-100026.m4s?os=bcache"
    mountain = "https://b-baaa1.edge.mountaintoys.cn/upgcxcode/1-1-100026.m4s?os=mcdn"
    bcache = "https://cn-jsnt-ct-01-11.bilivideo.com/upgcxcode/1-1-100026.m4s?os=bcache"
    upos = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/1-1-100026.m4s?os=hwo1bv"

    # Prefer UPOS over both PCDN and regional bcache.
    assert cdn.prefer_commercial_url(mcdn, [mountain, bcache, upos]) == (upos, True)
    # Fall back to regional bcache when no UPOS backup exists.
    assert cdn.prefer_commercial_url(mcdn, [mountain, bcache]) == (bcache, True)
    # All-PCDN backups preserve original base URL untouched.
    assert cdn.prefer_commercial_url(mcdn, [mountain]) == (mcdn, False)
    # Non-PCDN base URLs (regional bcache or UPOS) are never unnecessarily rewritten.
    assert cdn.prefer_commercial_url(bcache, [upos]) == (bcache, False)
    assert cdn.prefer_commercial_url(upos, [bcache]) == (upos, False)
    # Invalid / non-HTTP backup entries are ignored safely.
    assert cdn.prefer_commercial_url(mcdn, ["", "file:///etc/passwd", upos]) == (
        upos,
        True,
    )


def test_rewrite_play_info_urls_all_sections_without_mutating_input() -> None:
    mcdn_v = "https://xy1x2x3x4xy.mcdn.bilivideo.cn/v1/resource/99-1-100026.m4s?os=bcache"
    upos_v = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/99-1-100026.m4s?os=hwo1bv"
    mcdn_a = "https://b-baaa.edge.mountaintoys.cn/upgcxcode/99-1-30280.m4s?os=mcdn"
    upos_a = "https://upos-sz-estgoss.bilivideo.com/upgcxcode/99-1-30280.m4s?os=estgoss"
    mcdn_dolby = "https://123.v1d.szbdyd.com/upgcxcode/99-1-30250.m4s"
    bcache_dolby = "https://cn-zjjh-ct-04-06.bilivideo.com/upgcxcode/99-1-30250.m4s?os=bcache"
    mcdn_flac = "https://xy9x8x7x6xy.mcdn.bilivideo.cn/v1/resource/99-1-30251.m4s?os=bcache"
    upos_flac = "https://upos-sz-estgcos.bilivideo.com/upgcxcode/99-1-30251.m4s?os=estgcos"
    mcdn_durl = "https://xy1x1x1x1xy.mcdn.bilivideo.cn/v1/resource/legacy.mp4"
    upos_durl = "https://upos-sz-mirrorbd.bilivideo.com/upgcxcode/legacy.mp4"

    original: dict[str, Any] = {
        "dash": {
            "video": [
                {
                    "id": 80,
                    "baseUrl": mcdn_v,
                    "base_url": mcdn_v,
                    "backupUrl": [upos_v],
                    "backup_url": [upos_v],
                },
                {
                    "id": 64,
                    "baseUrl": upos_v,
                    "backupUrl": [mcdn_v],
                },
            ],
            "audio": [{"id": 30280, "base_url": mcdn_a, "backup_url": [upos_a]}],
            "dolby": {"audio": [{"id": 30250, "baseUrl": mcdn_dolby, "backupUrl": [bcache_dolby]}]},
            "flac": {"audio": {"id": 30251, "baseUrl": mcdn_flac, "backupUrl": [upos_flac]}},
        },
        "durl": [{"url": mcdn_durl, "backup_url": [upos_durl], "length": 1000, "size": 2048}],
    }

    rewritten, count = cdn.rewrite_play_info_urls(original)
    assert count == 5
    # Input dictionary remains completely unmutated.
    assert original["dash"]["video"][0]["baseUrl"] == mcdn_v
    assert original["dash"]["video"][0]["base_url"] == mcdn_v
    assert original["dash"]["flac"]["audio"]["baseUrl"] == mcdn_flac
    assert original["durl"][0]["url"] == mcdn_durl

    assert rewritten["dash"]["video"][0]["baseUrl"] == upos_v
    assert rewritten["dash"]["video"][0]["base_url"] == upos_v
    assert rewritten["dash"]["video"][0]["backupUrl"] == [mcdn_v]
    assert rewritten["dash"]["video"][1]["baseUrl"] == upos_v
    assert rewritten["dash"]["audio"][0]["base_url"] == upos_a
    assert rewritten["dash"]["dolby"]["audio"][0]["baseUrl"] == bcache_dolby
    assert rewritten["dash"]["flac"]["audio"]["baseUrl"] == upos_flac
    assert rewritten["durl"][0]["url"] == upos_durl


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

    # Global yt-dlp extractor class is untouched.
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

    # Cached subclass is reused across instances while stats remain strictly isolated.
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


def test_download_to_staging_forwards_buffer_timeout_and_sanitizes_errors(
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
    assert len(captured_params) == 1
    assert captured_params[0]["buffersize"] == ytdlp_adapter.DEFAULT_BUFFERSIZE
    assert captured_params[0]["socket_timeout"] == 23.5

    # Verify MediaService threads AppConfig.network.timeout into download_to_staging.
    recorded_timeouts: list[float] = []

    def fake_dl(
        _url: str, *, staging_path: Path, timeout: float = 0.0, **_kw: Any
    ) -> StagedDownload:
        recorded_timeouts.append(timeout)
        p = staging_path / "download.mp4"
        p.write_bytes(b"vid")
        return StagedDownload(filepath=p, title="T", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda _p, _e: False)
    svc = MediaService(AppConfig(network=NetworkConfig(timeout=31.0)), ffmpeg_bin="ffmpeg")
    res = svc.download(
        "http://127.0.0.1:9999/test.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=tmp_path / "out"),
    )
    assert res.status == TaskStatus.SUCCEEDED
    assert recorded_timeouts == [31.0]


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
            # Staging dir must be clean before the fallback attempt starts.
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


def test_container_metadata_ffmetadata_escaping_and_opt_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    meta = ff.ContainerMetadata(
        title="标题=含#分号;与\\反斜杠",
        artist="UP主",
        date="2026-12-25",
        genre="科学科普",
        description="第一行\r\n第二行=值",
        comment=f"https://www.bilibili.com/video/{BV}",
    )
    rendered = meta.to_ffmetadata()
    assert rendered.startswith(";FFMETADATA1\n")
    assert r"title=标题\=含\#分号\;与\\反斜杠" in rendered
    assert "description=第一行\\\n第二行\\=值" in rendered
    assert f"comment=https://www.bilibili.com/video/{BV}" in rendered
    assert ff.ContainerMetadata().is_empty() is True

    # Verify embed_metadata=False skips embed_media_metadata completely.
    def view_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 500,
                        "bvid": BV,
                        "title": "不写元数据",
                        "owner": {"name": "作者"},
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        return httpx.Response(404)

    def fake_dl(_url: str, *, staging_path: Path, **_kw: Any) -> StagedDownload:
        staged = staging_path / "download.mp4"
        staged.write_bytes(b"mp4-bytes")
        return StagedDownload(filepath=staged, title="不写元数据", ext="mp4", bvid=BV)

    monkeypatch.setattr(ytdlp_adapter, "download_to_staging", fake_dl)
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda _p, _e, **_kw: False)
    monkeypatch.setattr(
        ff,
        "embed_media_metadata",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not embed metadata")),
    )

    svc = MediaService(AppConfig(), ffmpeg_bin="ffmpeg")
    with BiliHttpClient(transport=httpx.MockTransport(view_handler)) as http:
        res = svc.download(
            BV,
            MediaRequest(
                mode=MediaMode.VIDEO,
                output_dir=tmp_path / "out",
                embed_metadata=False,
            ),
            http=http,
        )
    assert res.status == TaskStatus.SUCCEEDED
