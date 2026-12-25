"""Unit tests for media format selectors, FFmpeg discovery/diagnostics, metadata, and ISO BMFF."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from bili_dl.core import (
    AudioCodecPreference,
    MediaMode,
    MediaRequest,
    PostProcessError,
    QualityPreference,
    VideoCodecPreference,
)
from bili_dl.media import (
    FMT_AUDIO_DEFAULT,
    FMT_AV_DEFAULT,
    build_format_selector,
    isobmff,
)
from bili_dl.media import ffmpeg as ff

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


def test_container_metadata_ffmetadata_escaping_and_empty_check() -> None:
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
