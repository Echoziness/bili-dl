"""Media post-processing, lazy cover caching, and atomic artifact publishing."""

from __future__ import annotations

import contextlib
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional, TypeVar

from ..auth.credential import Credential
from ..core.errors import BiliError, DependencyMissingError, MediaError, PostProcessError
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    StageEvent,
    emit_event,
)
from ..core.fs import atomic_publish, render_output_path, resolve_destination, staging_dir
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient
from ..core.models import Artifact, ArtifactKind, MediaMode, MediaRequest
from ..core.wbi import WbiSigner
from ..targets.resolver import PageMeta, VideoMeta
from . import ffmpeg as ff
from . import isobmff

MAX_EMBED_COVER_BYTES = 20 * 1024 * 1024
_MP4_AUDIO_EXTS = frozenset({"m4a", "mp4", "m4s"})
_T = TypeVar("_T")


@dataclass(frozen=True)
class EntryRunContext:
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


@dataclass(frozen=True)
class EntryPublishSpec:
    """Immutable per-entry naming, metadata, and optional cover image used during publishing."""

    template: str
    variables: dict[str, str | int]
    container_metadata: Optional[ff.ContainerMetadata]
    cover_path: Optional[Path]


def run_with_cover_fallback(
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


def build_container_metadata(meta: VideoMeta, page: PageMeta) -> ff.ContainerMetadata:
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


class LazyCoverCache:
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
                cover_url,
                timeout=min(self._timeout, DEFAULT_TIMEOUT),
                max_bytes=MAX_EMBED_COVER_BYTES,
            )
            if not data:
                self._add_warning("cover_embed_skipped", "跳过封面内嵌：封面响应为空")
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

    def __enter__(self) -> LazyCoverCache:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def mux_and_publish_native(
    video_raw: Path,
    audio_raw: Optional[Path],
    *,
    ffmpeg_bin: str,
    stage: Path,
    spec: EntryPublishSpec,
    ctx: EntryRunContext,
) -> tuple[list[Artifact], Optional[BiliError]]:
    emit_event(
        ctx.on_event,
        StageEvent(task_id=ctx.task_id, stage="merging", detail="mux_dash_streams"),
    )
    staged_mp4 = stage / "muxed.mp4"
    run_with_cover_fallback(
        ff.mux_dash_streams,
        video_raw,
        audio_raw,
        staged_mp4,
        ffmpeg_bin,
        metadata=spec.container_metadata,
        cover_path=spec.cover_path,
        label="视频",
        add_warning=ctx.add_warning,
    )

    video_dest = render_output_path(
        ctx.output_dir, spec.template, spec.variables, extension="mp4", fallback_stem="video"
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
            ctx.audio_dir, spec.template, spec.variables, extension="m4a", fallback_stem="audio"
        )
        a_art, a_err = publish_audio_from_source(
            audio_raw, audio_dest, spec, ctx, is_raw_audio=True
        )
        if a_art is not None:
            artifacts.append(a_art)
        if a_err is not None:
            partial_error = a_err
    return artifacts, partial_error


def finish_audio_only(
    staged_file: Path,
    ext: str,
    spec: EntryPublishSpec,
    ctx: EntryRunContext,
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
                run_with_cover_fallback(
                    ff.repair_audio_container,
                    staged_file,
                    ctx.ffmpeg_bin,
                    metadata=spec.container_metadata,
                    cover_path=spec.cover_path,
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
        ctx.audio_dir, spec.template, spec.variables, extension=output_ext, fallback_stem="audio"
    )
    emit_event(ctx.on_event, StageEvent(task_id=ctx.task_id, stage="publishing", detail=dest.name))
    published, skipped = atomic_publish(staged_file, dest, ctx.request.conflict, cancel=ctx.cancel)
    art = Artifact(ArtifactKind.AUDIO, published, skipped=skipped)
    emit_event(ctx.on_event, ArtifactEvent(task_id=ctx.task_id, artifact=art))
    return [art], partial_error


def finish_video(
    staged_file: Path,
    ext: str,
    spec: EntryPublishSpec,
    ctx: EntryRunContext,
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
            repaired_flac = run_with_cover_fallback(
                ff.repair_flac_video_container,
                staged_file,
                ctx.ffmpeg_bin,
                metadata=spec.container_metadata,
                cover_path=spec.cover_path,
                label="视频",
                add_warning=ctx.add_warning,
            )
        except PostProcessError as exc:
            ctx.add_warning("flac_video_repair_failed", exc.message)
            partial_error = exc
            flac_repair_failed = True

        has_meta = spec.container_metadata is not None and not spec.container_metadata.is_empty()
        if (
            not repaired_flac
            and not flac_repair_failed
            and (has_meta or spec.cover_path is not None)
            and ext.lower() == "mp4"
        ):
            emit_event(
                ctx.on_event,
                StageEvent(task_id=ctx.task_id, stage="postprocessing", detail="embed_metadata"),
            )
            try:
                run_with_cover_fallback(
                    ff.embed_media_metadata,
                    staged_file,
                    ctx.ffmpeg_bin,
                    metadata=spec.container_metadata if has_meta else None,
                    cover_path=spec.cover_path,
                    label="视频",
                    add_warning=ctx.add_warning,
                )
            except PostProcessError as exc:
                ctx.add_warning("metadata_embed_failed", exc.message)
                if partial_error is None:
                    partial_error = exc

    video_dest = render_output_path(
        ctx.output_dir, spec.template, spec.variables, extension=ext, fallback_stem="video"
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
            ctx.audio_dir, spec.template, spec.variables, extension="m4a", fallback_stem="audio"
        )
        extracted, extract_err = publish_audio_from_source(
            published_video, audio_dest, spec, ctx, is_raw_audio=False
        )
        if extracted is not None:
            artifacts.append(extracted)
        if extract_err is not None and partial_error is None:
            partial_error = extract_err

    return artifacts, partial_error


def publish_audio_from_source(
    source_media: Path,
    audio_dest: Path,
    spec: EntryPublishSpec,
    ctx: EntryRunContext,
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
    emit_event(ctx.on_event, StageEvent(task_id=ctx.task_id, stage="postprocessing", detail=detail))
    try:
        with staging_dir(ctx.audio_dir, on_warning=ctx.add_warning) as audio_stage:
            staged_audio = audio_stage / "audio.m4a"
            if is_raw_audio:
                run_with_cover_fallback(
                    ff.repair_audio_container,
                    source_media,
                    ctx.ffmpeg_bin,
                    dest=staged_audio,
                    metadata=spec.container_metadata,
                    cover_path=spec.cover_path,
                    label="音频",
                    add_warning=ctx.add_warning,
                )
            else:
                run_with_cover_fallback(
                    ff.extract_audio_single_pass,
                    source_media,
                    staged_audio,
                    ctx.ffmpeg_bin,
                    metadata=spec.container_metadata,
                    cover_path=spec.cover_path,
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
