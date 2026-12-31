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
from .cdn import is_pcdn_url, sanitize_diagnostic

_RETRIES_PER_URL = 2
_PROGRESS_INTERVAL_SECONDS = 0.1
_SLOW_WARMUP_SECONDS = 3.0
_SLOW_WINDOW_SECONDS = 4.0
_SLOW_MIN_BYTES_PER_SECOND = 512 * 1024
_SLOW_MIN_REMAINING_BYTES = 2 * 1024 * 1024
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


@dataclass(frozen=True)
class StreamDownloadResult:
    """Verified downloaded media stream sitting inside an isolated staging directory."""

    path: Path
    bytes_written: int
    used_url_index: int
    used_fallback_cdn: bool


@dataclass(frozen=True)
class _StreamTarget:
    """Immutable per-stream destination, headers, and event callbacks."""

    dest: Path
    referer: str
    timeout: float
    label: str
    task_id: str
    on_event: Optional[EventSink]
    cancel: Optional[CancelToken]


@dataclass
class _TransferState:
    """Shared transfer expectations across Range retries and CDN failover hops."""

    expected_total: Optional[int] = None


class _RetryableStreamError(Exception):
    """Transient HTTP/network failure eligible for Range resume or CDN failover."""

    def __init__(
        self,
        message: str,
        *,
        switch_url: bool = False,
        reset_file: bool = False,
        slow_switch: bool = False,
    ) -> None:
        super().__init__(message)
        self.switch_url = switch_url
        self.reset_file = reset_file
        self.slow_switch = slow_switch


@dataclass(frozen=True)
class _StreamResponsePlan:
    """Validated length and write-mode expectations parsed from HTTP 200/206 headers."""

    total_bytes: Optional[int]
    append_mode: bool
    expected_chunk_bytes: Optional[int]


def _parse_response_plan(
    status_code: int, headers: httpx.Headers, offset: int
) -> _StreamResponsePlan:
    """Validate HTTP 200/206 response headers and derive expected lengths."""
    if status_code == 206:
        raw_range = headers.get("content-range", "")
        match = _CONTENT_RANGE_RE.match(raw_range.strip())
        if match:
            start = int(match.group(1))
            end = int(match.group(2))
            total = int(match.group(3)) if match.group(3).isdigit() else None
            if start == offset and end >= start and (total is None or end < total):
                return _StreamResponsePlan(
                    total_bytes=total,
                    append_mode=True,
                    expected_chunk_bytes=end - start + 1,
                )
        raise _RetryableStreamError("服务端返回的 Content-Range 与续传偏移不一致", reset_file=True)

    if status_code == 200:
        raw_len = headers.get("content-length")
        total = int(raw_len) if raw_len and raw_len.isdigit() else None
        return _StreamResponsePlan(
            total_bytes=total,
            append_mode=False,
            expected_chunk_bytes=total,
        )

    if status_code == 416 and offset > 0:
        raise _RetryableStreamError("续传偏移超出范围，重置重试", reset_file=True)

    raise _RetryableStreamError(
        f"CDN 返回 HTTP {status_code}",
        switch_url=(status_code in {403, 404, 410}),
    )


def _verify_stream_completion(
    *,
    session_bytes: int,
    written: int,
    expected_chunk_bytes: Optional[int],
    effective_total: Optional[int],
) -> None:
    """Verify the completed HTTP response delivered non-empty, untruncated bytes."""
    if session_bytes <= 0 or written <= 0:
        raise _RetryableStreamError("CDN 返回空响应体")
    if expected_chunk_bytes is not None and session_bytes != expected_chunk_bytes:
        raise _RetryableStreamError(
            f"分段下载长度异常（本次写入 {session_bytes}/{expected_chunk_bytes} 字节）",
            reset_file=(session_bytes > expected_chunk_bytes),
        )
    if effective_total is not None and written != effective_total:
        raise _RetryableStreamError(
            f"流下载长度异常（已写入 {written}/{effective_total} 字节）",
            reset_file=(written > effective_total),
        )


def _stream_attempt(
    public_http: BiliHttpClient,
    url: str,
    target: _StreamTarget,
    *,
    offset: int,
    state: _TransferState,
    allow_slow_switch: bool,
) -> tuple[int, Optional[int]]:
    """Execute one streaming GET (with optional Range resume) and return ``(written, total)``."""
    headers = {"Referer": target.referer}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"

    try:
        with public_http.stream_get(url, headers=headers, timeout=target.timeout) as response:
            plan = _parse_response_plan(response.status_code, response.headers, offset)
            total = plan.total_bytes
            append_mode = plan.append_mode
            if (
                append_mode
                and state.expected_total is not None
                and total is not None
                and total != state.expected_total
            ):
                raise _RetryableStreamError(
                    "跨节点续传返回的资源总长度不一致，重置重试",
                    reset_file=True,
                )
            if not append_mode or (state.expected_total is None and total is not None):
                state.expected_total = total
            effective_total = state.expected_total
            written = offset if append_mode else 0
            open_mode = "ab" if append_mode else "wb"
            started_at = time.monotonic()
            session_bytes = 0
            window_start = started_at
            window_bytes = 0
            last_emit = 0.0

            with target.dest.open(open_mode) as handle:
                for chunk in response.iter_bytes():
                    if target.cancel is not None:
                        target.cancel.raise_if_cancelled()
                    if not chunk:
                        continue
                    handle.write(chunk)
                    size = len(chunk)
                    written += size
                    session_bytes += size
                    window_bytes += size

                    now = time.monotonic()
                    if allow_slow_switch:
                        if now - started_at < _SLOW_WARMUP_SECONDS:
                            window_start = now
                            window_bytes = 0
                        elif now - window_start >= _SLOW_WINDOW_SECONDS:
                            window_speed = window_bytes / max(now - window_start, 1e-3)
                            remaining = (
                                effective_total - written if effective_total is not None else None
                            )
                            if window_speed < _SLOW_MIN_BYTES_PER_SECOND and (
                                remaining is None or remaining > _SLOW_MIN_REMAINING_BYTES
                            ):
                                raise _RetryableStreamError(
                                    f"当前节点速率过低（{window_speed / 1024:.0f} KiB/s），切换备用节点",
                                    switch_url=True,
                                    slow_switch=True,
                                )
                            window_start = now
                            window_bytes = 0

                    if now - last_emit >= _PROGRESS_INTERVAL_SECONDS:
                        elapsed = max(now - started_at, 1e-3)
                        speed = session_bytes / elapsed
                        eta = (
                            max(0.0, (effective_total - written) / speed)
                            if effective_total is not None and speed > 0
                            else None
                        )
                        emit_event(
                            target.on_event,
                            ProgressEvent(
                                task_id=target.task_id,
                                label=target.label,
                                completed=written,
                                total=effective_total,
                                unit="bytes",
                                speed=speed,
                                eta_seconds=eta,
                            ),
                        )
                        last_emit = now
    except httpx.HTTPError as exc:
        raise _RetryableStreamError(f"流传输中断：{type(exc).__name__}") from exc

    _verify_stream_completion(
        session_bytes=session_bytes,
        written=written,
        expected_chunk_bytes=plan.expected_chunk_bytes,
        effective_total=effective_total,
    )
    return written, effective_total


def _reset_partial_file(dest: Path, state: _TransferState) -> None:
    dest.unlink(missing_ok=True)
    state.expected_total = None


def _try_url(
    public_http: BiliHttpClient,
    url: str,
    target: _StreamTarget,
    *,
    state: _TransferState,
    allow_slow_switch: bool,
) -> tuple[Optional[tuple[int, Optional[int]]], str, bool]:
    """Attempt downloading *url* with optional Range resume and clean reset fallback."""
    last_error = "未知下载错误"
    # If resuming a partial file from an earlier hop fails with reset_file, grant a clean
    # start from byte 0 rather than letting the stale partial file exhaust regular retries.
    had_partial_on_entry = target.dest.exists() and target.dest.stat().st_size > 0
    attempts = _RETRIES_PER_URL + (1 if had_partial_on_entry else 0)
    for _ in range(attempts):
        if target.cancel is not None:
            target.cancel.raise_if_cancelled()
        offset = target.dest.stat().st_size if target.dest.exists() else 0
        try:
            result = _stream_attempt(
                public_http,
                url,
                target,
                offset=offset,
                state=state,
                allow_slow_switch=allow_slow_switch,
            )
            return result, "", False
        except _RetryableStreamError as exc:
            last_error = sanitize_diagnostic(str(exc))
            if exc.reset_file:
                _reset_partial_file(target.dest, state)
            if exc.switch_url:
                return None, last_error, exc.slow_switch
    return None, last_error, False


def _finish_stream_result(
    target: _StreamTarget,
    outcome: tuple[int, Optional[int]],
    *,
    url_idx: int,
    used_fallback: bool,
) -> StreamDownloadResult:
    written, total = outcome
    emit_event(
        target.on_event,
        ProgressEvent(
            task_id=target.task_id,
            label=f"{target.label}完成",
            completed=written,
            total=total or written,
            unit="bytes",
        ),
    )
    return StreamDownloadResult(
        path=target.dest,
        bytes_written=written,
        used_url_index=url_idx,
        used_fallback_cdn=used_fallback,
    )


def _retry_slow_fallbacks(
    public_http: BiliHttpClient,
    fallbacks: list[tuple[int, str]],
    target: _StreamTarget,
    *,
    state: _TransferState,
) -> tuple[Optional[StreamDownloadResult], str]:
    """Reuse healthy-but-slow non-PCDN nodes with slow-switch disabled before touching PCDN."""
    last_error = ""
    candidates = list(fallbacks)
    fallbacks.clear()
    for url_idx, url in candidates:
        outcome, last_error, _ = _try_url(
            public_http,
            url,
            target,
            state=state,
            allow_slow_switch=False,
        )
        if outcome is not None:
            return (
                _finish_stream_result(
                    target,
                    outcome,
                    url_idx=url_idx,
                    used_fallback=True,
                ),
                "",
            )
    return None, last_error


def download_stream(
    http: BiliHttpClient,
    urls: Sequence[str],
    dest: Path,
    *,
    referer: str = REFERER,
    timeout: float = DEFAULT_TIMEOUT,
    label: str = "媒体",
    task_id: str = "media",
    on_event: Optional[EventSink] = None,
    cancel: Optional[CancelToken] = None,
) -> StreamDownloadResult:
    """Download a single media stream across ranked CDN *urls* into *dest* with Range resume."""
    if not urls:
        raise MediaError(ErrorCode.DOWNLOAD_FAILED, f"{label}没有可用的 CDN 下载地址")

    public_http = http.public()
    target = _StreamTarget(
        dest=dest,
        referer=referer,
        timeout=timeout,
        label=label,
        task_id=task_id,
        on_event=on_event,
        cancel=cancel,
    )
    state = _TransferState()
    last_error = "未知下载错误"
    slow_fallbacks: list[tuple[int, str]] = []

    for url_idx, url in enumerate(urls):
        if is_pcdn_url(url) and slow_fallbacks:
            recovered, fallback_err = _retry_slow_fallbacks(
                public_http,
                slow_fallbacks,
                target,
                state=state,
            )
            if recovered is not None:
                return recovered
            if fallback_err:
                last_error = fallback_err

        # Only proactively switch away from a slow node when another non-PCDN mirror
        # remains; keep PCDN strictly as a hard-failure fallback.
        has_non_pcdn_backup = any(not is_pcdn_url(u) for u in urls[url_idx + 1 :])
        outcome, last_error, was_slow_switch = _try_url(
            public_http,
            url,
            target,
            state=state,
            allow_slow_switch=has_non_pcdn_backup,
        )
        if outcome is not None:
            return _finish_stream_result(
                target,
                outcome,
                url_idx=url_idx,
                used_fallback=(url_idx > 0),
            )
        if was_slow_switch and not is_pcdn_url(url):
            slow_fallbacks.append((url_idx, url))

    if slow_fallbacks:
        recovered, fallback_err = _retry_slow_fallbacks(
            public_http,
            slow_fallbacks,
            target,
            state=state,
        )
        if recovered is not None:
            return recovered
        if fallback_err:
            last_error = fallback_err

    raise MediaError(ErrorCode.DOWNLOAD_FAILED, f"{label}下载失败：{last_error}")
