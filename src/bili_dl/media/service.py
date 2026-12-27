"""High-level MediaService: native UGC DASH pipeline, FFmpeg single-pass mux, and yt-dlp fallback."""

from __future__ import annotations

import contextlib
import functools
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

from ..auth.credential import Credential
from ..core.config import AppConfig
from ..core.errors import BiliError, CancelledError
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
    render_output_path,
    resolve_destination,
    staging_dir,
)
from ..core.http import BiliHttpClient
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
from ..targets.resolver import VideoMeta, resolve_target, resolve_video_meta
from . import ffmpeg as ff
from . import isobmff, playurl, postprocess, stream, ytdlp_adapter
from .postprocess import EntryPublishSpec, EntryRunContext, LazyCoverCache

_ACODEC_FOURCCS: dict[AudioCodecPreference, frozenset[bytes]] = {
    AudioCodecPreference.FLAC: frozenset({b"fLaC"}),
    AudioCodecPreference.AAC: frozenset({b"mp4a"}),
}
_LOCAL_TEST_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _is_local_test_url(target: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(target.strip())
    except ValueError:
        return False
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in _LOCAL_TEST_HOSTS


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


@dataclass(frozen=True)
class _PlannedEntry:
    url: str
    variables: Optional[dict[str, str | int]]
    default_template: str
    bvid: Optional[str] = None
    cid: Optional[int] = None
    container_metadata: Optional[ff.ContainerMetadata] = None
    cover_url: Optional[str] = None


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
        """Download video and/or audio for *target* (single part, multi-P, or direct URL)."""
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
                if active_http is None and not _is_local_test_url(target):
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

                ctx = EntryRunContext(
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
                    LazyCoverCache(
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
        if _is_local_test_url(target) or http is None:
            return [_PlannedEntry(url=target, variables=None, default_template="{title}")]

        ref = resolve_target(http, target)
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
                    container_metadata=postprocess.build_container_metadata(meta, page),
                    cover_url=meta.cover_url,
                )
            )
        return items

    def _try_reuse_existing(
        self,
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: EntryRunContext,
    ) -> Optional[tuple[list[Artifact], Optional[BiliError]]]:
        """Handle existing outputs in one pass under ``ConflictPolicy.SKIP``."""
        policy = ctx.request.conflict
        if entry.variables is None or policy != ConflictPolicy.SKIP:
            return None

        if ctx.request.mode == MediaMode.AUDIO:
            candidate_audio = render_output_path(
                ctx.audio_dir, template, entry.variables, extension="m4a", fallback_stem="audio"
            )
            resolved_a, skip_a = resolve_destination(candidate_audio, policy)
            if skip_a:
                art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
                emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=art))
                return [art], None
            return None

        candidate_video = render_output_path(
            ctx.output_dir, template, entry.variables, extension="mp4", fallback_stem="video"
        )
        resolved_v, skip_v = resolve_destination(candidate_video, policy)
        if not skip_v:
            return None

        v_art = Artifact(ArtifactKind.VIDEO, resolved_v, skipped=True)
        emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=v_art))
        if ctx.request.mode == MediaMode.VIDEO:
            return [v_art], None

        candidate_audio = render_output_path(
            ctx.audio_dir, template, entry.variables, extension="m4a", fallback_stem="audio"
        )
        resolved_a, skip_a = resolve_destination(candidate_audio, policy)
        if skip_a:
            a_art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
            emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=a_art))
            return [v_art, a_art], None

        if ctx.cancel is not None:
            ctx.cancel.raise_if_cancelled()
        if not _acodec_matches_local_video(resolved_v, ctx.request.acodec):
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

        spec = EntryPublishSpec(template, entry.variables, container_metadata, get_cover())
        extracted, extract_err = postprocess.publish_audio_from_source(
            resolved_v, candidate_audio, spec, ctx, is_raw_audio=False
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
        ctx: EntryRunContext,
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
                    entry,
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
        ctx: EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        reused = self._try_reuse_existing(
            entry,
            template=template,
            container_metadata=container_metadata,
            get_cover=get_cover,
            ctx=ctx,
        )
        if reused is not None:
            return reused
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
        ctx: EntryRunContext,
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
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: EntryRunContext,
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        if (
            entry.bvid is None
            or entry.cid is None
            or entry.variables is None
            or ctx.http is None
            or ctx.wbi is None
        ):
            raise playurl.NativeFallbackRequired("缺少原生 DASH 所需的视频元信息")

        emit_event(
            ctx.on_event, StageEvent(task_id=ctx.task_id, stage="downloading", detail=entry.url)
        )
        play_info = playurl.fetch_play_info(ctx.wbi, bvid=entry.bvid, cid=entry.cid)
        plan = playurl.select_play_plan(play_info, ctx.request)
        referer = f"https://www.bilibili.com/video/{entry.bvid}"

        stage_root = ctx.audio_dir if ctx.request.mode == MediaMode.AUDIO else ctx.output_dir
        with staging_dir(stage_root, on_warning=ctx.add_warning) as stage:
            if plan.single_file_urls:
                staged_file = stage / f"download.{plan.single_file_ext}"
                self._pull_stream(
                    ctx.http,
                    plan.single_file_urls,
                    staged_file,
                    referer=referer,
                    label="媒体",
                    ctx=ctx,
                )
                spec = EntryPublishSpec(template, entry.variables, container_metadata, get_cover())
                return postprocess.finish_video(staged_file, plan.single_file_ext, spec, ctx)

            if ctx.request.mode == MediaMode.AUDIO:
                if plan.audio is None:
                    raise playurl.NativeFallbackRequired("DASH 响应中未找到可用音轨")
                staged_audio = stage / "audio.m4a"
                self._pull_stream(
                    ctx.http,
                    plan.audio.urls,
                    staged_audio,
                    referer=referer,
                    label="音频流",
                    ctx=ctx,
                )
                spec = EntryPublishSpec(template, entry.variables, container_metadata, get_cover())
                return postprocess.finish_audio_only(staged_audio, "m4a", spec, ctx)

            if plan.video is None or ctx.ffmpeg_bin is None:
                raise playurl.NativeFallbackRequired("DASH 响应中未找到可用视频轨")
            staged_video_raw = stage / "video.m4s"
            self._pull_stream(
                ctx.http,
                plan.video.urls,
                staged_video_raw,
                referer=referer,
                label="视频流",
                ctx=ctx,
            )
            staged_audio_raw: Optional[Path] = None
            if plan.audio is not None:
                staged_audio_raw = stage / "audio.m4s"
                self._pull_stream(
                    ctx.http,
                    plan.audio.urls,
                    staged_audio_raw,
                    referer=referer,
                    label="音频流",
                    ctx=ctx,
                )

            spec = EntryPublishSpec(template, entry.variables, container_metadata, get_cover())
            return postprocess.mux_and_publish_native(
                staged_video_raw,
                staged_audio_raw,
                ffmpeg_bin=ctx.ffmpeg_bin,
                stage=stage,
                spec=spec,
                ctx=ctx,
            )

    def _download_via_ytdlp(
        self,
        entry: _PlannedEntry,
        *,
        template: str,
        container_metadata: Optional[ff.ContainerMetadata],
        get_cover: Callable[[], Optional[Path]],
        ctx: EntryRunContext,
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
            spec = EntryPublishSpec(eff_template, eff_vars, container_metadata, get_cover())
            if ctx.request.mode == MediaMode.AUDIO:
                return postprocess.finish_audio_only(staged.filepath, staged.ext, spec, ctx)
            return postprocess.finish_video(staged.filepath, staged.ext, spec, ctx)
