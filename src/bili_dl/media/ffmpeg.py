"""FFmpeg discovery and lossless container remux / single-pass audio extraction.

Preserves all original codecs, sample rates, bit depths, and channel layouts:
- Explicitly passes ``-f mp4`` so ``.m4a`` never selects the restricted iPod muxer
  that rejects Bilibili Hi-Res FLAC and E-AC-3 tracks.
- Disables MP4 edit lists (``-use_editlist 0``) strictly for ``fLaC`` tracks via
  structured ISO BMFF inspection, keeping AAC priming delay handling intact.
- Restores FLAC tail packets hidden by merger edit lists in MP4 videos using
  ``-ignore_editlist 1`` + ``-movflags +faststart+negative_cts_offsets``.
- Performs audio extraction in a single atomic pass with ``+faststart``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..core.errors import PostProcessError
from . import isobmff

REPAIR_MIN_SIZE_RATIO = 0.5
_MAX_METADATA_DESC_CHARS = 4000


def _escape_ffmetadata(value: str) -> str:
    cleaned = value.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for ch in cleaned:
        if ch in {"\\", "=", ";", "#", "\n"}:
            out.append("\\")
        out.append(ch)
    return "".join(out)


@dataclass(frozen=True)
class ContainerMetadata:
    """Display-safe public video metadata embedded into MP4/M4A containers via ffmetadata."""

    title: str = ""
    artist: str = ""
    album: str = ""
    date: str = ""
    genre: str = ""
    description: str = ""
    comment: str = ""

    def is_empty(self) -> bool:
        return not any(
            (
                self.title,
                self.artist,
                self.album,
                self.date,
                self.genre,
                self.description,
                self.comment,
            )
        )

    def to_ffmetadata(self) -> str:
        lines = [";FFMETADATA1"]
        desc = self.description.strip()
        if len(desc) > _MAX_METADATA_DESC_CHARS:
            desc = desc[:_MAX_METADATA_DESC_CHARS].rstrip() + "..."
        fields = (
            ("title", self.title.strip()),
            ("artist", self.artist.strip()),
            ("album", self.album.strip()),
            ("date", self.date.strip()),
            ("genre", self.genre.strip()),
            ("description", desc),
            ("comment", self.comment.strip()),
        )
        for key, val in fields:
            if val:
                lines.append(f"{key}={_escape_ffmetadata(val)}")
        return "\n".join(lines) + "\n"


@contextlib.contextmanager
def _ffmetadata_file(
    directory: Path, metadata: Optional[ContainerMetadata]
) -> Iterator[Optional[Path]]:
    if metadata is None or metadata.is_empty():
        yield None
        return
    meta_path = directory / f"._meta_{uuid.uuid4().hex[:8]}.ffmeta"
    try:
        meta_path.write_text(metadata.to_ffmetadata(), encoding="utf-8", newline="\n")
        yield meta_path
    finally:
        with contextlib.suppress(OSError):
            meta_path.unlink(missing_ok=True)


def _find_frozen_ffmpeg() -> Optional[str]:
    """Locate a bundled FFmpeg binary inside a PyInstaller onedir package."""
    if not getattr(sys, "frozen", False):
        return None
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        roots.append(Path(meipass))
    roots.append(Path(sys.executable).resolve().parent)
    for root in roots:
        candidate = root / "bin" / exe_name
        if candidate.is_file():
            return str(candidate)
    return None


def _windows_creationflags() -> int:
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def find_ffmpeg() -> Optional[str]:
    """Resolve explicit ``IMAGEIO_FFMPEG_EXE``, frozen bundled binary, imageio-ffmpeg, or PATH.

    An explicit environment override is strictly validated via ``-version`` and
    never silently replaced with another executable when invalid.
    """
    override = os.environ.get("IMAGEIO_FFMPEG_EXE")
    if override:
        executable = shutil.which(override)
        if not executable:
            return None
        try:
            result = subprocess.run(
                [executable, "-version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                creationflags=_windows_creationflags(),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return executable if result.returncode == 0 else None

    frozen_ffmpeg = _find_frozen_ffmpeg()
    if frozen_ffmpeg is not None:
        return frozen_ffmpeg

    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        candidate: str = get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return shutil.which("ffmpeg")
    return shutil.which(candidate) or shutil.which("ffmpeg")


def _run_ffmpeg(args: list[str]) -> tuple[int, str]:
    """Run FFmpeg with UTF-8 diagnostic decoding, isolated stdin, and no console flash."""
    cmd = list(args)
    if cmd and "-nostdin" not in cmd:
        cmd.insert(1, "-nostdin")
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_windows_creationflags(),
        )
    except OSError as exc:
        return 1, str(exc)
    return result.returncode, result.stderr.strip()


def _stderr_detail(stderr: str) -> str:
    if not stderr:
        return ""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return f": {lines[-1]}" if lines else ""


def _audio_muxer_args(source: Path) -> list[str]:
    args = ["-f", "mp4"]
    if isobmff.has_flac_sample_entry(source):
        args.extend(["-use_editlist", "0"])
    return args


def _cfa_enabled() -> bool:
    """Best-effort Windows Controlled Folder Access registry check."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows Defender\Windows Defender Exploit Guard"
            r"\Controlled Folder Access",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "EnableControlledFolderAccess")
            return int(value) == 1
        finally:
            winreg.CloseKey(key)
    except OSError:
        return False


def _cfa_hint(path: Path) -> Optional[str]:
    """Return a targeted hint when Windows Defender CFA plausibly blocked writing."""
    if sys.platform != "win32":
        return None
    parent = path.parent
    if not parent.exists() or not os.access(parent, os.W_OK):
        return None
    if not _cfa_enabled():
        return None
    return (
        "目标目录存在且可写，但文件未能创建——可能被 Windows 受控文件夹访问（CFA）拦截；"
        "请将当前 ffmpeg 加入白名单（详见 docs/usage.md 常见问题）。"
    )


def _format_failure(prefix: str, stderr: str, target_path: Path) -> str:
    detail = _stderr_detail(stderr)
    hint = _cfa_hint(target_path)
    base = f"{prefix}{detail}"
    return f"{base}；{hint}" if hint else base


_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def prepare_cover_image(source_cover: Path, directory: Path, ffmpeg_bin: str) -> Path:
    """Return a JPEG/PNG cover path suitable for MP4/M4A ``attached_pic`` embedding.

    JPEG and PNG images are returned untouched (zero re-encoding). Other image
    formats such as WebP are transcoded to a single-frame JPEG in *directory*.
    """
    try:
        with source_cover.open("rb") as handle:
            header = handle.read(16)
    except OSError as exc:
        raise PostProcessError(f"无法读取封面图片：{exc}") from exc

    if not header:
        raise PostProcessError("封面图片为空，无法内嵌")
    if header.startswith(_JPEG_MAGIC) or header.startswith(_PNG_MAGIC):
        return source_cover

    converted = directory / f"._cover_{uuid.uuid4().hex[:8]}.jpg"
    rc, stderr = _run_ffmpeg(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source_cover),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(converted),
        ]
    )
    if rc != 0 or not converted.exists() or converted.stat().st_size == 0:
        with contextlib.suppress(OSError):
            converted.unlink(missing_ok=True)
        raise PostProcessError(_format_failure("封面转码为 JPEG 失败", stderr, converted))
    return converted


@contextlib.contextmanager
def _prepared_cover(
    directory: Path, cover_path: Optional[Path], ffmpeg_bin: str
) -> Iterator[Optional[Path]]:
    if cover_path is None:
        yield None
        return
    prepared = prepare_cover_image(cover_path, directory, ffmpeg_bin)
    try:
        yield prepared
    finally:
        if prepared != cover_path:
            with contextlib.suppress(OSError):
                prepared.unlink(missing_ok=True)


def _build_input_args(
    ffmpeg_bin: str,
    source: Path,
    *,
    meta_path: Optional[Path],
    cover_img: Optional[Path],
    pre_input: tuple[str, ...] = (),
) -> tuple[list[str], Optional[int], Optional[int]]:
    cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", *pre_input, "-i", str(source)]
    next_idx = 1
    meta_idx: Optional[int] = None
    cover_idx: Optional[int] = None
    if meta_path is not None:
        meta_idx = next_idx
        next_idx += 1
        cmd.extend(["-f", "ffmetadata", "-i", str(meta_path)])
    if cover_img is not None:
        cover_idx = next_idx
        next_idx += 1
        cmd.extend(["-i", str(cover_img)])
    return cmd, meta_idx, cover_idx


def repair_audio_container(
    source: Path,
    ffmpeg_bin: str,
    *,
    dest: Optional[Path] = None,
    metadata: Optional[ContainerMetadata] = None,
    cover_path: Optional[Path] = None,
) -> Path:
    """Lossless zero-copy remux to a faststart ISOM container.

    If *dest* is omitted, atomically replaces *source* via a sibling temporary file.
    On failure, raises :class:`PostProcessError` and preserves *source*.
    """
    if not source.exists():
        raise PostProcessError(f"待整理的音频文件不存在：{source}")

    in_place = dest is None
    output = (
        source.with_name(f"._remux_{source.stem}_{uuid.uuid4().hex[:8]}.m4a")
        if dest is None
        else dest
    )

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PostProcessError(f"无法创建音频输出目录：{exc}") from exc

    try:
        with (
            _ffmetadata_file(output.parent, metadata) as meta_path,
            _prepared_cover(output.parent, cover_path, ffmpeg_bin) as cover_img,
        ):
            cmd, meta_idx, cover_idx = _build_input_args(
                ffmpeg_bin, source, meta_path=meta_path, cover_img=cover_img
            )
            cmd.extend(["-map", "0:a"])
            if cover_idx is not None:
                cmd.extend(["-map", f"{cover_idx}:v:0"])
            cmd.extend(["-c:a", "copy"])
            if cover_idx is not None:
                cmd.extend(["-c:v", "copy", "-disposition:v:0", "attached_pic"])
            cmd.extend(
                [
                    "-map_metadata",
                    str(meta_idx) if meta_idx is not None else "0",
                    "-movflags",
                    "+faststart",
                    *_audio_muxer_args(source),
                    str(output),
                ]
            )
            rc, stderr = _run_ffmpeg(cmd)
        if rc != 0 or not output.exists():
            raise PostProcessError(_format_failure("音频容器整理失败", stderr, output))

        orig_size = source.stat().st_size
        new_size = output.stat().st_size
        if new_size <= orig_size * REPAIR_MIN_SIZE_RATIO:
            raise PostProcessError("音频容器整理输出异常截断，已保留原文件")

        if in_place:
            os.replace(output, source)
            return source
        return output
    except PostProcessError:
        with contextlib.suppress(OSError):
            output.unlink(missing_ok=True)
        raise
    except OSError as exc:
        with contextlib.suppress(OSError):
            output.unlink(missing_ok=True)
        raise PostProcessError(f"音频容器整理写入失败：{exc}") from exc


def extract_audio_single_pass(
    video_path: Path,
    output_path: Path,
    ffmpeg_bin: str,
    *,
    metadata: Optional[ContainerMetadata] = None,
    cover_path: Optional[Path] = None,
) -> Path:
    """Extract the primary audio stream into a faststart MP4/M4A in a single FFmpeg pass."""
    if not video_path.exists():
        raise PostProcessError(f"待提取音频的视频文件不存在：{video_path}")

    temp_path = output_path.with_name(f"._extract_{output_path.stem}_{uuid.uuid4().hex[:8]}.m4a")
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PostProcessError(f"无法创建音频输出目录：{exc}") from exc

    try:
        with (
            _ffmetadata_file(output_path.parent, metadata) as meta_path,
            _prepared_cover(output_path.parent, cover_path, ffmpeg_bin) as cover_img,
        ):
            cmd, meta_idx, cover_idx = _build_input_args(
                ffmpeg_bin, video_path, meta_path=meta_path, cover_img=cover_img
            )
            if cover_idx is not None:
                cmd.extend(
                    [
                        "-map",
                        "0:a:0",
                        "-map",
                        f"{cover_idx}:v:0",
                        "-c:a",
                        "copy",
                        "-c:v",
                        "copy",
                        "-disposition:v:0",
                        "attached_pic",
                    ]
                )
            else:
                cmd.extend(["-map", "0:a:0", "-vn", "-c:a", "copy"])

            cmd.extend(
                [
                    "-map_metadata",
                    str(meta_idx) if meta_idx is not None else "0",
                    "-movflags",
                    "+faststart",
                    *_audio_muxer_args(video_path),
                    str(temp_path),
                ]
            )
            rc, stderr = _run_ffmpeg(cmd)
        if rc != 0 or not temp_path.exists() or temp_path.stat().st_size == 0:
            raise PostProcessError(_format_failure("独立音频提取失败", stderr, output_path))
        os.replace(temp_path, output_path)
        return output_path
    except PostProcessError:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise PostProcessError(f"独立音频提取写入失败：{exc}") from exc


def repair_flac_video_container(
    video_path: Path,
    ffmpeg_bin: str,
    *,
    metadata: Optional[ContainerMetadata] = None,
    cover_path: Optional[Path] = None,
) -> bool:
    """Restore FLAC tail packets hidden by merger MP4 edit lists, preserving video PTS.

    Returns ``True`` if a FLAC video container was remuxed, ``False`` if *video_path*
    contains no FLAC track (ordinary AAC videos are untouched).
    """
    if not isobmff.has_flac_sample_entry(video_path):
        return False

    temporary = video_path.with_name(f"._flacfix_{video_path.stem}_{uuid.uuid4().hex[:8]}.mp4")
    try:
        with (
            _ffmetadata_file(video_path.parent, metadata) as meta_path,
            _prepared_cover(video_path.parent, cover_path, ffmpeg_bin) as cover_img,
        ):
            cmd, meta_idx, cover_idx = _build_input_args(
                ffmpeg_bin,
                video_path,
                meta_path=meta_path,
                cover_img=cover_img,
                pre_input=("-ignore_editlist", "1"),
            )
            if cover_idx is not None:
                cmd.extend(
                    [
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a?",
                        "-map",
                        f"{cover_idx}:v:0",
                        "-c",
                        "copy",
                        "-disposition:v:1",
                        "attached_pic",
                    ]
                )
            else:
                cmd.extend(["-map", "0", "-c", "copy"])

            cmd.extend(
                [
                    "-map_metadata",
                    str(meta_idx) if meta_idx is not None else "0",
                    "-movflags",
                    "+faststart+negative_cts_offsets",
                    "-f",
                    "mp4",
                    "-use_editlist",
                    "0",
                    str(temporary),
                ]
            )
            rc, stderr = _run_ffmpeg(cmd)
        if rc != 0 or not temporary.exists():
            raise PostProcessError(
                _format_failure("视频内 FLAC 音轨容器整理失败", stderr, video_path)
            )
        if temporary.stat().st_size <= video_path.stat().st_size * REPAIR_MIN_SIZE_RATIO:
            raise PostProcessError("视频内 FLAC 音轨容器整理输出异常截断，已保留原视频")
        os.replace(temporary, video_path)
        return True
    except PostProcessError:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    except OSError as exc:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise PostProcessError(f"视频内 FLAC 音轨容器整理写入失败：{exc}") from exc


def embed_media_metadata(
    media_path: Path,
    ffmpeg_bin: str,
    metadata: Optional[ContainerMetadata] = None,
    *,
    cover_path: Optional[Path] = None,
) -> bool:
    """Write public metadata and/or ``attached_pic`` cover into an MP4 container."""
    has_meta = metadata is not None and not metadata.is_empty()
    if (not has_meta and cover_path is None) or not media_path.exists():
        return False

    temporary = media_path.with_name(f"._tag_{media_path.stem}_{uuid.uuid4().hex[:8]}.mp4")
    try:
        with (
            _ffmetadata_file(media_path.parent, metadata) as meta_path,
            _prepared_cover(media_path.parent, cover_path, ffmpeg_bin) as cover_img,
        ):
            cmd, meta_idx, cover_idx = _build_input_args(
                ffmpeg_bin, media_path, meta_path=meta_path, cover_img=cover_img
            )
            if cover_idx is not None:
                cmd.extend(
                    [
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a?",
                        "-map",
                        f"{cover_idx}:v:0",
                        "-c",
                        "copy",
                        "-disposition:v:1",
                        "attached_pic",
                    ]
                )
            else:
                cmd.extend(["-map", "0", "-c", "copy"])

            cmd.extend(
                [
                    "-map_metadata",
                    str(meta_idx) if meta_idx is not None else "0",
                    "-movflags",
                    "+faststart",
                    "-f",
                    "mp4",
                    str(temporary),
                ]
            )
            rc, stderr = _run_ffmpeg(cmd)
        if rc != 0 or not temporary.exists():
            raise PostProcessError(_format_failure("写入视频元数据失败", stderr, media_path))
        if temporary.stat().st_size <= media_path.stat().st_size * REPAIR_MIN_SIZE_RATIO:
            raise PostProcessError("写入视频元数据输出异常截断，已保留原视频")
        os.replace(temporary, media_path)
        return True
    except PostProcessError:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    except OSError as exc:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise PostProcessError(f"写入视频元数据失败：{exc}") from exc


def _build_mux_command(
    ffmpeg_bin: str,
    video_path: Path,
    audio_path: Optional[Path],
    meta_path: Optional[Path],
    cover_img: Optional[Path],
    temp_path: Path,
    *,
    has_flac: bool,
) -> list[str]:
    cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video_path)]
    next_idx = 1
    audio_idx: Optional[int] = None
    meta_idx: Optional[int] = None
    cover_idx: Optional[int] = None

    if audio_path is not None:
        audio_idx, next_idx = next_idx, next_idx + 1
        cmd.extend(["-i", str(audio_path)])
    if meta_path is not None:
        meta_idx, next_idx = next_idx, next_idx + 1
        cmd.extend(["-f", "ffmetadata", "-i", str(meta_path)])
    if cover_img is not None:
        cover_idx, next_idx = next_idx, next_idx + 1
        cmd.extend(["-i", str(cover_img)])

    cmd.extend(["-map", "0:v:0"])
    if audio_idx is not None:
        cmd.extend(["-map", f"{audio_idx}:a:0"])
    if cover_idx is not None:
        cmd.extend(["-map", f"{cover_idx}:v:0"])

    cmd.extend(["-c", "copy"])
    if cover_idx is not None:
        cmd.extend(["-disposition:v:1", "attached_pic"])
    if meta_idx is not None:
        cmd.extend(["-map_metadata", str(meta_idx)])

    movflags = "+faststart+negative_cts_offsets" if has_flac else "+faststart"
    cmd.extend(["-movflags", movflags, "-f", "mp4"])
    if has_flac:
        cmd.extend(["-use_editlist", "0"])
    cmd.append(str(temp_path))
    return cmd


def mux_dash_streams(
    video_path: Path,
    audio_path: Optional[Path],
    output_path: Path,
    ffmpeg_bin: str,
    *,
    metadata: Optional[ContainerMetadata] = None,
    cover_path: Optional[Path] = None,
) -> Path:
    """Mux DASH video + optional audio + metadata + cover into a faststart MP4 in one pass."""
    if not video_path.exists():
        raise PostProcessError(f"待封装的视频流不存在：{video_path}")
    if audio_path is not None and not audio_path.exists():
        raise PostProcessError(f"待封装的音频流不存在：{audio_path}")

    temp_path = output_path.with_name(f"._mux_{output_path.stem}_{uuid.uuid4().hex[:8]}.mp4")
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PostProcessError(f"无法创建视频输出目录：{exc}") from exc

    has_flac = audio_path is not None and isobmff.has_flac_sample_entry(audio_path)
    try:
        with (
            _ffmetadata_file(output_path.parent, metadata) as meta_path,
            _prepared_cover(output_path.parent, cover_path, ffmpeg_bin) as cover_img,
        ):
            cmd = _build_mux_command(
                ffmpeg_bin,
                video_path,
                audio_path,
                meta_path,
                cover_img,
                temp_path,
                has_flac=has_flac,
            )
            rc, stderr = _run_ffmpeg(cmd)
        if rc != 0 or not temp_path.exists():
            raise PostProcessError(_format_failure("音视频流封装失败", stderr, output_path))

        expected_min = video_path.stat().st_size * REPAIR_MIN_SIZE_RATIO
        if temp_path.stat().st_size <= expected_min:
            raise PostProcessError("音视频流封装输出异常截断")
        os.replace(temp_path, output_path)
        return output_path
    except PostProcessError:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise PostProcessError(f"音视频流封装写入失败：{exc}") from exc
