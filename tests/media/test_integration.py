"""Real bundled FFmpeg and in-process yt-dlp integration tests over loopback HTTP."""

from __future__ import annotations

import functools
import http.server
import re
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from bili_dl.auth import Credential
from bili_dl.core import (
    AppConfig,
    ArtifactKind,
    CancelToken,
    ConflictPolicy,
    Event,
    MediaMode,
    MediaRequest,
    PostProcessError,
    ProgressEvent,
    StageEvent,
    TaskStatus,
)
from bili_dl.media import MediaService, ffmpeg, isobmff, ytdlp_adapter

pytestmark = pytest.mark.media


def _run_ffmpeg(
    executable: str, *args: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [executable, "-y", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=30,
        cwd=cwd,
    )


def _audio_hash(executable: str, path: Path, codec: str) -> str:
    return _run_ffmpeg(
        executable,
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-c:a",
        codec,
        "-f",
        "hash",
        "-hash",
        "sha256",
        "-",
    ).stdout.strip()


def _assert_media(executable: str, path: Path, *, video: bool, audio: bool) -> None:
    assert path.is_file() and path.stat().st_size > 1000
    _run_ffmpeg(executable, "-xerror", "-i", str(path), "-f", "null", "-")
    inspection = subprocess.run(
        [executable, "-hide_banner", "-i", str(path)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    assert ("Video:" in inspection.stderr) == video
    assert ("Audio:" in inspection.stderr) == audio
    duration = re.search(r"Duration: (\d+):(\d+):([\d.]+)", inspection.stderr)
    assert duration is not None
    assert (
        sum(float(t) * scale for t, scale in zip(duration.groups(), (3600, 60, 1), strict=True))
        >= 1.9
    )
    if not video:
        boxes = isobmff.top_level_boxes(path)
        assert boxes.index(b"moov") < boxes.index(b"mdat")


def test_invalid_unicode_audio_keeps_original_and_raises(tmp_path: Path) -> None:
    executable = ffmpeg.find_ffmpeg()
    assert executable is not None
    audio = tmp_path / "损坏音频🌟.m4a"
    content = b"not valid media"
    audio.write_bytes(content)
    with pytest.raises(PostProcessError):
        ffmpeg.repair_audio_container(audio, executable)
    assert audio.read_bytes() == content
    assert not list(tmp_path.glob("._remux_*.m4a"))


def test_repair_preserves_aac_encoder_delay(tmp_path: Path) -> None:
    executable = ffmpeg.find_ffmpeg()
    assert executable is not None
    path = tmp_path / "aac-with-priming.m4a"
    _run_ffmpeg(
        executable,
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000",
        "-t",
        "2",
        "-c:a",
        "aac",
        str(path),
    )
    before = _audio_hash(executable, path, "pcm_s32le")
    ffmpeg.repair_audio_container(path, executable)
    assert before == _audio_hash(executable, path, "pcm_s32le")
    _assert_media(executable, path, video=False, audio=True)


@pytest.fixture(scope="module")
def samples(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, str, Path, list[str]]]:
    directory = tmp_path_factory.mktemp("managed-media-v1")
    executable = ffmpeg.find_ffmpeg()
    assert executable is not None
    progressive = directory / "sample.mp4"
    _run_ffmpeg(
        executable,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=128x96:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440",
        "-t",
        "2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        str(progressive),
    )
    _run_ffmpeg(
        executable,
        "-i",
        str(progressive),
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-c",
        "copy",
        "-seg_duration",
        "1",
        "-f",
        "dash",
        str(directory / "sample.mpd"),
        cwd=directory,
    )
    _run_ffmpeg(
        executable,
        "-i",
        str(progressive),
        "-vn",
        "-c:a",
        "copy",
        "-movflags",
        "+dash",
        str(directory / "sample.m4a"),
    )
    for codec in ("flac", "eac3", "alac"):
        video = directory / f"premium-{codec}.mp4"
        audio_options = (
            ["-ac", "6", "-ar", "48000"]
            if codec == "eac3"
            else ["-sample_fmt", "s32", "-ar", "96000"]
        )
        _run_ffmpeg(
            executable,
            "-i",
            str(progressive),
            "-c:v",
            "copy",
            "-c:a",
            codec,
            *audio_options,
            str(video),
        )
        _run_ffmpeg(
            executable,
            "-i",
            str(video),
            "-vn",
            "-c:a",
            "copy",
            *(["-bsf:a", "setts=duration=0"] if codec == "flac" else []),
            "-movflags",
            "+frag_keyframe+delay_moov" if codec == "eac3" else "+dash",
            "-f",
            "mp4",
            str(directory / f"premium-{codec}.m4a"),
        )
    _run_ffmpeg(
        executable,
        "-i",
        str(directory / "premium-flac.mp4"),
        "-i",
        str(directory / "premium-flac.m4a"),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c",
        "copy",
        str(directory / "premium-flac-with-edits.mp4"),
    )

    seen_cookies: list[str] = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self) -> None:
            seen_cookies.append(self.headers.get("Cookie", ""))
            super().do_GET()

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0),
        functools.partial(Handler, directory=str(directory)),
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", executable, directory, seen_cookies
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("mode", "resource"),
    [
        (MediaMode.VIDEO, "sample.mpd"),
        (MediaMode.ALL, "sample.mpd"),
        (MediaMode.AUDIO, "sample.mpd"),
        (MediaMode.VIDEO, "sample.mp4"),
        (MediaMode.ALL, "sample.mp4"),
        (MediaMode.AUDIO, "sample.m4a"),
        (MediaMode.AUDIO, "premium-flac.m4a"),
        (MediaMode.ALL, "premium-flac.mp4"),
        (MediaMode.AUDIO, "premium-eac3.m4a"),
        (MediaMode.ALL, "premium-eac3.mp4"),
        (MediaMode.AUDIO, "premium-alac.m4a"),
        (MediaMode.ALL, "premium-alac.mp4"),
        (MediaMode.ALL, "premium-flac-with-edits.mp4"),
        (MediaMode.VIDEO, "premium-flac-with-edits.mp4"),
    ],
)
def test_inprocess_ytdlp_and_single_pass_ffmpeg_pipeline(
    samples: tuple[str, str, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: MediaMode,
    resource: str,
) -> None:
    base, executable, source_directory, _seen = samples
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
    monkeypatch.chdir(tmp_path)
    # Nearby yt-dlp.conf must not influence in-process YoutubeDL.
    (tmp_path / "yt-dlp.conf").write_text("--format nonexistent-format\n", encoding="utf-8")
    assert ffmpeg.find_ffmpeg() == executable
    assert ytdlp_adapter.ytdlp_available()

    events: list[Event] = []
    svc = MediaService(AppConfig(), proxy="", ffmpeg_bin=executable)
    result = svc.download(
        f"{base}/{resource}",
        MediaRequest(
            mode=mode,
            output_dir=tmp_path / "video output",
            audio_dir=tmp_path / "audio output",
            conflict=ConflictPolicy.OVERWRITE,
        ),
        on_event=events.append,
    )

    assert result.status == TaskStatus.SUCCEEDED, result
    assert any(isinstance(ev, StageEvent) and ev.stage == "downloading" for ev in events)
    assert any(isinstance(ev, ProgressEvent) for ev in events)

    by_kind = {art.kind: art.path for art in result.artifacts}
    if mode == MediaMode.AUDIO:
        assert list(by_kind) == [ArtifactKind.AUDIO]
        _assert_media(executable, by_kind[ArtifactKind.AUDIO], video=False, audio=True)
    elif mode == MediaMode.VIDEO:
        assert list(by_kind) == [ArtifactKind.VIDEO]
        _assert_media(executable, by_kind[ArtifactKind.VIDEO], video=True, audio=True)
    else:
        assert set(by_kind) == {ArtifactKind.VIDEO, ArtifactKind.AUDIO}
        _assert_media(executable, by_kind[ArtifactKind.VIDEO], video=True, audio=True)
        _assert_media(executable, by_kind[ArtifactKind.AUDIO], video=False, audio=True)

    # Zero staging directory leftovers
    for folder in (tmp_path / "video output", tmp_path / "audio output"):
        if folder.exists():
            assert not list(folder.glob(".bili-dl-stage-*"))

    if resource.startswith("premium-"):
        audio = by_kind.get(ArtifactKind.AUDIO) or by_kind[ArtifactKind.VIDEO]
        expected_codec = Path(resource).stem.split("-")[1]
        inspection = subprocess.run(
            [executable, "-hide_banner", "-i", str(audio)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        assert f"Audio: {expected_codec}" in inspection.stderr
        if expected_codec == "eac3":
            assert "48000 Hz, 5.1" in inspection.stderr
        else:
            assert "96000 Hz" in inspection.stderr and "24 bit" in inspection.stderr

        for audio_codec in ("copy", "pcm_s32le"):
            reference = source_directory / (
                "premium-flac.m4a" if "with-edits" in resource else resource
            )
            hashes = [_audio_hash(executable, target, audio_codec) for target in (reference, audio)]
            assert hashes[0] and hashes[0] == hashes[1]

        if "with-edits" in resource:
            frames = [
                _run_ffmpeg(
                    executable,
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-c",
                    "copy",
                    "-f",
                    "framehash",
                    "-",
                ).stdout.splitlines()
                for path in (source_directory / resource, by_kind[ArtifactKind.VIDEO])
            ]
            signatures = [
                [
                    (row.split(",")[2], row.rsplit(",", 1)[1])
                    for row in rows
                    if not row.startswith("#")
                ]
                for rows in frames
            ]
            assert signatures[0] and signatures[0] == signatures[1]


def test_direct_proxy_blocks_env_proxy_and_conflict_and_cancel_policies(
    samples: tuple[str, str, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, executable, _source, seen_cookies = samples
    # Even with an unreachable HTTP_PROXY in env, proxy="" must connect directly!
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

    out_dir = tmp_path / "out"
    svc = MediaService(AppConfig(), proxy="", ffmpeg_bin=executable)
    cred = Credential(sessdata="mem_only_sess", bili_jct="mem_only_csrf")
    seen_cookies.clear()

    # First download creates file cleanly, zero Netscape cookie files written to disk,
    # and Bilibili-scoped cookies are NEVER leaked to non-Bilibili loopback host!
    first = svc.download(
        f"{base}/sample.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=out_dir, conflict=ConflictPolicy.SKIP),
        credential=cred,
    )
    assert first.status == TaskStatus.SUCCEEDED
    first_path = first.artifacts[0].path
    assert first_path.is_file()
    assert not list(tmp_path.rglob("*.txt"))
    assert all("mem_only_sess" not in hdr for hdr in seen_cookies)

    # Second run with SKIP preserves existing file
    original_bytes = first_path.read_bytes()
    second = svc.download(
        f"{base}/sample.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=out_dir, conflict=ConflictPolicy.SKIP),
    )
    assert second.status == TaskStatus.SKIPPED
    assert second.artifacts[0].skipped is True
    assert first_path.read_bytes() == original_bytes

    # Third run with RENAME produces sample (1).mp4
    third = svc.download(
        f"{base}/sample.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=out_dir, conflict=ConflictPolicy.RENAME),
    )
    assert third.status == TaskStatus.SUCCEEDED
    assert third.artifacts[0].path.name == f"{first_path.stem} (1){first_path.suffix}"

    # Cooperative CancelToken inside progress hook aborts cleanly with zero leftover files
    cancel_dir = tmp_path / "cancelled"
    token = CancelToken()

    def cancel_on_progress(event: Any) -> None:
        if isinstance(event, ProgressEvent):
            token.cancel()

    cancelled = svc.download(
        f"{base}/sample.mp4",
        MediaRequest(mode=MediaMode.VIDEO, output_dir=cancel_dir),
        on_event=cancel_on_progress,
        cancel=token,
    )
    assert cancelled.status == TaskStatus.CANCELLED
    assert not list(cancel_dir.glob("*.mp4")) if cancel_dir.exists() else True
    assert not list(cancel_dir.glob(".bili-dl-stage-*")) if cancel_dir.exists() else True


def test_real_ffmpeg_container_metadata_preserves_pcm_bit_for_bit(
    samples: tuple[str, str, Path, list[str]],
    tmp_path: Path,
) -> None:
    _base, executable, source_dir, _seen = samples
    meta = ffmpeg.ContainerMetadata(
        title="测试视频标题",
        artist="B站UP主",
        album="多P合集",
        date="2026-12-25",
        genre="音乐现场",
        description="简介第一行\n简介第二行",
        comment="https://www.bilibili.com/video/BV1Got26ZE5K",
    )

    # 1) Non-FLAC MP4 video: embed_media_metadata writes tags & preserves AAC PCM SHA-256!
    aac_video = tmp_path / "aac_tagged.mp4"
    aac_video.write_bytes((source_dir / "sample.mp4").read_bytes())
    before_aac_pcm = _audio_hash(executable, aac_video, "pcm_s16le")
    assert ffmpeg.embed_media_metadata(aac_video, executable, meta) is True
    assert _audio_hash(executable, aac_video, "pcm_s16le") == before_aac_pcm

    dump_video = _run_ffmpeg(executable, "-i", str(aac_video), "-f", "ffmetadata", "-").stdout
    assert "title=测试视频标题" in dump_video
    assert "artist=B站UP主" in dump_video
    assert "date=2026-12-25" in dump_video
    assert "genre=音乐现场" in dump_video
    assert "comment=https://www.bilibili.com/video/BV1Got26ZE5K" in dump_video

    # 2) FLAC MP4 video + extracted M4A: repair + metadata in one pass preserves 24-bit FLAC PCM!
    flac_video = tmp_path / "flac_tagged.mp4"
    flac_video.write_bytes((source_dir / "premium-flac-with-edits.mp4").read_bytes())
    ref_flac_pcm = _audio_hash(executable, source_dir / "premium-flac.mp4", "pcm_s24le")
    assert ffmpeg.repair_flac_video_container(flac_video, executable, metadata=meta) is True
    assert _audio_hash(executable, flac_video, "pcm_s24le") == ref_flac_pcm

    extracted_m4a = tmp_path / "flac_tagged.m4a"
    ffmpeg.extract_audio_single_pass(flac_video, extracted_m4a, executable, metadata=meta)
    assert _audio_hash(executable, extracted_m4a, "pcm_s24le") == ref_flac_pcm
    dump_audio = _run_ffmpeg(executable, "-i", str(extracted_m4a), "-f", "ffmetadata", "-").stdout
    assert "title=测试视频标题" in dump_audio
    assert "artist=B站UP主" in dump_audio
