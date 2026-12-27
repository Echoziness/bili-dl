"""High-level MediaService: native UGC DASH pipeline, FFmpeg single-pass mux, and yt-dlp fallback."""

from __future__ import annotations

import contextlib
import functools
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional, TypeVar

from ..auth.credential import Credential
from ..core.config import AppConfig
from ..core.errors import (
    BiliError,
    CancelledError,
    DependencyMissingError,
    MediaError,
    PostProcessError,
)
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    StageEvent,
    WarningEvent,
    emit_event,
)
from ..core.fs import (
    DEFAULT_MULTI_TEMPLATE,
    DEFAULT_SINGLE_TEMPLATE,
    atomic_publish,
    render_output_path,
    resolve_destination,
    staging_dir,
)
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient
from ..core.models import (
    Artifact,
    ArtifactKind,
    AudioCodecPreference,
    ConflictPolicy,
    MediaMode,
    MediaRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.wbi import WbiSigner
from ..targets.resolver import PageMeta, TargetKind, VideoMeta, resolve_target, resolve_video_meta
from . import ffmpeg as ff
from . import isobmff, playurl, stream, ytdlp_adapter

_MAX_EMBED_COVER_BYTES = 20 * 1024 * 1024
_MP4_AUDIO_EXTS = frozenset({"m4a", "mp4", "m4s"})
_ACODEC_FOURCCS: dict[AudioCodecPreference, frozenset[bytes]] = {
    AudioCodecPreference.FLAC: frozenset({b"fLaC"}),
    AudioCodecPreference.AAC: frozenset({b"mp4a"}),
}
_T = TypeVar("_T")


def _acodec_matches_local_video(video_path: Path, pref: AudioCodecPreference) -> bool:
    if pref == AudioCodecPreference.ANY:
        return True
    expected = _ACODEC_FOURCCS.get(pref)
    if not expected:
        return True
    entries = isobmff.audio_sample_entries(video_path)
    if not entries:
        return True
    return bool(entries & expected)


def _run_with_cover_fallback(
    op: Callable[..., _T],
    *args: Any,
    metadata: Optional[ff.ContainerMetadata],
    cover_path: Optional[Path],
    label: str,
    add_warning: Callable[[str, str], None],
    **extra_kwargs: Any,
) -> _T:
    base_kwargs: dict[str, Any] = dict(extra_kwargs)
    if metadata is not None:
        base_kwargs["metadata"] = metadata
    if cover_path is not None:
        try:
            return op(*args, **base_kwargs, cover_path=cover_path)
        except PostProcessError as cover_exc:
            result = op(*args, **base_kwargs)
            add_warning(
                "cover_embed_skipped",
                f"{label}封面内嵌失败，已跳过封面：{cover_exc.message}",
            )
            return result
    return op(*args, **base_kwargs)


@dataclass(frozen=True)
class _PlannedEntry:
    url: str
    variables: Optional[dict[str, str | int]]
    default_template: str
    bvid: Optional[str] = None
    cid: Optional[int] = None
    container_metadata: Optional[ff.ContainerMetadata] = None
    cover_url: Optional[str] = None


@dataclass(frozen=True)
class _EntryRunContext:
    """Bundled per-task execution parameters shared across native DASH and fallback paths."""

    request: MediaRequest
    output_dir: Path
    audio_dir: Path
    format_selector: str
    credential: Optional[Credential]
    http: Optional[BiliHttpClient]
    wbi: Optional[WbiSigner]
    ffmpeg_bin: Optional[str]
    task_id: str
    on_event: Optional[EventSink]
    cancel: Optional[CancelToken]
    add_warning: Callable[[str, str], None]


class _LazyCoverCache:
    """Best-effort cookie-less cover fetcher scoped to a single download task."""

    def __init__(
        self,
        *,
        enabled: bool,
        ffmpeg_bin: Optional[str],
        http: Optional[BiliHttpClient],
        proxy: str,
        timeout: float,
        add_warning: Callable[[str, str], None],
    ) -> None:
        self._enabled = enabled and ffmpeg_bin is not None
        self._ffmpeg_bin = ffmpeg_bin
        self._http = http
        self._proxy = proxy
        self._timeout = timeout
        self._add_warning = add_warning
        self._temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._cache: dict[str, Optional[Path]] = {}

    def get(self, cover_url: Optional[str]) -> Optional[Path]:
        if not self._enabled or not cover_url or self._ffmpeg_bin is None:
            return None
        if cover_url in self._cache:
            return self._cache[cover_url]

        owned_http: Optional[BiliHttpClient] = None
        try:
            public_http = self._http.public() if self._http is not None else None
            if public_http is None:
                owned_http = BiliHttpClient(proxy=self._proxy, timeout=self._timeout)
                public_http = owned_http
            data, _content_type = public_http.get_bytes(
                cover_url, timeout=min(self._timeout, DEFAULT_TIMEOUT)
            )
            if not data:
                self._add_warning("cover_embed_skipped", "跳过封面内嵌：封面响应为空")
                self._cache[cover_url] = None
                return None
            if len(data) > _MAX_EMBED_COVER_BYTES:
                self._add_warning("cover_embed_skipped", "跳过封面内嵌：封面体积超过上限")
                self._cache[cover_url] = None
                return None
            if self._temp_dir is None:
                self._temp_dir = tempfile.TemporaryDirectory(prefix=".bili_dl_cover_")
            cache_dir = Path(self._temp_dir.name)
            raw_path = cache_dir / f"raw_{uuid.uuid4().hex[:8]}.img"
            raw_path.write_bytes(data)
            prepared = ff.prepare_cover_image(raw_path, cache_dir, self._ffmpeg_bin)
            self._cache[cover_url] = prepared
            return prepared
        except (BiliError, OSError) as exc:
            detail = exc.message if isinstance(exc, BiliError) else str(exc)
            self._add_warning("cover_embed_skipped", f"跳过封面内嵌：{detail}")
            self._cache[cover_url] = None
            return None
        finally:
            if owned_http is not None:
                owned_http.close()

    def close(self) -> None:
        if self._temp_dir is not None:
            with contextlib.suppress(OSError):
                self._temp_dir.cleanup()
            self._temp_dir = None

    def __enter__(self) -> _LazyCoverCache:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _build_container_metadata(meta: VideoMeta, page: PageMeta) -> ff.ContainerMetadata:
    date_str = (
        datetime.fromtimestamp(meta.pubdate, tz=UTC).strftime("%Y-%m-%d")
        if meta.pubdate is not None
        else ""
    )
    if meta.is_multi_part or page.part > 1:
        title = f"P{page.part} {page.title}"
        album = meta.title
    else:
        title = meta.title
        album = ""
    return ff.ContainerMetadata(
        title=title,
        artist=meta.owner_name,
        album=album,
        date=date_str,
        genre=meta.tname,
        description=meta.description,
        comment=meta.canonical_url,
    )


class MediaService:
    """Coordinate video/audio downloads with isolated staging and atomic publishing."""

    def __init__(
        self,
        config: AppConfig,
        *,
        proxy: Optional[str] = None,
        ffmpeg_bin: Optional[str] = None,
        resolve_ffmpeg: bool = True,
    ) -> None:
        self.config = config
        self.proxy = config.resolved_proxy(proxy)
        self._ffmpeg_resolved = not resolve_ffmpeg or ffmpeg_bin is not None
        self._ffmpeg_bin = ffmpeg_bin

    def ffmpeg_executable(self) -> Optional[str]:
        if not self._ffmpeg_resolved:
            self._ffmpeg_bin = ff.find_ffmpeg()
            self._ffmpeg_resolved = True
        return self._ffmpeg_bin

    def download(
        self,
        target: str,
        request: MediaRequest,
        *,
        credential: Optional[Credential] = None,
        http: Optional[BiliHttpClient] = None,
        wbi: Optional[WbiSigner] = None,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Download video and/or audio for *target* (single part, multi-P, bangumi, or direct URL)."""
        task_id = uuid.uuid4().hex[:8]
        warnings: list[WarningInfo] = []
        artifacts: list[Artifact] = []

        def add_warning(code: str, message: str) -> None:
            info = WarningInfo(code, message)
            warnings.append(info)
            emit_event(on_event, WarningEvent(task_id=task_id, code=code, message=message))

        try:
            if cancel is not None:
                cancel.raise_if_cancelled()

            output_dir = self.config.resolved_output_dir(request.output_dir)
            audio_dir = self.config.resolved_audio_dir(request.audio_dir)
            format_selector = ytdlp_adapter.build_format_selector(request)
            ffmpeg_bin = self.ffmpeg_executable()
            if ffmpeg_bin is None:
                add_warning(
                    "ffmpeg_unavailable",
                    "ffmpeg 不可用，DASH 合并可能失败，将跳过独立音频提取与容器整理",
                )

            with contextlib.ExitStack() as stack:
                active_http = http
                if active_http is None and not target.startswith(
                    ("http://127.0.0.1", "http://localhost")
                ):
                    cookies = credential.to_httpx_cookies() if credential is not None else None
                    active_http = stack.enter_context(
                        BiliHttpClient(
                            proxy=self.proxy, timeout=self.config.network.timeout, cookies=cookies
                        )
                    )
                active_wbi = (
                    wbi
                    if wbi is not None
                    else (WbiSigner(active_http) if active_http is not None else None)
                )

                emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
                plan = self._resolve_plan(target, request, http=active_http)

                ctx = _EntryRunContext(
                    request=request,
                    output_dir=output_dir,
                    audio_dir=audio_dir,
                    format_selector=format_selector,
                    credential=credential,
                    http=active_http,
                    wbi=active_wbi,
                    ffmpeg_bin=ffmpeg_bin,
                    task_id=task_id,
                    on_event=on_event,
                    cancel=cancel,
                    add_warning=add_warning,
                )
                cover_cache = stack.enter_context(
                    _LazyCoverCache(
                        enabled=request.embed_metadata,
                        ffmpeg_bin=ffmpeg_bin,
                        http=active_http,
                        proxy=self.proxy,
                        timeout=self.config.network.timeout,
                        add_warning=add_warning,
                    )
                )

                partial_error: Optional[BiliError] = None
                for entry in plan:
                    if cancel is not None:
                        cancel.raise_if_cancelled()
                    template = (
                        request.filename_template
                        or self.config.download.filename_template
                        or entry.default_template
                    )
                    entry_artifacts, entry_partial = self._download_one(
                        entry,
                        template=template,
                        container_metadata=(
                            entry.container_metadata if request.embed_metadata else None
                        ),
                        get_cover=functools.partial(cover_cache.get, entry.cover_url),
                        ctx=ctx,
                    )
                    artifacts.extend(entry_artifacts)
                    if entry_partial is not None and partial_error is None:
                        partial_error = entry_partial

            if partial_error is not None:
                return TaskResult(
                    target=target,
                    status=TaskStatus.PARTIAL,
                    artifacts=tuple(artifacts),
                    warnings=tuple(warnings),
                    error=partial_error.to_info(),
                )
            if artifacts and all(item.skipped for item in artifacts):
                return TaskResult(
                    target=target,
                    status=TaskStatus.SKIPPED,
                    artifacts=tuple(artifacts),
                    warnings=tuple(warnings),
                )
            return TaskResult(
                target=target,
                status=TaskStatus.SUCCEEDED,
                artifacts=tuple(artifacts),
                warnings=tuple(warnings),
            )
        except CancelledError as exc:
            return TaskResult(
                target=target,
                status=TaskStatus.CANCELLED,
                artifacts=tuple(artifacts),
                warnings=tuple(warnings),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                target=target,
                status=TaskStatus.PARTIAL if artifacts else TaskStatus.FAILED,
                artifacts=tuple(artifacts),
                warnings=tuple(warnings),
                error=exc.to_info(),
            )

    def _resolve_plan(
        self,
        target: str,
        request: MediaRequest,
        *,
        http: Optional[BiliHttpClient],
    ) -> list[_PlannedEntry]:
        """Build resolved per-part download plans with optional container metadata."""
        if target.startswith(("http://127.0.0.1", "http://localhost")) or http is None:
            return [_PlannedEntry(url=target, variables=None, default_template="{title}")]

        ref = resolve_target(http, target)
        if ref.kind == TargetKind.BANGUMI:
            return [
                _PlannedEntry(url=ref.canonical_url, variables=None, default_template="{title}")
            ]

        meta: VideoMeta = resolve_video_meta(http, ref.canonical_url, parts=request.parts)
        items: list[_PlannedEntry] = []
        for page in meta.selected_parts:
            url = (
                f"https://www.bilibili.com/video/{meta.bvid}?p={page.part}"
                if page.part > 1 or meta.is_multi_part
                else f"https://www.bilibili.com/video/{meta.bvid}"
            )
            default_tpl = (
                DEFAULT_MULTI_TEMPLATE
                if meta.is_multi_part or page.part > 1
                else DEFAULT_SINGLE_TEMPLATE
            )
            variables: dict[str, str | int] = {
                "title": meta.title,
                "bvid": meta.bvid,
                "aid": meta.aid,
                "part": page.part,
                "part_title": page.title,
                "owner": meta.owner_name,
            }
            items.append(
                _PlannedEntry(
                    url=url,
                    variables=variables,
                    default_template=default_tpl,
                    bvid=meta.bvid,
                    cid=page.cid,
                    container_metadata=_build_container_metadata(meta, page),
                    cover_url=meta.cover_url,
                )
            )
        return items

    def _check_skip_fast_path(
        self,
        variables: Optional[dict[str, str | int]],
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: _EntryRunContext,
    ) -> Optional[tuple[list[Artifact], Optional[BiliError]]]:
        """Return early when target outputs already exist under ``ConflictPolicy.SKIP``."""
        policy = ctx.request.conflict
        if variables is None or policy != ConflictPolicy.SKIP:
            return None

        if ctx.request.mode == MediaMode.AUDIO:
            candidate_audio = render_output_path(
                ctx.audio_dir, template, variables, extension="m4a", fallback_stem="audio"
            )
            resolved_a, skip_a = resolve_destination(candidate_audio, policy)
            if skip_a:
                art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
                emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=art))
                return [art], None
            return None

        candidate_video = render_output_path(
            ctx.output_dir, template, variables, extension="mp4", fallback_stem="video"
        )
        resolved_v, skip_v = resolve_destination(candidate_video, policy)
        if not skip_v:
            return None

        v_art = Artifact(ArtifactKind.VIDEO, resolved_v, skipped=True)
        emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=v_art))
        if ctx.request.mode == MediaMode.VIDEO:
            return [v_art], None

        candidate_audio = render_output_path(
            ctx.audio_dir, template, variables, extension="m4a", fallback_stem="audio"
        )
        resolved_a, skip_a = resolve_destination(candidate_audio, policy)
        if skip_a:
            a_art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
            emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=a_art))
            return [v_art, a_art], None

        if ctx.cancel is not None:
            ctx.cancel.raise_if_cancelled()
        if not _acodec_matches_local_video(resolved_v, ctx.request.acodec):
            return None
        extracted, extract_err = self._publish_audio_from_source(
            resolved_v,
            candidate_audio,
            container_metadata,
            get_cover(),
            ctx,
            is_raw_audio=False,
        )
        artifacts_out = [v_art]
        if extracted is not None:
            artifacts_out.append(extracted)
        return artifacts_out, extract_err

    def _download_entry_streams(
        self,
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        if (
            entry.bvid is not None
            and entry.cid is not None
            and entry.variables is not None
            and ctx.http is not None
            and ctx.wbi is not None
            and not ctx.request.format_override
            and (ctx.request.mode == MediaMode.AUDIO or ctx.ffmpeg_bin is not None)
        ):
            try:
                return self._download_native_dash(
                    bvid=entry.bvid,
                    cid=entry.cid,
                    url=entry.url,
                    variables=entry.variables,
                    http=ctx.http,
                    wbi=ctx.wbi,
                    template=template,
                    container_metadata=container_metadata,
                    get_cover=get_cover,
                    ctx=ctx,
                )
            except playurl.NativeFallbackRequired as exc:
                ctx.add_warning("native_dash_fallback", f"{exc}，已自动回退兼容下载器")

        return self._download_via_ytdlp(
            entry,
            template=template,
            container_metadata=container_metadata,
            get_cover=get_cover,
            ctx=ctx,
        )

    def _download_one(
        self,
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        if (
            entry.variables is not None
            and ctx.request.conflict == ConflictPolicy.SKIP
            and ctx.request.mode == MediaMode.ALL
            and ctx.request.acodec != AudioCodecPreference.ANY
        ):
            cand_v = render_output_path(
                ctx.output_dir, template, entry.variables, extension="mp4", fallback_stem="video"
            )
            resolved_v, skip_v = resolve_destination(cand_v, ctx.request.conflict)
            cand_a = render_output_path(
                ctx.audio_dir, template, entry.variables, extension="m4a", fallback_stem="audio"
            )
            _resolved_a, skip_a = resolve_destination(cand_a, ctx.request.conflict)
            if (
                skip_v
                and not skip_a
                and not _acodec_matches_local_video(resolved_v, ctx.request.acodec)
            ):
                v_art = Artifact(ArtifactKind.VIDEO, resolved_v, skipped=True)
                emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=v_art))
                audio_req = replace(ctx.request, mode=MediaMode.AUDIO)
                audio_ctx = replace(
                    ctx,
                    request=audio_req,
                    format_selector=ytdlp_adapter.build_format_selector(audio_req),
                )
                audio_arts, audio_err = self._download_entry_streams(
                    entry,
                    template=template,
                    container_metadata=container_metadata,
                    get_cover=get_cover,
                    ctx=audio_ctx,
                )
                return [v_art, *audio_arts], audio_err

        skipped = self._check_skip_fast_path(
            entry.variables, template, container_metadata, get_cover, ctx
        )
        if skipped is not None:
            return skipped

        return self._download_entry_streams(
            entry,
            template=template,
            container_metadata=container_metadata,
            get_cover=get_cover,
            ctx=ctx,
        )

    def _pull_stream(
        self,
        http: BiliHttpClient,
        urls: tuple[str, ...],
        dest: Path,
        *,
        referer: str,
        label: str,
        ctx: _EntryRunContext,
    ) -> stream.StreamDownloadResult:
        return stream.download_stream(
            http,
            urls,
            dest,
            referer=referer,
            timeout=self.config.network.timeout,
            label=label,
            task_id=ctx.task_id,
            on_event=ctx.on_event,
            cancel=ctx.cancel,
        )

    def _download_native_dash(
        self,
        *,
        bvid: str,
        cid: int,
        url: str,
        variables: dict[str, str | int],
        http: BiliHttpClient,
        wbi: WbiSigner,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        emit_event(ctx.on_event, StageEvent(task_id=ctx.task_id, stage="downloading", detail=url))
        play_info = playurl.fetch_play_info(wbi, bvid=bvid, cid=cid)
        plan = playurl.select_play_plan(play_info, ctx.request)
        referer = f"https://www.bilibili.com/video/{bvid}"

        stage_root = ctx.audio_dir if ctx.request.mode == MediaMode.AUDIO else ctx.output_dir
        with staging_dir(stage_root, on_warning=ctx.add_warning) as stage:
            if plan.single_file_urls:
                staged_file = stage / f"download.{plan.single_file_ext}"
                self._pull_stream(
                    http, plan.single_file_urls, staged_file, referer=referer, label="媒体", ctx=ctx
                )
                return self._finish_video(
                    staged_file,
                    plan.single_file_ext,
                    template,
                    variables,
                    container_metadata,
                    get_cover(),
                    ctx,
                )

            if ctx.request.mode == MediaMode.AUDIO:
                if plan.audio is None:
                    raise playurl.NativeFallbackRequired("DASH 响应中未找到可用音轨")
                staged_audio = stage / "audio.m4a"
                self._pull_stream(
                    http, plan.audio.urls, staged_audio, referer=referer, label="音频流", ctx=ctx
                )
                return self._finish_audio_only(
                    staged_audio, "m4a", template, variables, container_metadata, get_cover(), ctx
                )

            if plan.video is None or ctx.ffmpeg_bin is None:
                raise playurl.NativeFallbackRequired("DASH 响应中未找到可用视频轨")
            staged_video_raw = stage / "video.m4s"
            self._pull_stream(
                http, plan.video.urls, staged_video_raw, referer=referer, label="视频流", ctx=ctx
            )
            staged_audio_raw: Optional[Path] = None
            if plan.audio is not None:
                staged_audio_raw = stage / "audio.m4s"
                self._pull_stream(
                    http,
                    plan.audio.urls,
                    staged_audio_raw,
                    referer=referer,
                    label="音频流",
                    ctx=ctx,
                )

            return self._mux_and_publish_native(
                staged_video_raw,
                staged_audio_raw,
                ffmpeg_bin=ctx.ffmpeg_bin,
                stage=stage,
                template=template,
                variables=variables,
                container_metadata=container_metadata,
                cover_path=get_cover(),
                ctx=ctx,
            )

    def _mux_and_publish_native(
        self,
        video_raw: Path,
        audio_raw: Optional[Path],
        *,
        ffmpeg_bin: str,
        stage: Path,
        template: str,
        variables: dict[str, str | int],
        container_metadata: Optional[ff.ContainerMetadata],
        cover_path: Optional[Path],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        emit_event(
            ctx.on_event,
            StageEvent(task_id=ctx.task_id, stage="merging", detail="mux_dash_streams"),
        )
        staged_mp4 = stage / "muxed.mp4"
        _run_with_cover_fallback(
            ff.mux_dash_streams,
            video_raw,
            audio_raw,
            staged_mp4,
            ffmpeg_bin,
            metadata=container_metadata,
            cover_path=cover_path,
            label="视频",
            add_warning=ctx.add_warning,
        )

        video_dest = render_output_path(
            ctx.output_dir, template, variables, extension="mp4", fallback_stem="video"
        )
        emit_event(
            ctx.on_event,
            StageEvent(task_id=ctx.task_id, stage="publishing", detail=video_dest.name),
        )
        published_video, skipped_video = atomic_publish(
            staged_mp4, video_dest, ctx.request.conflict, cancel=ctx.cancel
        )
        v_art = Artifact(ArtifactKind.VIDEO, published_video, skipped=skipped_video)
        artifacts = [v_art]
        emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=v_art))

        partial_error: Optional[BiliError] = None
        if ctx.request.mode == MediaMode.ALL and audio_raw is not None:
            audio_dest = render_output_path(
                ctx.audio_dir, template, variables, extension="m4a", fallback_stem="audio"
            )
            a_art, a_err = self._publish_audio_from_source(
                audio_raw,
                audio_dest,
                container_metadata,
                cover_path,
                ctx,
                is_raw_audio=True,
            )
            if a_art is not None:
                artifacts.append(a_art)
            if a_err is not None:
                partial_error = a_err
        return artifacts, partial_error

    def _download_via_ytdlp(
        self,
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        stage_root = ctx.audio_dir if ctx.request.mode == MediaMode.AUDIO else ctx.output_dir
        with staging_dir(stage_root, on_warning=ctx.add_warning) as stage:
            staged = ytdlp_adapter.download_to_staging(
                entry.url,
                staging_path=stage,
                mode=ctx.request.mode,
                format_selector=ctx.format_selector,
                credential=ctx.credential,
                proxy=self.proxy,
                timeout=self.config.network.timeout,
                ffmpeg_bin=ctx.ffmpeg_bin,
                task_id=ctx.task_id,
                on_event=ctx.on_event,
                cancel=ctx.cancel,
            )
            for warn in staged.warnings:
                ctx.add_warning(warn.code, warn.message)

            eff_vars: dict[str, str | int] = (
                dict(entry.variables)
                if entry.variables is not None
                else {"title": staged.title, "bvid": staged.bvid or "", "part": 1}
            )
            eff_template = (
                template
                if entry.variables is not None or ctx.request.filename_template
                else ("{title} [{bvid}]" if staged.bvid else "{title}")
            )

            cover_path = get_cover()
            if ctx.request.mode == MediaMode.AUDIO:
                return self._finish_audio_only(
                    staged.filepath,
                    staged.ext,
                    eff_template,
                    eff_vars,
                    container_metadata,
                    cover_path,
                    ctx,
                )
            return self._finish_video(
                staged.filepath,
                staged.ext,
                eff_template,
                eff_vars,
                container_metadata,
                cover_path,
                ctx,
            )

    def _finish_audio_only(
        self,
        staged_file: Path,
        ext: str,
        template: str,
        variables: dict[str, str | int],
        container_metadata: Optional[ff.ContainerMetadata],
        cover_path: Optional[Path],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        partial_error: Optional[BiliError] = None
        output_ext = ext
        if ext.lower() in _MP4_AUDIO_EXTS:
            if ctx.ffmpeg_bin is not None:
                emit_event(
                    ctx.on_event,
                    StageEvent(task_id=ctx.task_id, stage="postprocessing", detail="repair_audio"),
                )
                try:
                    _run_with_cover_fallback(
                        ff.repair_audio_container,
                        staged_file,
                        ctx.ffmpeg_bin,
                        metadata=container_metadata,
                        cover_path=cover_path,
                        label="音频",
                        add_warning=ctx.add_warning,
                    )
                    output_ext = "m4a"
                except PostProcessError as exc:
                    ctx.add_warning("audio_repair_failed", exc.message)
                    partial_error = exc
            else:
                ctx.add_warning("ffmpeg_unavailable", "ffmpeg 不可用，跳过音频容器整理")

        dest = render_output_path(
            ctx.audio_dir, template, variables, extension=output_ext, fallback_stem="audio"
        )
        emit_event(
            ctx.on_event, StageEvent(task_id=ctx.task_id, stage="publishing", detail=dest.name)
        )
        published, skipped = atomic_publish(
            staged_file, dest, ctx.request.conflict, cancel=ctx.cancel
        )
        art = Artifact(ArtifactKind.AUDIO, published, skipped=skipped)
        emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=art))
        return [art], partial_error

    def _finish_video(
        self,
        staged_file: Path,
        ext: str,
        template: str,
        variables: dict[str, str | int],
        container_metadata: Optional[ff.ContainerMetadata],
        cover_path: Optional[Path],
        ctx: _EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        artifacts: list[Artifact] = []
        partial_error: Optional[BiliError] = None
        flac_repair_failed = False

        if ctx.ffmpeg_bin is not None:
            emit_event(
                ctx.on_event,
                StageEvent(task_id=ctx.task_id, stage="postprocessing", detail="check_flac"),
            )
            repaired_flac = False
            try:
                repaired_flac = _run_with_cover_fallback(
                    ff.repair_flac_video_container,
                    staged_file,
                    ctx.ffmpeg_bin,
                    metadata=container_metadata,
                    cover_path=cover_path,
                    label="视频",
                    add_warning=ctx.add_warning,
                )
            except PostProcessError as exc:
                ctx.add_warning("flac_video_repair_failed", exc.message)
                partial_error = exc
                flac_repair_failed = True

            has_meta = container_metadata is not None and not container_metadata.is_empty()
            if (
                not repaired_flac
                and not flac_repair_failed
                and (has_meta or cover_path is not None)
                and ext.lower() == "mp4"
            ):
                emit_event(
                    ctx.on_event,
                    StageEvent(
                        task_id=ctx.task_id, stage="postprocessing", detail="embed_metadata"
                    ),
                )
                try:
                    _run_with_cover_fallback(
                        ff.embed_media_metadata,
                        staged_file,
                        ctx.ffmpeg_bin,
                        container_metadata if has_meta else None,
                        metadata=None,
                        cover_path=cover_path,
                        label="视频",
                        add_warning=ctx.add_warning,
                    )
                except PostProcessError as exc:
                    ctx.add_warning("metadata_embed_failed", exc.message)
                    if partial_error is None:
                        partial_error = exc

        video_dest = render_output_path(
            ctx.output_dir, template, variables, extension=ext, fallback_stem="video"
        )
        emit_event(
            ctx.on_event,
            StageEvent(task_id=ctx.task_id, stage="publishing", detail=video_dest.name),
        )
        published_video, skipped_video = atomic_publish(
            staged_file, video_dest, ctx.request.conflict, cancel=ctx.cancel
        )
        v_art = Artifact(ArtifactKind.VIDEO, published_video, skipped=skipped_video)
        artifacts.append(v_art)
        emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=v_art))

        if ctx.request.mode == MediaMode.ALL and not flac_repair_failed:
            audio_dest = render_output_path(
                ctx.audio_dir, template, variables, extension="m4a", fallback_stem="audio"
            )
            extracted, extract_err = self._publish_audio_from_source(
                published_video, audio_dest, container_metadata, cover_path, ctx, is_raw_audio=False
            )
            if extracted is not None:
                artifacts.append(extracted)
            if extract_err is not None and partial_error is None:
                partial_error = extract_err

        return artifacts, partial_error

    def _publish_audio_from_source(
        self,
        source_media: Path,
        audio_dest: Path,
        container_metadata: Optional[ff.ContainerMetadata],
        cover_path: Optional[Path],
        ctx: _EntryRunContext,
        *,
        is_raw_audio: bool,
    ) -> tuple[Optional[Artifact], Optional[BiliError]]:
        if ctx.ffmpeg_bin is None:
            ctx.add_warning("ffmpeg_unavailable", "ffmpeg 不可用，跳过独立音频提取")
            return None, DependencyMissingError("ffmpeg 不可用，无法提取独立音频")
        if not is_raw_audio and isobmff.has_audio_track(source_media) is False:
            ctx.add_warning("no_audio_track", "源视频不含音轨，已跳过独立音频提取")
            return None, None
        resolved_audio, skip_audio = resolve_destination(audio_dest, ctx.request.conflict)
        if skip_audio:
            a_art = Artifact(ArtifactKind.AUDIO, resolved_audio, skipped=True)
            emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=a_art))
            return a_art, None

        detail = "repair_audio" if is_raw_audio else "extract_audio"
        emit_event(
            ctx.on_event, StageEvent(task_id=ctx.task_id, stage="postprocessing", detail=detail)
        )
        try:
            with staging_dir(ctx.audio_dir, on_warning=ctx.add_warning) as audio_stage:
                staged_audio = audio_stage / "audio.m4a"
                if is_raw_audio:
                    _run_with_cover_fallback(
                        ff.repair_audio_container,
                        source_media,
                        ctx.ffmpeg_bin,
                        dest=staged_audio,
                        metadata=container_metadata,
                        cover_path=cover_path,
                        label="音频",
                        add_warning=ctx.add_warning,
                    )
                else:
                    _run_with_cover_fallback(
                        ff.extract_audio_single_pass,
                        source_media,
                        staged_audio,
                        ctx.ffmpeg_bin,
                        metadata=container_metadata,
                        cover_path=cover_path,
                        label="音频",
                        add_warning=ctx.add_warning,
                    )
                published_audio, skipped_audio = atomic_publish(
                    staged_audio, audio_dest, ctx.request.conflict, cancel=ctx.cancel
                )
            a_art = Artifact(ArtifactKind.AUDIO, published_audio, skipped=skipped_audio)
            emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=a_art))
            return a_art, None
        except (PostProcessError, MediaError) as exc:
            ctx.add_warning("audio_extract_failed", exc.message)
            return None, exc
