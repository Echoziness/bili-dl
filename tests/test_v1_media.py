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
    MediaMode,
    MediaRequest,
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
    monkeypatch.setattr(ff, "repair_flac_video_container", lambda path, exe: False)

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
        lambda _v, _a, _exe: (_ for _ in ()).throw(PostProcessError("extract boom")),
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

    def fake_extract(source_video: Path, dest_audio: Path, _exe: str) -> None:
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
