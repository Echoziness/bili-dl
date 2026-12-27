"""Public SDK facade: BiliClient orchestrates auth, media, subtitles, comments, and batches.

SDK contract:
- Query / in-memory build methods (``resolve_video``, ``list_subtitles``, ``inspect_video``,
  ``build_digest``, ``fetch_list``) raise :class:`BiliError` on failure and return typed
  immutable domain values (carrying ``warnings: tuple[WarningInfo, ...]`` when applicable).
- Execution / persistence methods (``download_*``, ``save_*``, ``export_list``, ``run``,
  ``run_batch``) return :class:`TaskResult` or :class:`BatchResult` instead of raising
  operational :class:`BiliError`s.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Optional

import httpx

from .auth.credential import Credential
from .auth.qr import QrSession
from .auth.service import AuthService, AuthStatus, LoginResult, LogoutResult
from .auth.store import FileSessionStore, MemorySessionStore, SessionSnapshot, SessionStore
from .content.comments import CommentService
from .content.cover import CoverService
from .content.digest import DigestService, VideoDigest
from .content.lists import ListService, VideoList
from .content.subtitles import SubtitleService, SubtitleTrack
from .core.config import AppConfig, load_config
from .core.errors import BiliError, CancelledError
from .core.events import CancelToken, Event, EventSink, WarningEvent, emit_event
from .core.http import BiliHttpClient
from .core.models import (
    BatchResult,
    CommentRequest,
    CoverRequest,
    DigestRequest,
    ListRequest,
    MediaMode,
    MediaRequest,
    SubtitleRequest,
    TaskRequest,
    TaskResult,
    TaskStatus,
)
from .core.paths import default_config_file
from .core.queue import DEFAULT_MAX_QUEUED, TaskQueue
from .core.requests import RequestDefaults
from .core.wbi import WbiSigner
from .media.service import MediaService
from .targets.resolver import PageMeta, VideoMeta, resolve_video_meta

_TASK_REQUEST_TYPES = (
    MediaRequest,
    SubtitleRequest,
    CoverRequest,
    DigestRequest,
    CommentRequest,
)


@dataclass(frozen=True)
class VideoInspection:
    """Resolved video metadata paired with optional best-effort subtitle tracks."""

    meta: VideoMeta
    subtitles: tuple[tuple[PageMeta, tuple[SubtitleTrack, ...]], ...] = ()
    subtitle_probed: bool = False
    subtitle_warning: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "video": self.meta.to_dict(),
            "subtitles": [
                {
                    "part": page.part,
                    "tracks": [
                        {"lan": track.lan, "lan_doc": track.lan_doc, "is_ai": track.is_ai}
                        for track in tracks
                    ],
                }
                for page, tracks in self.subtitles
            ],
            "subtitle_probed": self.subtitle_probed,
            "subtitle_warning": self.subtitle_warning,
        }


_SESSION_CACHE_TTL_SECONDS = 60.0
_DEFAULT_SUBTITLE_PROBE_DELAY = 0.15


class BiliClient:
    """Thread-safe, zero-UI SDK facade shared by CLI, TUI, GUI, and third-party callers."""

    def __init__(
        self,
        *,
        config: Optional[AppConfig] = None,
        credential: Optional[Credential] = None,
        session_store: Optional[SessionStore] = None,
        proxy: Optional[str] = None,
        session_dir: Optional[Path] = None,
        ffmpeg_bin: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
        page_delay: Optional[float] = None,
    ) -> None:
        self.config = config or AppConfig()
        self.defaults = RequestDefaults(self.config)
        self.proxy = self.config.resolved_proxy(proxy)
        self._proxy_override = proxy
        self._session_dir = session_dir
        self._ffmpeg_bin = ffmpeg_bin
        self._transport = transport
        self._page_delay = page_delay

        if session_store is not None:
            self.session_store: SessionStore = session_store
        elif credential is not None:
            self.session_store = MemorySessionStore(SessionSnapshot(credential=credential))
        else:
            self.session_store = FileSessionStore(self.config.resolved_session_dir(session_dir))

        self.auth = AuthService(self.session_store, proxy=self.proxy, transport=transport)
        self.media = MediaService(self.config, proxy=self.proxy, ffmpeg_bin=ffmpeg_bin)
        self.subtitles = SubtitleService(self.config)
        self.cover = CoverService(self.config)
        self.comments = (
            CommentService(self.config)
            if page_delay is None
            else CommentService(self.config, page_delay=page_delay)
        )
        self.digest = (
            DigestService(self.config)
            if page_delay is None
            else DigestService(self.config, page_delay=page_delay)
        )
        self.lists = (
            ListService(self.config)
            if page_delay is None
            else ListService(self.config, page_delay=page_delay)
        )

        self._lock = threading.RLock()
        self._http: Optional[BiliHttpClient] = None
        self._http_fingerprint: Optional[str] = None
        self._wbi: Optional[WbiSigner] = None
        self._verified_fingerprint: Optional[str] = None
        self._verified_at: float = 0.0
        self._subtitle_probe_delay = (
            _DEFAULT_SUBTITLE_PROBE_DELAY if page_delay is None else max(0.0, page_delay)
        )

    @classmethod
    def from_default_config(
        cls,
        *,
        config_path: Optional[Path] = None,
        proxy: Optional[str] = None,
        session_dir: Optional[Path] = None,
        ffmpeg_bin: Optional[str] = None,
    ) -> BiliClient:
        cfg = load_config(config_path or default_config_file())
        return cls(
            config=cfg,
            proxy=proxy,
            session_dir=session_dir,
            ffmpeg_bin=ffmpeg_bin,
        )

    def close(self) -> None:
        with self._lock:
            http = self._http
            self._http = None
            self._http_fingerprint = None
            self._wbi = None
            self._verified_fingerprint = None
            self._verified_at = 0.0
        if http is not None:
            http.close()

    def __enter__(self) -> BiliClient:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        self.close()

    def _ensure_http(
        self,
        *,
        on_event: Optional[EventSink] = None,
        credential: Optional[Credential] = None,
    ) -> tuple[Credential, BiliHttpClient, WbiSigner]:
        if credential is None:
            cached: Optional[Credential] = None
            with self._lock:
                v_fp = self._verified_fingerprint
                v_at = self._verified_at
            if v_fp is not None and (time.monotonic() - v_at) < _SESSION_CACHE_TTL_SECONDS:
                snapshot = self.session_store.load()
                if snapshot is not None and snapshot.credential.fingerprint == v_fp:
                    cached = snapshot.credential
            if cached is not None:
                credential = cached
            else:
                credential = self.auth.ensure_session(
                    on_warning=lambda warn: emit_event(
                        on_event,
                        WarningEvent(task_id="auth", code=warn.code, message=warn.message),
                    )
                )
                with self._lock:
                    self._verified_fingerprint = credential.fingerprint
                    self._verified_at = time.monotonic()
        old_http: Optional[BiliHttpClient] = None
        with self._lock:
            http = self._http
            wbi = self._wbi
            if http is None or wbi is None or self._http_fingerprint != credential.fingerprint:
                old_http = http
                http = BiliHttpClient(
                    proxy=self.proxy,
                    timeout=self.config.network.timeout,
                    cookies=credential.to_httpx_cookies(),
                    transport=self._transport,
                )
                wbi = WbiSigner(http)
                self._http = http
                self._http_fingerprint = credential.fingerprint
                self._wbi = wbi
        if old_http is not None:
            old_http.close()
        return credential, http, wbi

    # ── Authentication ────────────────────────────────────────────────────

    def auth_status(self) -> AuthStatus:
        return self.auth.status()

    def login_qr(
        self,
        *,
        on_session: Callable[[QrSession], None],
        on_scanned: Optional[Callable[[], None]] = None,
        cancel: Optional[CancelToken] = None,
    ) -> LoginResult:
        result = self.auth.login_qr(
            on_session=on_session,
            on_scanned=on_scanned,
            cancel=cancel,
        )
        # Drop cached HTTP session so subsequent calls pick up the newly logged-in credential.
        self.close()
        return result

    def logout(self) -> LogoutResult:
        result = self.auth.logout()
        self.close()
        return result

    # ── Metadata & In-Memory Builders (raise BiliError) ───────────────────

    def resolve_video(self, target: str, *, parts: Optional[str] = None) -> VideoMeta:
        _cred, http, _wbi = self._ensure_http()
        return resolve_video_meta(http, target, parts=parts)

    def list_subtitles(
        self, target: str, *, parts: Optional[str] = None
    ) -> list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]:
        _cred, http, wbi = self._ensure_http()
        return self.subtitles.list_tracks(http, wbi, target, parts=parts)

    def inspect_video(
        self,
        target: str,
        *,
        parts: Optional[str] = None,
        probe_subtitles: bool = True,
        cancel: Optional[CancelToken] = None,
    ) -> VideoInspection:
        """Resolve video metadata and optionally probe subtitles (soft-failing on subtitle errors)."""
        if cancel is not None:
            cancel.raise_if_cancelled()
        _cred, http, wbi = self._ensure_http()
        meta = resolve_video_meta(http, target, parts=parts)
        if not probe_subtitles:
            return VideoInspection(meta=meta)
        try:
            tracks = tuple(
                self.subtitles.list_tracks(
                    http,
                    wbi,
                    meta.canonical_url,
                    meta=meta,
                    cancel=cancel,
                    page_delay=self._subtitle_probe_delay,
                )
            )
            return VideoInspection(meta=meta, subtitles=tracks, subtitle_probed=True)
        except CancelledError:
            raise
        except BiliError as exc:
            return VideoInspection(meta=meta, subtitle_probed=False, subtitle_warning=exc.message)

    def build_digest(
        self,
        target: str,
        request: Optional[DigestRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoDigest:
        """Build an in-memory :class:`VideoDigest` (metadata + subtitles + comments + warnings)."""
        req = request or self.defaults.digest()
        _cred, http, wbi = self._ensure_http(on_event=on_event)
        return self.digest.build(http, wbi, target, req, on_event=on_event, cancel=cancel)

    def fetch_list(
        self,
        target: str,
        request: Optional[ListRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoList:
        """Fetch bounded video items from a collection, series, favorite folder, or UP space."""
        req = request or self.defaults.list()
        _cred, http, wbi = self._ensure_http(on_event=on_event)
        return self.lists.fetch(http, wbi, target, req, on_event=on_event, cancel=cancel)

    # ── Execution & Persistence (return TaskResult / BatchResult) ─────────

    def _dispatch_request(
        self,
        cred: Credential,
        http: BiliHttpClient,
        wbi: WbiSigner,
        target: str,
        request: TaskRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        if isinstance(request, MediaRequest):
            if request.mode == MediaMode.SUBTITLE:
                sub_req = self.defaults.subtitle_from_media(request)
                return self.subtitles.download(
                    http, wbi, target, sub_req, on_event=on_event, cancel=cancel
                )
            return self.media.download(
                target,
                request,
                credential=cred,
                http=http,
                wbi=wbi,
                on_event=on_event,
                cancel=cancel,
            )
        if isinstance(request, SubtitleRequest):
            return self.subtitles.download(
                http, wbi, target, request, on_event=on_event, cancel=cancel
            )
        if isinstance(request, CoverRequest):
            return self.cover.download(http, target, request, on_event=on_event, cancel=cancel)
        if isinstance(request, DigestRequest):
            return self.digest.download(
                http, wbi, target, request, on_event=on_event, cancel=cancel
            )
        if isinstance(request, CommentRequest):
            return self.comments.download(
                http, wbi, target, request, on_event=on_event, cancel=cancel
            )
        raise TypeError(f"Unsupported TaskRequest type: {type(request).__name__}")

    def download_media(
        self,
        target: str,
        request: Optional[MediaRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or self.defaults.media()
        return self.run(target, req, on_event=on_event, cancel=cancel)

    def download_subtitles(
        self,
        target: str,
        request: Optional[SubtitleRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or self.defaults.subtitle()
        return self.run(target, req, on_event=on_event, cancel=cancel)

    def download_cover(
        self,
        target: str,
        request: Optional[CoverRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or self.defaults.cover()
        return self.run(target, req, on_event=on_event, cancel=cancel)

    def download_comments(
        self,
        target: str,
        request: Optional[CommentRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or self.defaults.comments()
        return self.run(target, req, on_event=on_event, cancel=cancel)

    def download_digest(
        self,
        target: str,
        request: Optional[DigestRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or self.defaults.digest()
        return self.run(target, req, on_event=on_event, cancel=cancel)

    def save_digest(
        self,
        digest: VideoDigest,
        request: Optional[DigestRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        """Atomically persist a :class:`VideoDigest` returned by :meth:`build_digest`."""
        req = request or self.defaults.digest()
        return self.digest.publish(digest, req, target=target, on_event=on_event)

    def save_list(
        self,
        vlist: VideoList,
        request: Optional[ListRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        """Atomically persist a :class:`VideoList` returned by :meth:`fetch_list`."""
        req = request or self.defaults.list()
        return self.lists.publish_list(vlist, req, target=target, on_event=on_event)

    def export_list(
        self,
        target: str,
        request: Optional[ListRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Export a collection, series, favorite folder, or UP space into a ``--batch`` file."""
        req = request or self.defaults.list()
        try:
            _cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self.lists.export(http, wbi, target, req, on_event=on_event, cancel=cancel)

    def run(
        self,
        target: str,
        request: TaskRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Execute any typed single-target request through one unified SDK entry point."""
        if not isinstance(request, _TASK_REQUEST_TYPES):
            raise TypeError(f"Unsupported TaskRequest type: {type(request).__name__}")
        try:
            cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self._dispatch_request(
            cred, http, wbi, target, request, on_event=on_event, cancel=cancel
        )

    def create_queue(
        self,
        *,
        max_workers: int = 1,
        max_history: int = 64,
        max_queued: int = DEFAULT_MAX_QUEUED,
    ) -> TaskQueue:
        """Create a :class:`TaskQueue` sharing this client's config, proxy, and session store."""

        def _factory() -> BiliClient:
            return BiliClient(
                config=self.config,
                session_store=self.session_store,
                proxy=self._proxy_override,
                session_dir=self._session_dir,
                ffmpeg_bin=self._ffmpeg_bin,
                transport=self._transport,
                page_delay=self._page_delay,
            )

        return TaskQueue(
            _factory,
            max_workers=max_workers,
            max_history=max_history,
            max_queued=max_queued,
        )

    def run_batch(
        self,
        targets: Sequence[str],
        request: TaskRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        max_workers: int = 1,
    ) -> BatchResult:
        """Execute any typed request across multiple targets with upfront auth.

        Defaults to ``max_workers=1`` (strict sequential FIFO). Higher values run
        targets concurrently via a bounded thread pool while preserving input order.
        """
        if not isinstance(request, _TASK_REQUEST_TYPES):
            raise TypeError(f"Unsupported TaskRequest type: {type(request).__name__}")
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if not targets:
            return BatchResult(items=())
        if cancel is not None and cancel.is_cancelled:
            cancelled = CancelledError().to_info()
            return BatchResult(
                items=tuple(
                    TaskResult(target=t, status=TaskStatus.CANCELLED, error=cancelled)
                    for t in targets
                )
            )

        try:
            cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            err = exc.to_info()
            return BatchResult(
                items=tuple(
                    TaskResult(target=t, status=TaskStatus.FAILED, error=err) for t in targets
                )
            )

        if max_workers == 1 or len(targets) == 1:
            return self._run_batch_sequential(
                cred, http, wbi, targets, request, on_event=on_event, cancel=cancel
            )
        return self._run_batch_concurrent(
            cred,
            http,
            wbi,
            targets,
            request,
            max_workers=max_workers,
            on_event=on_event,
            cancel=cancel,
        )

    def _run_batch_sequential(
        self,
        cred: Credential,
        http: BiliHttpClient,
        wbi: WbiSigner,
        targets: Sequence[str],
        request: TaskRequest,
        *,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
    ) -> BatchResult:
        results: list[TaskResult] = []
        cancelled_info = CancelledError().to_info()
        for idx, target in enumerate(targets):
            if cancel is not None and cancel.is_cancelled:
                results.extend(
                    TaskResult(target=rest, status=TaskStatus.CANCELLED, error=cancelled_info)
                    for rest in targets[idx:]
                )
                break
            res = self._dispatch_request(
                cred, http, wbi, target, request, on_event=on_event, cancel=cancel
            )
            results.append(res)
            if res.status == TaskStatus.CANCELLED:
                results.extend(
                    TaskResult(target=rest, status=TaskStatus.CANCELLED, error=cancelled_info)
                    for rest in targets[idx + 1 :]
                )
                break
        return BatchResult(items=tuple(results))

    def _run_batch_concurrent(
        self,
        cred: Credential,
        http: BiliHttpClient,
        wbi: WbiSigner,
        targets: Sequence[str],
        request: TaskRequest,
        *,
        max_workers: int,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
    ) -> BatchResult:
        cancelled_info = CancelledError().to_info()
        ordered: list[Optional[TaskResult]] = [None] * len(targets)

        def _run_one(idx: int, target: str) -> TaskResult:
            if cancel is not None and cancel.is_cancelled:
                return TaskResult(target=target, status=TaskStatus.CANCELLED, error=cancelled_info)
            scoped_sink: Optional[EventSink] = None
            if on_event is not None:
                task_tag = f"batch-{idx + 1}"

                def _forward(event: Event, _tag: str = task_tag) -> None:
                    on_event(replace(event, task_id=_tag))

                scoped_sink = _forward
            return self._dispatch_request(
                cred, http, wbi, target, request, on_event=scoped_sink, cancel=cancel
            )

        worker_count = min(max_workers, len(targets))
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="bili-dl-batch") as ex:
            futures: dict[Future[TaskResult], int] = {
                ex.submit(_run_one, idx, target): idx for idx, target in enumerate(targets)
            }
            for fut in as_completed(futures):
                idx = futures[fut]
                ordered[idx] = fut.result()

        final_items = tuple(
            item
            if item is not None
            else TaskResult(target=targets[i], status=TaskStatus.CANCELLED, error=cancelled_info)
            for i, item in enumerate(ordered)
        )
        return BatchResult(items=final_items)
