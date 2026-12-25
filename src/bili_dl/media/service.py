"""High-level MediaService: target resolution, conflict checks, yt-dlp, FFmpeg, atomic publish."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from ..auth.credential import Credential
from ..core.config import AppConfig
from ..core.errors import BiliError, CancelledError, MediaError, PostProcessError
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
from ..core.http import BiliHttpClient
from ..core.models import (
    Artifact,
    ArtifactKind,
    ConflictPolicy,
    MediaMode,
    MediaRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..targets.resolver import TargetKind, VideoMeta, resolve_target, resolve_video_meta
from . import ffmpeg as ff
from . import ytdlp_adapter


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
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Download video and/or audio for *target* (single part, multi-P, bangumi, or direct URL)."""
        task_id = uuid.uuid4().hex[:8]
        warnings: list[WarningInfo] = []

        def add_warning(code: str, message: str) -> None:
            info = WarningInfo(code, message)
            warnings.append(info)
            emit_event(on_event, WarningEvent(task_id=task_id, code=code, message=message))

        try:
            if cancel is not None:
                cancel.raise_if_cancelled()

            output_dir = self.config.resolved_output_dir(request.output_dir)
            audio_dir = self.config.resolved_audio_dir(request.audio_dir)
            insecure = (
                self.config.network.insecure if request.insecure is None else request.insecure
            )
            format_selector = ytdlp_adapter.build_format_selector(request)
            ffmpeg_bin = self.ffmpeg_executable()
            if ffmpeg_bin is None:
                add_warning(
                    "ffmpeg_unavailable",
                    "ffmpeg 不可用，DASH 合并可能失败，将跳过独立音频提取与容器整理",
                )

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            plan = self._resolve_plan(target, request, http=http, credential=credential)

            artifacts: list[Artifact] = []
            partial_error: Optional[BiliError] = None

            for entry_url, variables, default_template in plan:
                if cancel is not None:
                    cancel.raise_if_cancelled()
                template = (
                    request.filename_template
                    or self.config.download.filename_template
                    or default_template
                )
                entry_artifacts, entry_partial = self._download_one(
                    entry_url,
                    variables=variables,
                    template=template,
                    request=request,
                    output_dir=output_dir,
                    audio_dir=audio_dir,
                    format_selector=format_selector,
                    credential=credential,
                    insecure=insecure,
                    ffmpeg_bin=ffmpeg_bin,
                    task_id=task_id,
                    on_event=on_event,
                    cancel=cancel,
                    add_warning=add_warning,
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
                warnings=tuple(warnings),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                target=target,
                status=TaskStatus.FAILED,
                warnings=tuple(warnings),
                error=exc.to_info(),
            )

    def _resolve_plan(
        self,
        target: str,
        request: MediaRequest,
        *,
        http: Optional[BiliHttpClient],
        credential: Optional[Credential],
    ) -> list[tuple[str, Optional[dict[str, str | int]], str]]:
        """Build a list of ``(download_url, template_vars | None, default_template)``."""
        # Allow direct non-Bilibili URLs (e.g. loopback HTTP in integration tests)
        # when no Bilibili reference is matched.
        if target.startswith(("http://127.0.0.1", "http://localhost")):
            return [(target, None, "{title}")]

        owned_http: Optional[BiliHttpClient] = None
        client = http
        if client is None:
            cookies = credential.to_httpx_cookies() if credential is not None else None
            owned_http = BiliHttpClient(
                proxy=self.proxy, timeout=self.config.network.timeout, cookies=cookies
            )
            client = owned_http

        try:
            ref = resolve_target(client, target)
            if ref.kind == TargetKind.BANGUMI:
                return [(ref.canonical_url, None, "{title}")]
            meta: VideoMeta = resolve_video_meta(client, ref.canonical_url, parts=request.parts)
        finally:
            if owned_http is not None:
                owned_http.close()

        items: list[tuple[str, Optional[dict[str, str | int]], str]] = []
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
            items.append((url, variables, default_tpl))
        return items

    def _download_one(
        self,
        url: str,
        *,
        variables: Optional[dict[str, str | int]],
        template: str,
        request: MediaRequest,
        output_dir: Path,
        audio_dir: Path,
        format_selector: str,
        credential: Optional[Credential],
        insecure: bool,
        ffmpeg_bin: Optional[str],
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        policy = request.conflict

        # Fast-path SKIP pre-check when target metadata is already known!
        if variables is not None and policy == ConflictPolicy.SKIP:
            if request.mode == MediaMode.AUDIO:
                candidate_audio = render_output_path(
                    audio_dir, template, variables, extension="m4a", fallback_stem="audio"
                )
                resolved_a, skip_a = resolve_destination(candidate_audio, policy)
                if skip_a:
                    art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
                    emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                    return [art], None
            else:
                candidate_video = render_output_path(
                    output_dir, template, variables, extension="mp4", fallback_stem="video"
                )
                resolved_v, skip_v = resolve_destination(candidate_video, policy)
                if skip_v:
                    if request.mode == MediaMode.VIDEO:
                        art = Artifact(ArtifactKind.VIDEO, resolved_v, skipped=True)
                        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                        return [art], None
                    candidate_audio = render_output_path(
                        audio_dir, template, variables, extension="m4a", fallback_stem="audio"
                    )
                    resolved_a, skip_a = resolve_destination(candidate_audio, policy)
                    v_art = Artifact(ArtifactKind.VIDEO, resolved_v, skipped=True)
                    emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=v_art))
                    if skip_a:
                        a_art = Artifact(ArtifactKind.AUDIO, resolved_a, skipped=True)
                        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=a_art))
                        return [v_art, a_art], None
                    if cancel is not None:
                        cancel.raise_if_cancelled()
                    extracted, extract_err = self._extract_audio_from_video(
                        resolved_v,
                        candidate_audio,
                        audio_dir,
                        policy,
                        ffmpeg_bin,
                        task_id,
                        on_event,
                        add_warning,
                    )
                    artifacts_out = [v_art]
                    if extracted is not None:
                        artifacts_out.append(extracted)
                    return artifacts_out, extract_err

        stage_root = audio_dir if request.mode == MediaMode.AUDIO else output_dir
        with staging_dir(stage_root) as stage:
            staged = ytdlp_adapter.download_to_staging(
                url,
                staging_path=stage,
                mode=request.mode,
                format_selector=format_selector,
                credential=credential,
                proxy=self.proxy,
                insecure=insecure,
                timeout=self.config.network.timeout,
                ffmpeg_bin=ffmpeg_bin,
                task_id=task_id,
                on_event=on_event,
                cancel=cancel,
            )
            for warn in staged.warnings:
                add_warning(warn.code, warn.message)

            eff_vars: dict[str, str | int] = (
                dict(variables)
                if variables is not None
                else {
                    "title": staged.title,
                    "bvid": staged.bvid or "",
                    "part": 1,
                }
            )
            eff_template = (
                template
                if variables is not None or request.filename_template
                else ("{title} [{bvid}]" if staged.bvid else "{title}")
            )

            if request.mode == MediaMode.AUDIO:
                return self._finish_audio_only(
                    staged.filepath,
                    staged.ext,
                    eff_template,
                    eff_vars,
                    audio_dir,
                    policy,
                    ffmpeg_bin,
                    task_id,
                    on_event,
                    add_warning,
                )

            return self._finish_video(
                staged.filepath,
                staged.ext,
                eff_template,
                eff_vars,
                request.mode,
                output_dir,
                audio_dir,
                policy,
                ffmpeg_bin,
                task_id,
                on_event,
                add_warning,
            )

    def _finish_audio_only(
        self,
        staged_file: Path,
        ext: str,
        template: str,
        variables: dict[str, str | int],
        audio_dir: Path,
        policy: ConflictPolicy,
        ffmpeg_bin: Optional[str],
        task_id: str,
        on_event: Optional[EventSink],
        add_warning: Callable[[str, str], None],
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        partial_error: Optional[BiliError] = None
        if ffmpeg_bin is not None:
            emit_event(
                on_event, StageEvent(task_id=task_id, stage="postprocessing", detail="repair_audio")
            )
            try:
                ff.repair_audio_container(staged_file, ffmpeg_bin)
            except PostProcessError as exc:
                add_warning("audio_repair_failed", exc.message)
                partial_error = exc
        else:
            add_warning("ffmpeg_unavailable", "ffmpeg 不可用，跳过音频容器整理")

        dest = render_output_path(
            audio_dir, template, variables, extension=ext, fallback_stem="audio"
        )
        emit_event(on_event, StageEvent(task_id=task_id, stage="publishing", detail=dest.name))
        published, skipped = atomic_publish(staged_file, dest, policy)
        art = Artifact(ArtifactKind.AUDIO, published, skipped=skipped)
        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
        return [art], partial_error

    def _finish_video(
        self,
        staged_file: Path,
        ext: str,
        template: str,
        variables: dict[str, str | int],
        mode: MediaMode,
        output_dir: Path,
        audio_dir: Path,
        policy: ConflictPolicy,
        ffmpeg_bin: Optional[str],
        task_id: str,
        on_event: Optional[EventSink],
        add_warning: Callable[[str, str], None],
    ) -> tuple[list[Artifact], Optional[BiliError]]:
        artifacts: list[Artifact] = []
        partial_error: Optional[BiliError] = None
        flac_repair_failed = False

        if ffmpeg_bin is not None:
            emit_event(
                on_event, StageEvent(task_id=task_id, stage="postprocessing", detail="check_flac")
            )
            try:
                ff.repair_flac_video_container(staged_file, ffmpeg_bin)
            except PostProcessError as exc:
                add_warning("flac_video_repair_failed", exc.message)
                partial_error = exc
                flac_repair_failed = True

        video_dest = render_output_path(
            output_dir, template, variables, extension=ext, fallback_stem="video"
        )
        emit_event(
            on_event, StageEvent(task_id=task_id, stage="publishing", detail=video_dest.name)
        )
        published_video, skipped_video = atomic_publish(staged_file, video_dest, policy)
        v_art = Artifact(ArtifactKind.VIDEO, published_video, skipped=skipped_video)
        artifacts.append(v_art)
        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=v_art))

        if mode == MediaMode.ALL and not flac_repair_failed:
            audio_dest = render_output_path(
                audio_dir, template, variables, extension="m4a", fallback_stem="audio"
            )
            extracted, extract_err = self._extract_audio_from_video(
                published_video,
                audio_dest,
                audio_dir,
                policy,
                ffmpeg_bin,
                task_id,
                on_event,
                add_warning,
            )
            if extracted is not None:
                artifacts.append(extracted)
            if extract_err is not None and partial_error is None:
                partial_error = extract_err

        return artifacts, partial_error

    def _extract_audio_from_video(
        self,
        source_video: Path,
        audio_dest: Path,
        audio_dir: Path,
        policy: ConflictPolicy,
        ffmpeg_bin: Optional[str],
        task_id: str,
        on_event: Optional[EventSink],
        add_warning: Callable[[str, str], None],
    ) -> tuple[Optional[Artifact], Optional[BiliError]]:
        if ffmpeg_bin is None:
            add_warning("ffmpeg_unavailable", "ffmpeg 不可用，跳过独立音频提取")
            return None, None
        resolved_audio, skip_audio = resolve_destination(audio_dest, policy)
        if skip_audio:
            a_art = Artifact(ArtifactKind.AUDIO, resolved_audio, skipped=True)
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=a_art))
            return a_art, None

        emit_event(
            on_event,
            StageEvent(task_id=task_id, stage="postprocessing", detail="extract_audio"),
        )
        try:
            with staging_dir(audio_dir) as audio_stage:
                staged_audio = audio_stage / "extracted.m4a"
                ff.extract_audio_single_pass(source_video, staged_audio, ffmpeg_bin)
                published_audio, skipped_audio = atomic_publish(staged_audio, audio_dest, policy)
            a_art = Artifact(ArtifactKind.AUDIO, published_audio, skipped=skipped_audio)
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=a_art))
            return a_art, None
        except (PostProcessError, MediaError) as exc:
            add_warning("audio_extract_failed", exc.message)
            return None, exc
