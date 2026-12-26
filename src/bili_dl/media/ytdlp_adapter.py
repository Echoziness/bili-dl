"""In-process yt-dlp adapter with memory CookieJar bridge, staging dir, and structured hooks.

Replaces the legacy two-phase subprocess approach:
- Single ``YoutubeDL.extract_info(..., download=True)`` call (no double fetch or
  filename prediction drift).
- Injects domain-scoped Bilibili cookies directly into ``ydl.cookiejar`` in memory
  (zero plaintext Netscape cookie files on disk).
- Registers per-instance Bilibili extractors that prefer Bilibili's own signed
  commercial UPOS (or non-PCDN) backup URLs over residential PCDN/MCDN nodes, with
  automatic single fallback to unmodified URLs if a promoted node fails.
- Streams progress and postprocessor stages via Core ``EventSink`` and supports
  immediate cooperative cancellation through ``CancelToken``.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..auth.credential import Credential
from ..core.errors import CancelledError, DependencyMissingError, ErrorCode, MediaError
from ..core.events import CancelToken, EventSink, ProgressEvent, StageEvent, emit_event
from ..core.http import REFERER
from ..core.models import (
    AudioCodecPreference,
    MediaMode,
    MediaRequest,
    QualityPreference,
    VideoCodecPreference,
    WarningInfo,
)
from .cdn import rewrite_play_info_urls, sanitize_diagnostic

FMT_AV_DEFAULT = "b/bv+ba/b"
FMT_AUDIO_DEFAULT = "ba[ext=m4a]/ba"

DEFAULT_BUFFERSIZE = 65536
DEFAULT_SOCKET_TIMEOUT = 15.0

_BILIBILI_IE_NAMES: tuple[str, ...] = (
    "BiliBiliIE",
    "BiliBiliBangumiIE",
    "BilibiliCheeseIE",
)

_HEIGHT_CAPS = {
    QualityPreference.UHD_4K: 2160,
    QualityPreference.FHD_1080: 1080,
    QualityPreference.HD_720: 720,
}
_VCODEC_FILTERS = {
    VideoCodecPreference.AVC: "[vcodec^=avc]",
    VideoCodecPreference.HEVC: "[vcodec^=hev]",
    VideoCodecPreference.AV1: "[vcodec^=av01]",
}
_ACODEC_FILTERS = {
    AudioCodecPreference.FLAC: "[acodec*=flac]",
    AudioCodecPreference.AAC: "[acodec*=mp4a]",
}


def ytdlp_available() -> bool:
    """Whether the bundled ``yt_dlp`` Python package is importable."""
    return importlib.util.find_spec("yt_dlp") is not None


def build_format_selector(req: MediaRequest) -> str:
    """Translate high-level quality/codec preferences into a yt-dlp format selector."""
    if req.format_override:
        return req.format_override.strip()

    afilt = _ACODEC_FILTERS.get(req.acodec, "")
    if req.mode == MediaMode.AUDIO:
        if afilt:
            return f"ba{afilt}/ba[ext=m4a]/ba"
        return FMT_AUDIO_DEFAULT

    vparts: list[str] = []
    if req.quality in _HEIGHT_CAPS:
        vparts.append(f"[height<={_HEIGHT_CAPS[req.quality]}]")
    if req.vcodec in _VCODEC_FILTERS:
        vparts.append(_VCODEC_FILTERS[req.vcodec])
    vfilt = "".join(vparts)

    if not vfilt and not afilt:
        return FMT_AV_DEFAULT
    return f"bv{vfilt}+ba{afilt}/b{vfilt}/bv+ba/b"


@dataclass(frozen=True)
class StagedDownload:
    """Verified downloaded artifact sitting inside an isolated staging directory."""

    filepath: Path
    title: str
    ext: str
    bvid: Optional[str] = None
    warnings: tuple[WarningInfo, ...] = ()


@dataclass
class _CdnRewriteStats:
    """Per-download counter tracking how many stream entries promoted off PCDN."""

    promoted_streams: int = 0


_UPOS_EXTRACTOR_CACHE: dict[type[Any], type[Any]] = {}


def _upos_extractor_class(base_cls: type[Any]) -> type[Any]:
    cached = _UPOS_EXTRACTOR_CACHE.get(base_cls)
    if cached is not None:
        return cached

    ie_name = base_cls.IE_NAME
    ie_key_val = base_cls.ie_key()

    class _PreferUposIE(base_cls):  # type: ignore[misc]
        IE_NAME = ie_name

        def __init__(
            self,
            *args: Any,
            cdn_stats: Optional[_CdnRewriteStats] = None,
            **kwargs: Any,
        ) -> None:
            super().__init__(*args, **kwargs)
            self._cdn_stats = cdn_stats if cdn_stats is not None else _CdnRewriteStats()

        @classmethod
        def ie_key(cls) -> str:
            return str(ie_key_val)

        def extract_formats(self, play_info: Any, *args: Any, **kwargs: Any) -> Any:
            rewritten, count = rewrite_play_info_urls(play_info)
            self._cdn_stats.promoted_streams += count
            return super().extract_formats(rewritten, *args, **kwargs)

    if len(_UPOS_EXTRACTOR_CACHE) >= 16:
        _UPOS_EXTRACTOR_CACHE.clear()
    _UPOS_EXTRACTOR_CACHE[base_cls] = _PreferUposIE
    return _PreferUposIE


def _build_upos_extractor(base_cls: type[Any], stats: _CdnRewriteStats) -> Any:
    return _upos_extractor_class(base_cls)(cdn_stats=stats)


def _install_upos_extractors(ydl: Any) -> _CdnRewriteStats:
    """Register per-instance Bilibili extractors that prefer commercial UPOS URLs.

    Never mutates global ``yt_dlp`` classes; overrides apply only to *ydl*.
    """
    from yt_dlp.extractor import bilibili as bili_extractors

    stats = _CdnRewriteStats()
    for cls_name in _BILIBILI_IE_NAMES:
        base_cls = getattr(bili_extractors, cls_name, None)
        if base_cls is None:
            continue
        ydl.add_info_extractor(_build_upos_extractor(base_cls, stats))
    return stats


def _clear_staging_dir(staging_path: Path) -> None:
    """Remove leftover partial files inside isolated *staging_path* before fallback retry."""
    if not staging_path.is_dir():
        return
    for child in staging_path.iterdir():
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        except OSError:
            pass


def _should_fallback_to_original_cdn(
    detail: str,
    raw_error: str,
    *,
    promoted_streams: int,
    postprocess_started: bool,
) -> bool:
    if promoted_streams <= 0 or postprocess_started:
        return False
    combined = f"{detail}\n{raw_error}".lower()
    return "requested format is not available" not in combined


class _SilentLogger:
    """Capture yt-dlp diagnostics without writing directly to stdout/stderr."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        text = msg.strip()
        if text:
            self.warnings.append(text)

    def error(self, msg: str) -> None:
        text = msg.strip()
        if text:
            self.errors.append(text)


def _extract_single_filepath(info: Any) -> tuple[Path, str, str, Optional[str]]:
    if not isinstance(info, dict):
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, "下载器未返回有效的媒体信息")

    # Reject multi-entry playlists or legacy split FLV responses cleanly.
    if info.get("_type") in {"playlist", "multi_video"}:
        entries = info.get("entries")
        if not isinstance(entries, list) or len(entries) != 1:
            raise MediaError(
                ErrorCode.DOWNLOAD_FAILED,
                "此链接包含多个分段或列表项；暂不支持旧式分段视频，请提供单个目标",
            )
        info = entries[0]
        if not isinstance(info, dict):
            raise MediaError(ErrorCode.DOWNLOAD_FAILED, "下载器返回了异常分段信息")

    requested = info.get("requested_downloads")
    if isinstance(requested, list):
        if len(requested) != 1:
            raise MediaError(
                ErrorCode.DOWNLOAD_FAILED,
                "此链接产生多个输出文件；暂不支持旧式分段视频",
            )
        raw_path = requested[0].get("filepath") or requested[0].get("filename")
    else:
        raw_path = info.get("filepath") or info.get("_filename")

    if not isinstance(raw_path, str) or not raw_path:
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, "未能确定下载后的媒体文件路径")

    filepath = Path(raw_path)
    title = str(info.get("title") or filepath.stem)
    ext = filepath.suffix.lstrip(".") or str(info.get("ext") or "mp4")
    bvid_raw = info.get("id")
    bvid = str(bvid_raw) if isinstance(bvid_raw, str) and bvid_raw.startswith("BV") else None
    return filepath, title, ext, bvid


def download_to_staging(  # noqa: C901 - audited yt-dlp in-process hook, CDN fallback & staging flow
    url: str,
    *,
    staging_path: Path,
    mode: MediaMode,
    format_selector: str,
    credential: Optional[Credential] = None,
    proxy: str = "",
    insecure: bool = False,
    timeout: float = DEFAULT_SOCKET_TIMEOUT,
    prefer_commercial_cdn: bool = True,
    ffmpeg_bin: Optional[str] = None,
    task_id: str = "media",
    on_event: Optional[EventSink] = None,
    cancel: Optional[CancelToken] = None,
) -> StagedDownload:
    """Download *url* into isolated *staging_path* via in-process ``yt_dlp.YoutubeDL``."""
    if not ytdlp_available():
        raise DependencyMissingError("bili-dl 的 yt-dlp 依赖缺失，请重新安装 bili-dl")

    if cancel is not None:
        cancel.raise_if_cancelled()

    import yt_dlp

    postprocess_started = False

    def on_progress(status: dict[str, Any]) -> None:
        if cancel is not None:
            cancel.raise_if_cancelled()
        state = status.get("status")
        if state == "downloading":
            downloaded = int(status.get("downloaded_bytes") or 0)
            total_raw = status.get("total_bytes") or status.get("total_bytes_estimate")
            total = (
                int(total_raw) if isinstance(total_raw, (int, float)) and total_raw > 0 else None
            )
            speed_raw = status.get("speed")
            speed = float(speed_raw) if isinstance(speed_raw, (int, float)) else None
            eta_raw = status.get("eta")
            eta = float(eta_raw) if isinstance(eta_raw, (int, float)) else None
            info_dict = status.get("info_dict")
            label = "音频" if mode == MediaMode.AUDIO else "媒体"
            if isinstance(info_dict, dict):
                vcodec = info_dict.get("vcodec")
                acodec = info_dict.get("acodec")
                if vcodec == "none" and acodec not in {None, "none"}:
                    label = "音频流"
                elif acodec == "none" and vcodec not in {None, "none"}:
                    label = "视频流"
            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label=label,
                    completed=downloaded,
                    total=total,
                    unit="bytes",
                    speed=speed,
                    eta_seconds=eta,
                ),
            )
        elif state == "finished":
            total_raw = status.get("total_bytes") or status.get("downloaded_bytes")
            done = int(total_raw) if isinstance(total_raw, (int, float)) else 0
            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label="下载完成",
                    completed=done,
                    total=done or None,
                    unit="bytes",
                ),
            )

    def on_postprocess(status: dict[str, Any]) -> None:
        nonlocal postprocess_started
        if cancel is not None:
            cancel.raise_if_cancelled()
        if status.get("status") == "started":
            postprocess_started = True
            pp = str(status.get("postprocessor") or "postprocess")
            emit_event(on_event, StageEvent(task_id=task_id, stage="merging", detail=pp))

    base_params: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "color": "no_color",
        "noplaylist": True,
        "ignoreerrors": False,
        "retries": 10,
        "fragment_retries": 10,
        "buffersize": DEFAULT_BUFFERSIZE,
        "format": format_selector,
        "paths": {"home": str(staging_path), "temp": str(staging_path)},
        "outtmpl": "download.%(ext)s",
        "proxy": proxy,
        "http_headers": {"Referer": REFERER},
        "nocheckcertificate": insecure,
        "progress_hooks": [on_progress],
        "postprocessor_hooks": [on_postprocess],
    }
    if timeout > 0:
        base_params["socket_timeout"] = float(timeout)
    if mode != MediaMode.AUDIO:
        base_params["merge_output_format"] = "mp4"

    # Preserve explicit override path even if unavailable so yt-dlp cannot silently
    # pick up a different FFmpeg binary from PATH.
    ffmpeg_location = ffmpeg_bin or os.environ.get("IMAGEIO_FFMPEG_EXE")
    if ffmpeg_location:
        base_params["ffmpeg_location"] = ffmpeg_location

    last_stats = _CdnRewriteStats()

    def _run_once(*, use_upos: bool, run_logger: _SilentLogger) -> Any:
        nonlocal postprocess_started, last_stats
        postprocess_started = False
        last_stats = _CdnRewriteStats()
        params = dict(base_params)
        params["logger"] = run_logger
        with yt_dlp.YoutubeDL(params) as ydl:
            if use_upos:
                last_stats = _install_upos_extractors(ydl)
            if credential is not None:
                credential.to_cookie_jar(ydl.cookiejar)
            return ydl.extract_info(url, download=True)

    logger = _SilentLogger()
    extra_warnings: list[WarningInfo] = []
    emit_event(on_event, StageEvent(task_id=task_id, stage="downloading", detail=url))
    try:
        info = _run_once(use_upos=prefer_commercial_cdn, run_logger=logger)
    except CancelledError:
        raise
    except yt_dlp.utils.DownloadError as exc:
        if cancel is not None:
            cancel.raise_if_cancelled()
        detail = logger.errors[-1] if logger.errors else str(exc).splitlines()[-1]
        if prefer_commercial_cdn and _should_fallback_to_original_cdn(
            detail,
            str(exc),
            promoted_streams=last_stats.promoted_streams,
            postprocess_started=postprocess_started,
        ):
            _clear_staging_dir(staging_path)
            emit_event(
                on_event,
                StageEvent(task_id=task_id, stage="downloading", detail="回退原始 CDN 节点重试"),
            )
            retry_logger = _SilentLogger()
            try:
                info = _run_once(use_upos=False, run_logger=retry_logger)
                logger = retry_logger
                extra_warnings.append(
                    WarningInfo("cdn_fallback", "优选商业 CDN 节点下载失败，已回退至原始节点重试")
                )
            except CancelledError:
                raise
            except yt_dlp.utils.DownloadError as retry_exc:
                retry_detail = (
                    retry_logger.errors[-1]
                    if retry_logger.errors
                    else str(retry_exc).splitlines()[-1]
                )
                raise MediaError(
                    ErrorCode.DOWNLOAD_FAILED,
                    f"媒体下载失败：{sanitize_diagnostic(retry_detail)}",
                ) from retry_exc
            except Exception as retry_exc:
                raise MediaError(
                    ErrorCode.DOWNLOAD_FAILED,
                    f"媒体下载异常：{type(retry_exc).__name__}",
                ) from retry_exc
        else:
            raise MediaError(
                ErrorCode.DOWNLOAD_FAILED,
                f"媒体下载失败：{sanitize_diagnostic(detail)}",
            ) from exc
    except Exception as exc:
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, f"媒体下载异常：{type(exc).__name__}") from exc

    if cancel is not None:
        cancel.raise_if_cancelled()

    filepath, title, ext, bvid = _extract_single_filepath(info)
    if not filepath.is_file() or filepath.stat().st_size == 0:
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, "下载完成后未找到有效媒体文件")

    warnings = (
        *extra_warnings,
        *(WarningInfo("ytdlp_warning", sanitize_diagnostic(text)) for text in logger.warnings[:5]),
    )
    return StagedDownload(
        filepath=filepath,
        title=title,
        ext=ext,
        bvid=bvid,
        warnings=warnings,
    )
