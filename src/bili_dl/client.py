"""Public SDK facade: BiliClient orchestrates auth, media, subtitles, comments, search, and batches.

SDK contract:
- Query / in-memory build methods (``resolve_video``, ``list_subtitles``, ``inspect_video``,
  ``build_digest``, ``search``) raise :class:`BiliError` on failure and return typed
  immutable domain values (carrying ``warnings: tuple[WarningInfo, ...]`` when applicable).
- Execution / persistence methods (``download_*``, ``save_*``, ``export_search``, ``run``,
  ``run_batch``) return :class:`TaskResult` or :class:`BatchResult` instead of raising
  operational :class:`BiliError`s.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Optional

import httpx

from .auth.credential import Credential
from .auth.qr import DEFAULT_QR_COMPLETE_WAIT, QrSession
from .auth.service import AuthService, AuthStatus, LoginResult, LogoutResult
from .auth.store import FileSessionStore, MemorySessionStore, SessionSnapshot, SessionStore
from .content.comments import CommentService
from .content.cover import CoverService
from .content.digest import DigestService, VideoDigest
from .content.search import (
    SearchPlan,
    SearchResult,
    SearchService,
    requires_auth_for_query,
    resolve_search_plan,
)
from .content.subtitles import SubtitleService, SubtitleTrack
from .core.config import AppConfig, load_config
from .core.errors import AuthError, BiliError, CancelledError, UsageError
from .core.events import (
    ArtifactEvent,
    CancelToken,
    Event,
    EventSink,
    StageEvent,
    WarningEvent,
    emit_event,
)
from .core.fs import resolve_destination
from .core.http import BiliHttpClient
from .core.models import (
    Artifact,
    ArtifactKind,
    BatchResult,
    CommentRequest,
    ConflictPolicy,
    CoverRequest,
    DigestRequest,
    MediaMode,
    MediaRequest,
    SearchRequest,
    SearchType,
    SubtitleRequest,
    TaskRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from .core.paths import default_config_file, expand_path
from .core.queue import DEFAULT_MAX_QUEUED, TaskQueue
from .core.requests import RequestDefaults
from .core.wbi import WbiSigner
from .media.service import MediaService
from .targets.query import GLOBAL_SCOPE, QueryScope, resolve_scope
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
        self._search = (
            SearchService(self.config)
            if page_delay is None
            else SearchService(self.config, page_delay=page_delay)
        )

        self._lock = threading.RLock()
        self._http: Optional[BiliHttpClient] = None
        self._http_fingerprint: Optional[str] = None
        self._wbi: Optional[WbiSigner] = None
        self._anon_http: Optional[BiliHttpClient] = None
        self._anon_wbi: Optional[WbiSigner] = None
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
            anon_http = self._anon_http
            self._http = None
            self._http_fingerprint = None
            self._wbi = None
            self._anon_http = None
            self._anon_wbi = None
            self._verified_fingerprint = None
            self._verified_at = 0.0
        if http is not None:
            http.close()
        if anon_http is not None:
            anon_http.close()

    def _ensure_anon_http(self) -> tuple[BiliHttpClient, WbiSigner]:
        with self._lock:
            if self._anon_http is None or self._anon_wbi is None:
                self._anon_http = BiliHttpClient(
                    proxy=self.proxy,
                    timeout=self.config.network.timeout,
                    cookies=None,
                    transport=self._transport,
                )
                self._anon_wbi = WbiSigner(self._anon_http)
            return self._anon_http, self._anon_wbi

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

    def start_qr_login(self) -> QrSession:
        """Phase 1 of stateless QR login: issue a QR session and return immediately."""
        return self.auth.start_qr_login()

    def complete_qr_login(
        self,
        qrcode_key: str,
        *,
        wait_seconds: float = DEFAULT_QR_COMPLETE_WAIT,
        on_scanned: Optional[Callable[[], None]] = None,
        cancel: Optional[CancelToken] = None,
    ) -> LoginResult:
        """Phase 2 of stateless QR login: exchange a confirmed ``qrcode_key`` and persist."""
        result = self.auth.complete_qr_login(
            qrcode_key,
            wait_seconds=wait_seconds,
            on_scanned=on_scanned,
            cancel=cancel,
        )
        # Drop cached HTTP session so subsequent calls pick up the newly logged-in credential.
        self.close()
        return result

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

    def _prepare_search(
        self,
        request: SearchRequest,
        *,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
    ) -> tuple[QueryScope, SearchPlan]:
        if cancel is not None:
            cancel.raise_if_cancelled()
        if request.scope and request.scope.strip():
            emit_event(
                on_event, StageEvent(task_id=task_id, stage="resolving", detail=request.scope)
            )
            anon_http, _anon_wbi = self._ensure_anon_http()
            scope = resolve_scope(anon_http, request.scope, allow_bare_uid=True)
        else:
            scope = GLOBAL_SCOPE
        return scope, resolve_search_plan(request, scope)

    def _select_search_http(
        self,
        scope: QueryScope,
        result_kind: SearchType,
        *,
        task_id: str,
        on_event: Optional[EventSink],
    ) -> tuple[BiliHttpClient, WbiSigner, tuple[WarningInfo, ...]]:
        if requires_auth_for_query(scope, result_kind):
            _cred, http, wbi = self._ensure_http(on_event=on_event)
            return http, wbi, ()
        try:
            if self.session_store.load() is not None:
                _cred, http, wbi = self._ensure_http(on_event=on_event)
                return http, wbi, ()
        except AuthError as exc:
            warn = WarningInfo(
                code="auth_fallback_anonymous",
                message=f"本地登录态不可用（{exc.message}），已自动回退为匿名公开检索",
            )
            emit_event(
                on_event,
                WarningEvent(task_id=task_id, code=warn.code, message=warn.message),
            )
            http, wbi = self._ensure_anon_http()
            return http, wbi, (warn,)
        http, wbi = self._ensure_anon_http()
        return http, wbi, ()

    def search(
        self,
        request: SearchRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> SearchResult:
        """Search global Bilibili or discover videos/collections inside any container scope."""
        task_id = uuid.uuid4().hex[:8]
        scope, plan = self._prepare_search(
            request, task_id=task_id, on_event=on_event, cancel=cancel
        )
        http, wbi, auth_warnings = self._select_search_http(
            scope, plan.result_kind, task_id=task_id, on_event=on_event
        )
        return self._search.search_resolved(
            http,
            wbi,
            scope,
            request,
            plan=plan,
            initial_warnings=auth_warnings,
            on_event=on_event,
            cancel=cancel,
            task_id=task_id,
        )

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

    def save_search(
        self,
        result: SearchResult,
        request: Optional[SearchRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        """Atomically persist a video :class:`SearchResult` as a ``--batch`` manifest."""
        req = request or self.defaults.search()
        return self._search.publish_manifest(result, req, target=target, on_event=on_event)

    def export_search(
        self,
        request: SearchRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Search and atomically export video results into a ``--batch`` manifest ``.txt`` file."""
        effective_target = request.scope or request.keyword or "search"
        task_id = uuid.uuid4().hex[:8]
        try:
            scope, plan = self._prepare_search(
                request, task_id=task_id, on_event=on_event, cancel=cancel
            )
            if plan.result_kind != SearchType.VIDEO:
                raise UsageError("仅视频检索结果支持导出批量清单")

            explicit_file = (
                expand_path(request.output_file) if request.output_file is not None else None
            )
            if explicit_file is not None and request.conflict == ConflictPolicy.SKIP:
                resolved, should_skip = resolve_destination(explicit_file, request.conflict)
                if should_skip:
                    art = Artifact(ArtifactKind.MANIFEST, resolved, skipped=True)
                    emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                    return TaskResult(effective_target, TaskStatus.SKIPPED, artifacts=(art,))

            http, wbi, auth_warnings = self._select_search_http(
                scope, plan.result_kind, task_id=task_id, on_event=on_event
            )
            result = self._search.search_resolved(
                http,
                wbi,
                scope,
                request,
                plan=plan,
                initial_warnings=auth_warnings,
                on_event=on_event,
                cancel=cancel,
                task_id=task_id,
            )
            if cancel is not None:
                cancel.raise_if_cancelled()
            return self._search.publish_manifest(
                result,
                request,
                target=result.scope.canonical_url,
                on_event=on_event,
                cancel=cancel,
                task_id=task_id,
            )
        except CancelledError as exc:
            return TaskResult(effective_target, TaskStatus.CANCELLED, error=exc.to_info())
        except BiliError as exc:
            return TaskResult(effective_target, TaskStatus.FAILED, error=exc.to_info())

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
        if cancel is not None and cancel.is_cancelled:
            return TaskResult(
                target=target,
                status=TaskStatus.CANCELLED,
                error=CancelledError().to_info(),
            )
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
