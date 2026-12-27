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


def test_find_ffmpeg_falls_back_to_path_when_imageio_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
    fake_mod = types.ModuleType("imageio_ffmpeg")

    def _boom() -> str:
        raise RuntimeError("No bundled ffmpeg for android-aarch64")

    fake_mod.get_ffmpeg_exe = _boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", fake_mod)
    monkeypatch.setattr(
        ff.shutil, "which", lambda cmd: "/usr/bin/ffmpeg" if cmd == "ffmpeg" else None
    )

    assert ff.find_ffmpeg() == "/usr/bin/ffmpeg"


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


def _ffmpeg_probe_text(ffmpeg_bin: str, media_path: Path) -> str:
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-i", str(media_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.stderr


def _synth_cover_and_media(ffmpeg_bin: str, tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
    jpg_cover = tmp_path / "cover.jpg"
    webp_cover = tmp_path / "cover.webp"
    mp4_aac = tmp_path / "sample_aac.mp4"
    m4a_aac = tmp_path / "sample_aac.m4a"
    m4a_flac = tmp_path / "sample_flac.m4a"

    for args in (
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x00A1D6:s=64x64:d=0.1",
            "-frames:v",
            "1",
            str(jpg_cover),
        ],
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0xFB7299:s=64x64:d=0.1",
            "-frames:v",
            "1",
            str(webp_cover),
        ],
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x90:d=0.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(mp4_aac),
        ],
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-c:a",
            "aac",
            "-f",
            "mp4",
            str(m4a_aac),
        ],
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-c:a",
            "flac",
            "-strict",
            "-2",
            "-f",
            "mp4",
            str(m4a_flac),
        ],
    ):
        res = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        assert res.returncode == 0, res.stderr

    return jpg_cover, webp_cover, mp4_aac, m4a_aac, m4a_flac


def test_real_ffmpeg_cover_prepare_and_attached_pic_embedding(tmp_path: Path) -> None:
    ffmpeg_bin = ff.find_ffmpeg()
    if ffmpeg_bin is None:
        pytest.skip("bundled ffmpeg not available")

    jpg_cover, webp_cover, mp4_aac, m4a_aac, m4a_flac = _synth_cover_and_media(ffmpeg_bin, tmp_path)

    # JPEG passes through untouched; WebP converts cleanly to JPEG
    assert ff.prepare_cover_image(jpg_cover, tmp_path, ffmpeg_bin) == jpg_cover
    converted = ff.prepare_cover_image(webp_cover, tmp_path, ffmpeg_bin)
    assert converted != webp_cover and converted.read_bytes().startswith(b"\xff\xd8\xff")

    meta = ff.ContainerMetadata(title="封面测试", artist="作者")

    # 1. Embed metadata + attached_pic into MP4
    assert ff.embed_media_metadata(mp4_aac, ffmpeg_bin, meta, cover_path=jpg_cover) is True
    mp4_probe = _ffmpeg_probe_text(ffmpeg_bin, mp4_aac)
    assert "(attached pic)" in mp4_probe
    assert "封面测试" in mp4_probe

    # 2. Extract audio from MP4 (which already carries an attached_pic) and embed cover into M4A
    extracted_m4a = tmp_path / "extracted.m4a"
    ff.extract_audio_single_pass(
        mp4_aac, extracted_m4a, ffmpeg_bin, metadata=meta, cover_path=webp_cover
    )
    extracted_probe = _ffmpeg_probe_text(ffmpeg_bin, extracted_m4a)
    assert "(attached pic)" in extracted_probe
    assert "Audio: aac" in extracted_probe

    # 3. Repair AAC M4A and FLAC M4A with attached_pic
    ff.repair_audio_container(m4a_aac, ffmpeg_bin, metadata=meta, cover_path=jpg_cover)
    assert "(attached pic)" in _ffmpeg_probe_text(ffmpeg_bin, m4a_aac)

    ff.repair_audio_container(m4a_flac, ffmpeg_bin, metadata=meta, cover_path=jpg_cover)
    flac_probe = _ffmpeg_probe_text(ffmpeg_bin, m4a_flac)
    assert "(attached pic)" in flac_probe
    assert "Audio: flac" in flac_probe
    assert isobmff.has_flac_sample_entry(m4a_flac) is True

    # 4. Single-pass DASH mux: video + FLAC audio + metadata + attached_pic
    video_only = tmp_path / "video_only.m4s"
    res = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(mp4_aac),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "mp4",
            str(video_only),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr
    muxed_flac = tmp_path / "muxed_flac.mp4"
    ff.mux_dash_streams(
        video_only, m4a_flac, muxed_flac, ffmpeg_bin, metadata=meta, cover_path=jpg_cover
    )
    mux_probe = _ffmpeg_probe_text(ffmpeg_bin, muxed_flac)
    assert "Video: h264" in mux_probe
    assert "Audio: flac" in mux_probe
    assert "(attached pic)" in mux_probe
    assert "封面测试" in mux_probe
    assert isobmff.has_flac_sample_entry(muxed_flac) is True


def test_run_ffmpeg_isolates_stdin_and_sets_no_window_on_win32(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        recorded["cmd"] = cmd
        recorded["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ff.subprocess, "run", fake_run)
    monkeypatch.setattr(ff.sys, "platform", "win32")
    monkeypatch.setattr(ff.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    rc, _stderr = ff._run_ffmpeg(["ffmpeg.exe", "-y", "-i", "a.mp4", "b.mp4"])
    assert rc == 0
    assert recorded["cmd"] == ["ffmpeg.exe", "-nostdin", "-y", "-i", "a.mp4", "b.mp4"]
    kwargs = recorded["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["creationflags"] == 0x08000000


def test_isobmff_has_audio_track_and_extract_uses_mandatory_audio_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import struct

    def _box(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", len(payload) + 8, kind) + payload

    def _hdlr(handler_type: bytes) -> bytes:
        return _box(b"hdlr", b"\x00" * 8 + handler_type + b"\x00" * 12)

    video_only = tmp_path / "video_only.mp4"
    video_only.write_bytes(_box(b"moov", _box(b"trak", _box(b"mdia", _hdlr(b"vide")))))
    av_file = tmp_path / "av.mp4"
    av_file.write_bytes(
        _box(
            b"moov",
            _box(b"trak", _box(b"mdia", _hdlr(b"vide")))
            + _box(b"trak", _box(b"mdia", _hdlr(b"soun"))),
        )
    )
    non_mp4 = tmp_path / "raw.bin"
    non_mp4.write_bytes(b"not-an-iso-bmff-container")

    assert isobmff.has_audio_track(video_only) is False
    assert isobmff.has_audio_track(av_file) is True
    assert isobmff.has_audio_track(non_mp4) is None

    captured_cmds: list[list[str]] = []

    def fake_run_ffmpeg(cmd: list[str]) -> tuple[int, str]:
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"m4a")
        return 0, ""

    monkeypatch.setattr(ff, "_run_ffmpeg", fake_run_ffmpeg)
    ff.extract_audio_single_pass(av_file, tmp_path / "out.m4a", "ffmpeg")
    assert captured_cmds and "0:a:0" in captured_cmds[0] and "0:a:0?" not in captured_cmds[0]
