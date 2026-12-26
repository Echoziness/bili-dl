"""Public SDK facade: BiliClient orchestrates auth, media, subtitles, comments, and batches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
from .content.digest import DigestService
from .content.lists import ListService, VideoList
from .content.subtitles import SubtitleService, SubtitleTrack
from .core.config import AppConfig, load_config
from .core.errors import BiliError, CancelledError
from .core.events import CancelToken, EventSink, WarningEvent, emit_event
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
from .core.wbi import WbiSigner
from .media.service import MediaService
from .targets.resolver import PageMeta, VideoMeta, resolve_video_meta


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


class BiliClient:
    """Thread-friendly, zero-UI SDK facade shared by CLI, TUI, GUI, and third-party callers."""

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
        self.proxy = self.config.resolved_proxy(proxy)
        self._transport = transport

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

        self._http: Optional[BiliHttpClient] = None
        self._http_fingerprint: Optional[str] = None
        self._wbi: Optional[WbiSigner] = None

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
        if self._http is not None:
            self._http.close()
            self._http = None
            self._http_fingerprint = None
            self._wbi = None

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
            credential = self.auth.ensure_session(
                on_warning=lambda warn: emit_event(
                    on_event, WarningEvent(task_id="auth", code=warn.code, message=warn.message)
                )
            )
        if self._http is None or self._http_fingerprint != credential.fingerprint:
            if self._http is not None:
                self._http.close()
            self._http = BiliHttpClient(
                proxy=self.proxy,
                timeout=self.config.network.timeout,
                cookies=credential.to_httpx_cookies(),
                transport=self._transport,
            )
            self._http_fingerprint = credential.fingerprint
            self._wbi = WbiSigner(self._http)
        assert self._wbi is not None
        return credential, self._http, self._wbi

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

    # ── Metadata & Discovery ──────────────────────────────────────────────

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
    ) -> VideoInspection:
        """Resolve video metadata and optionally probe subtitles (soft-failing on subtitle errors)."""
        _cred, http, wbi = self._ensure_http()
        meta = resolve_video_meta(http, target, parts=parts)
        if not probe_subtitles:
            return VideoInspection(meta=meta)
        probe_parts = parts
        if probe_parts is None and meta.selected_parts:
            probe_parts = str(meta.selected_parts[0].part)
        try:
            tracks = tuple(
                self.subtitles.list_tracks(http, wbi, meta.canonical_url, parts=probe_parts)
            )
            return VideoInspection(meta=meta, subtitles=tracks, subtitle_probed=True)
        except BiliError as exc:
            return VideoInspection(meta=meta, subtitle_probed=False, subtitle_warning=exc.message)

    # ── Downloads ─────────────────────────────────────────────────────────

    def download_media(
        self,
        target: str,
        request: Optional[MediaRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or MediaRequest(
            mode=self.config.download.mode,
            conflict=self.config.download.conflict,
            quality=self.config.download.quality,
            vcodec=self.config.download.vcodec,
            acodec=self.config.download.acodec,
            filename_template=self.config.download.filename_template,
        )
        if req.mode == MediaMode.SUBTITLE:
            return self.download_subtitles(
                target,
                SubtitleRequest(
                    output_dir=req.output_dir,
                    languages=self.config.subtitles.languages,
                    conflict=req.conflict,
                    filename_template=req.filename_template,
                    parts=req.parts,
                ),
                on_event=on_event,
                cancel=cancel,
            )

        try:
            cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())

        return self.media.download(
            target,
            req,
            credential=cred,
            http=http,
            wbi=wbi,
            on_event=on_event,
            cancel=cancel,
        )

    def download_subtitles(
        self,
        target: str,
        request: Optional[SubtitleRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or SubtitleRequest(
            languages=self.config.subtitles.languages,
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        try:
            _cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self.subtitles.download(http, wbi, target, req, on_event=on_event, cancel=cancel)

    def download_cover(
        self,
        target: str,
        request: Optional[CoverRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or CoverRequest(
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        try:
            _cred, http, _wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self.cover.download(http, target, req, on_event=on_event, cancel=cancel)

    def download_comments(
        self,
        target: str,
        request: Optional[CommentRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or CommentRequest(
            sort=self.config.comments.sort,
            fields=self.config.comments.fields,
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        try:
            _cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self.comments.download(http, wbi, target, req, on_event=on_event, cancel=cancel)

    def build_digest(
        self,
        target: str,
        request: Optional[DigestRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> dict[str, Any]:
        """Build a single-document structured JSON digest (metadata + subtitles + comments)."""
        req = request or DigestRequest(
            languages=self.config.subtitles.languages,
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        _cred, http, wbi = self._ensure_http(on_event=on_event)
        payload, _warnings = self.digest.build(
            http, wbi, target, req, on_event=on_event, cancel=cancel
        )
        return payload

    def save_digest_payload(
        self,
        payload: dict[str, Any],
        request: Optional[DigestRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        """Atomically persist a digest payload returned by :meth:`build_digest`."""
        req = request or DigestRequest(
            languages=self.config.subtitles.languages,
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        return self.digest.publish_payload(payload, req, target=target, on_event=on_event)

    def download_digest(
        self,
        target: str,
        request: Optional[DigestRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        req = request or DigestRequest(
            languages=self.config.subtitles.languages,
            conflict=self.config.download.conflict,
            filename_template=self.config.download.filename_template,
        )
        try:
            _cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
        return self.digest.download(http, wbi, target, req, on_event=on_event, cancel=cancel)

    def fetch_list(
        self,
        target: str,
        request: Optional[ListRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoList:
        """Fetch bounded video items from a collection, series, favorite folder, or UP space."""
        req = request or ListRequest(conflict=self.config.download.conflict)
        _cred, http, wbi = self._ensure_http(on_event=on_event)
        vlist, _warnings = self.lists.fetch(
            http, wbi, target, req, on_event=on_event, cancel=cancel
        )
        return vlist

    def save_list(
        self,
        vlist: VideoList,
        request: Optional[ListRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        """Atomically persist a :class:`VideoList` returned by :meth:`fetch_list`."""
        req = request or ListRequest(conflict=self.config.download.conflict)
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
        req = request or ListRequest(conflict=self.config.download.conflict)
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
        if isinstance(request, MediaRequest):
            return self.download_media(target, request, on_event=on_event, cancel=cancel)
        if isinstance(request, SubtitleRequest):
            return self.download_subtitles(target, request, on_event=on_event, cancel=cancel)
        if isinstance(request, CoverRequest):
            return self.download_cover(target, request, on_event=on_event, cancel=cancel)
        if isinstance(request, DigestRequest):
            return self.download_digest(target, request, on_event=on_event, cancel=cancel)
        return self.download_comments(target, request, on_event=on_event, cancel=cancel)

    def run_batch(
        self,
        targets: Sequence[str],
        request: TaskRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> BatchResult:
        """Execute any typed request sequentially across multiple targets."""
        return self.download_batch(
            targets,
            media_request=request if isinstance(request, MediaRequest) else None,
            subtitle_request=request if isinstance(request, SubtitleRequest) else None,
            cover_request=request if isinstance(request, CoverRequest) else None,
            digest_request=request if isinstance(request, DigestRequest) else None,
            comment_request=request if isinstance(request, CommentRequest) else None,
            on_event=on_event,
            cancel=cancel,
        )

    def download_batch(
        self,
        targets: Sequence[str],
        *,
        media_request: Optional[MediaRequest] = None,
        subtitle_request: Optional[SubtitleRequest] = None,
        cover_request: Optional[CoverRequest] = None,
        comment_request: Optional[CommentRequest] = None,
        digest_request: Optional[DigestRequest] = None,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> BatchResult:
        """Sequentially process multiple targets with single upfront auth verification."""
        if not targets:
            return BatchResult(items=())

        try:
            cred, http, wbi = self._ensure_http(on_event=on_event)
        except BiliError as exc:
            err = exc.to_info()
            return BatchResult(
                items=tuple(
                    TaskResult(target=t, status=TaskStatus.FAILED, error=err) for t in targets
                )
            )

        results: list[TaskResult] = []
        for target in targets:
            if cancel is not None and cancel.is_cancelled:
                results.append(
                    TaskResult(
                        target=target,
                        status=TaskStatus.CANCELLED,
                        error=CancelledError().to_info(),
                    )
                )
                continue
            if comment_request is not None:
                res = self.comments.download(
                    http, wbi, target, comment_request, on_event=on_event, cancel=cancel
                )
            elif digest_request is not None:
                res = self.digest.download(
                    http, wbi, target, digest_request, on_event=on_event, cancel=cancel
                )
            elif cover_request is not None:
                res = self.cover.download(
                    http, target, cover_request, on_event=on_event, cancel=cancel
                )
            elif subtitle_request is not None:
                res = self.subtitles.download(
                    http, wbi, target, subtitle_request, on_event=on_event, cancel=cancel
                )
            else:
                req = media_request or MediaRequest(
                    mode=self.config.download.mode,
                    conflict=self.config.download.conflict,
                    quality=self.config.download.quality,
                    vcodec=self.config.download.vcodec,
                    acodec=self.config.download.acodec,
                    filename_template=self.config.download.filename_template,
                )
                if req.mode == MediaMode.SUBTITLE:
                    res = self.subtitles.download(
                        http,
                        wbi,
                        target,
                        SubtitleRequest(
                            output_dir=req.output_dir,
                            languages=self.config.subtitles.languages,
                            conflict=req.conflict,
                            filename_template=req.filename_template,
                            parts=req.parts,
                        ),
                        on_event=on_event,
                        cancel=cancel,
                    )
                else:
                    res = self.media.download(
                        target,
                        req,
                        credential=cred,
                        http=http,
                        wbi=wbi,
                        on_event=on_event,
                        cancel=cancel,
                    )
            results.append(res)
            if res.status == TaskStatus.CANCELLED:
                break
        return BatchResult(items=tuple(results))
