"""Cookie-less HTTP media stream downloader with Range resume and per-stream CDN failover.

Designed as a clean single-connection streaming primitive; multi-connection Range
chunking can plug into :func:`download_stream` later without changing callers.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

from ..core.errors import ErrorCode, MediaError
from ..core.events import CancelToken, EventSink, ProgressEvent, emit_event
from ..core.http import DEFAULT_TIMEOUT, REFERER, BiliHttpClient
from .cdn import sanitize_diagnostic

_RETRIES_PER_URL = 2
_PROGRESS_INTERVAL_SECONDS = 0.1
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


@dataclass(frozen=True)
class StreamDownloadResult:
    """Verified downloaded media stream sitting inside an isolated staging directory."""

    path: Path
    bytes_written: int
    used_url_index: int
    used_fallback_cdn: bool


class _RetryableStreamError(Exception):
    """Transient HTTP/network failure eligible for Range resume or CDN failover."""

    def __init__(
        self,
        message: str,
        *,
        switch_url: bool = False,
        reset_file: bool = False,
    ) -> None:
        super().__init__(message)
        self.switch_url = switch_url
        self.reset_file = reset_file


def _parse_total_bytes(
    status_code: int, headers: httpx.Headers, offset: int
) -> tuple[Optional[int], bool]:
    """Return ``(total_bytes, append_mode)`` from HTTP 200/206 response headers."""
    if status_code == 206:
        raw_range = headers.get("content-range", "")
        match = _CONTENT_RANGE_RE.match(raw_range.strip())
        if match and int(match.group(1)) == offset:
            total = int(match.group(3)) if match.group(3).isdigit() else None
            return total, True
        raise _RetryableStreamError("服务端返回的 Content-Range 与续传偏移不一致", reset_file=True)

    if status_code == 200:
        raw_len = headers.get("content-length")
        total = int(raw_len) if raw_len and raw_len.isdigit() else None
        return total, False

    if status_code == 416 and offset > 0:
        raise _RetryableStreamError("续传偏移超出范围，重置重试", reset_file=True)

    raise _RetryableStreamError(
        f"CDN 返回 HTTP {status_code}",
        switch_url=(status_code in {403, 404, 410}),
    )


def _stream_attempt(
    public_http: BiliHttpClient,
    url: str,
    dest: Path,
    *,
    referer: str,
    timeout: float,
    offset: int,
    label: str,
    task_id: str,
    on_event: Optional[EventSink],
    cancel: Optional[CancelToken],
) -> tuple[int, Optional[int]]:
    """Execute one streaming GET (with optional Range resume) and return ``(written, total)``."""
    headers = {"Referer": referer}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"

    try:
        with public_http.stream_get(url, headers=headers, timeout=timeout) as response:
            total, append_mode = _parse_total_bytes(response.status_code, response.headers, offset)
            written = offset if append_mode else 0
            open_mode = "ab" if append_mode else "wb"
            started_at = time.monotonic()
            session_bytes = 0
            last_emit = 0.0

            with dest.open(open_mode) as handle:
                for chunk in response.iter_bytes():
                    if cancel is not None:
                        cancel.raise_if_cancelled()
                    if not chunk:
                        continue
                    handle.write(chunk)
                    size = len(chunk)
                    written += size
                    session_bytes += size

                    now = time.monotonic()
                    if now - last_emit >= _PROGRESS_INTERVAL_SECONDS:
                        elapsed = max(now - started_at, 1e-3)
                        speed = session_bytes / elapsed
                        eta = (
                            max(0.0, (total - written) / speed)
                            if total is not None and speed > 0
                            else None
                        )
                        emit_event(
                            on_event,
                            ProgressEvent(
                                task_id=task_id,
                                label=label,
                                completed=written,
                                total=total,
                                unit="bytes",
                                speed=speed,
                                eta_seconds=eta,
                            ),
                        )
                        last_emit = now
    except httpx.HTTPError as exc:
        raise _RetryableStreamError(f"流传输中断：{type(exc).__name__}") from exc

    if written <= 0:
        raise _RetryableStreamError("CDN 返回空响应体")
    if total is not None and written < total:
        raise _RetryableStreamError(f"流下载不完整（已写入 {written}/{total} 字节）")
    return written, total


def download_stream(
    http: BiliHttpClient,
    urls: Sequence[str],
    dest: Path,
    *,
    referer: str = REFERER,
    insecure: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    label: str = "媒体",
    task_id: str = "media",
    on_event: Optional[EventSink] = None,
    cancel: Optional[CancelToken] = None,
) -> StreamDownloadResult:
    """Download a single media stream across ranked CDN *urls* into *dest* with Range resume."""
    if not urls:
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, f"{label}没有可用的 CDN 下载地址")

    public_http = http.public(insecure=insecure)
    last_error = "未知下载错误"

    for url_idx, url in enumerate(urls):
        for _attempt in range(_RETRIES_PER_URL):
            if cancel is not None:
                cancel.raise_if_cancelled()
            offset = dest.stat().st_size if dest.exists() else 0
            try:
                written, total = _stream_attempt(
                    public_http,
                    url,
                    dest,
                    referer=referer,
                    timeout=timeout,
                    offset=offset,
                    label=label,
                    task_id=task_id,
                    on_event=on_event,
                    cancel=cancel,
                )
                emit_event(
                    on_event,
                    ProgressEvent(
                        task_id=task_id,
                        label=f"{label}完成",
                        completed=written,
                        total=total or written,
                        unit="bytes",
                    ),
                )
                return StreamDownloadResult(
                    path=dest,
                    bytes_written=written,
                    used_url_index=url_idx,
                    used_fallback_cdn=(url_idx > 0),
                )
            except _RetryableStreamError as exc:
                last_error = sanitize_diagnostic(str(exc))
                if exc.reset_file:
                    dest.unlink(missing_ok=True)
                if exc.switch_url:
                    break
                continue

    raise MediaError(ErrorCode.DOWNLOAD_FAILED, f"{label}下载失败：{last_error}")
