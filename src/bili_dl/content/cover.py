"""Independent video cover download service using cookie-less CDN fetches and atomic publish."""

from __future__ import annotations

import urllib.parse
import uuid
from typing import Optional

from ..core.config import AppConfig
from ..core.errors import BiliError, CancelledError, ContentError, ErrorCode
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    StageEvent,
    WarningEvent,
    emit_event,
)
from ..core.fs import (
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
    ConflictPolicy,
    CoverRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..targets.resolver import resolve_video_meta

_MAX_COVER_BYTES = 20 * 1024 * 1024

_EXT_FROM_URL: dict[str, str] = {
    ".jpg": "jpg",
    ".jpeg": "jpg",
    ".png": "png",
    ".webp": "webp",
    ".gif": "gif",
}
_EXT_FROM_MIME: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
_KNOWN_COVER_EXTS: tuple[str, ...] = ("jpg", "png", "webp", "gif")


def _infer_ext_from_url(url: str) -> Optional[str]:
    path = urllib.parse.urlsplit(url).path.lower()
    for suffix, ext in _EXT_FROM_URL.items():
        if path.endswith(suffix):
            return ext
    return None


def _infer_ext_from_mime(content_type: str) -> Optional[str]:
    mime = content_type.split(";", 1)[0].strip().lower()
    return _EXT_FROM_MIME.get(mime)


class CoverService:
    """Download a regular Bilibili video's high-resolution cover image atomically."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def download(
        self,
        http: BiliHttpClient,
        target: str,
        request: CoverRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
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
            policy = request.conflict

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target)
            if not meta.cover_url:
                raise ContentError(ErrorCode.VIDEO_META_ERROR, "该视频未返回可用封面地址")

            template = (
                request.filename_template
                or self.config.download.filename_template
                or DEFAULT_SINGLE_TEMPLATE
            )
            variables: dict[str, str | int] = {
                "title": meta.title,
                "bvid": meta.bvid,
                "aid": meta.aid,
                "owner": meta.owner_name,
            }

            url_ext = _infer_ext_from_url(meta.cover_url)
            if policy == ConflictPolicy.SKIP:
                check_exts: list[str] = []
                if url_ext is not None:
                    check_exts.append(url_ext)
                for known_ext in _KNOWN_COVER_EXTS:
                    if known_ext not in check_exts:
                        check_exts.append(known_ext)
                for cand_ext in check_exts:
                    candidate = render_output_path(
                        output_dir, template, variables, extension=cand_ext, fallback_stem="cover"
                    )
                    resolved, should_skip = resolve_destination(candidate, policy)
                    if should_skip:
                        art = Artifact(ArtifactKind.COVER, resolved, skipped=True)
                        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                        return TaskResult(
                            target=target, status=TaskStatus.SKIPPED, artifacts=(art,)
                        )

            if cancel is not None:
                cancel.raise_if_cancelled()

            emit_event(
                on_event,
                StageEvent(task_id=task_id, stage="downloading", detail="cover"),
            )
            payload, content_type = http.public().get_bytes(
                meta.cover_url, timeout=DEFAULT_TIMEOUT, max_bytes=_MAX_COVER_BYTES
            )

            if cancel is not None:
                cancel.raise_if_cancelled()

            if not payload:
                raise ContentError(ErrorCode.DOWNLOAD_FAILED, "下载到的封面图片内容为空")

            ext = _infer_ext_from_mime(content_type) or url_ext or "jpg"
            dest = render_output_path(
                output_dir, template, variables, extension=ext, fallback_stem="cover"
            )
            emit_event(on_event, StageEvent(task_id=task_id, stage="publishing", detail=dest.name))
            with staging_dir(output_dir, on_warning=add_warning) as stage:
                staged_cover = stage / f"cover.{ext}"
                staged_cover.write_bytes(payload)
                published, skipped = atomic_publish(staged_cover, dest, policy, cancel=cancel)

            art = Artifact(
                ArtifactKind.COVER,
                published,
                skipped=skipped,
                metadata={
                    "size_bytes": len(payload),
                    "content_type": content_type.split(";", 1)[0].strip() or f"image/{ext}",
                },
            )
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
            status = TaskStatus.SKIPPED if skipped else TaskStatus.SUCCEEDED
            return TaskResult(
                target=target, status=status, artifacts=(art,), warnings=tuple(warnings)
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
