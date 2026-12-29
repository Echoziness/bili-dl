"""Domain requests, artifacts, and structured task result models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Optional

from .errors import ErrorInfo


class StorageBucket(StrEnum):
    """Logical storage root buckets separating media videos, standalone audio, and text docs."""

    VIDEO = "video"
    AUDIO = "audio"
    DOC = "doc"


class MediaMode(StrEnum):
    ALL = "all"
    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"


class ConflictPolicy(StrEnum):
    SKIP = "skip"
    OVERWRITE = "overwrite"
    RENAME = "rename"


class QualityPreference(StrEnum):
    BEST = "best"
    UHD_4K = "4k"
    FHD_1080 = "1080p"
    HD_720 = "720p"


class VideoCodecPreference(StrEnum):
    ANY = "any"
    AVC = "avc"
    HEVC = "hevc"
    AV1 = "av1"


class AudioCodecPreference(StrEnum):
    ANY = "any"
    FLAC = "flac"
    AAC = "aac"


class CommentSort(StrEnum):
    NEWEST = "newest"
    HOT = "hot"


class CommentFields(StrEnum):
    LEAN = "lean"
    FULL = "full"


class CommentDepth(StrEnum):
    """Bounded comment sampling preset for structured AI/script digest."""

    NONE = "none"
    BRIEF = "brief"
    STANDARD = "standard"
    DEEP = "deep"


class DigestFormat(StrEnum):
    """Output format for ``bili-dl digest`` (minimal structured Markdown or standard JSON)."""

    MD = "md"
    JSON = "json"


class ScopeKind(StrEnum):
    """Supported Bilibili query scopes for unified search and container discovery."""

    GLOBAL = "global"
    SPACE = "space"
    COLLECTION = "collection"
    SERIES = "series"
    FAVORITE = "favorite"
    WATCHLATER = "watchlater"


class SearchType(StrEnum):
    """Result item type returned by the unified search engine."""

    VIDEO = "video"
    USER = "user"
    COLLECTION = "collection"


class SearchSort(StrEnum):
    """Cross-scope sort preference mapped to each Bilibili endpoint's native sort key."""

    DEFAULT = "default"
    NEWEST = "newest"
    VIEWS = "views"
    FAVORITES = "favorites"


DEFAULT_COMMENT_LIMIT = 200
DEFAULT_REPLY_LIMIT = 20
DEFAULT_GLOBAL_SEARCH_LIMIT = 20
MAX_GLOBAL_SEARCH_LIMIT = 100
DEFAULT_SCOPE_SEARCH_LIMIT = 100
MAX_SCOPE_SEARCH_LIMIT = 1000


class ArtifactKind(StrEnum):
    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"
    COMMENTS = "comments"
    REPLIES = "replies"
    COVER = "cover"
    DIGEST = "digest"
    MANIFEST = "manifest"


class TaskStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True)
class WarningInfo:
    """Non-fatal diagnostic warning recorded during a task."""

    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class Artifact:
    """One output file produced (or skipped because already present) by a task."""

    kind: ArtifactKind
    path: Path
    skipped: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": str(self.kind),
            "path": str(self.path),
            "skipped": self.skipped,
        }
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        return payload


@dataclass(frozen=True)
class MediaRequest:
    """Parameters for downloading video/audio/subtitle media."""

    mode: MediaMode = MediaMode.ALL
    output_dir: Optional[Path] = None
    audio_dir: Optional[Path] = None
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    quality: QualityPreference = QualityPreference.BEST
    vcodec: VideoCodecPreference = VideoCodecPreference.ANY
    acodec: AudioCodecPreference = AudioCodecPreference.ANY
    format_override: Optional[str] = None
    filename_template: Optional[str] = None
    parts: Optional[str] = None
    embed_metadata: bool = True
    subdir: Optional[str] = None


@dataclass(frozen=True)
class SubtitleRequest:
    """Parameters for fetching one or more subtitle tracks."""

    output_dir: Optional[Path] = None
    languages: tuple[str, ...] = ()
    all_tracks: bool = False
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    filename_template: Optional[str] = None
    parts: Optional[str] = None
    subdir: Optional[str] = None


@dataclass(frozen=True)
class CoverRequest:
    """Parameters for downloading a video's cover image."""

    output_dir: Optional[Path] = None
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    filename_template: Optional[str] = None
    subdir: Optional[str] = None


@dataclass(frozen=True)
class DigestRequest:
    """Parameters for building or exporting a single-file video digest."""

    output_dir: Optional[Path] = None
    output_format: DigestFormat = DigestFormat.MD
    comment_depth: CommentDepth = CommentDepth.STANDARD
    comment_sort: CommentSort = CommentSort.HOT
    comment_limit: Optional[int] = None
    languages: tuple[str, ...] = ()
    all_subtitle_tracks: bool = False
    parts: Optional[str] = None
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    filename_template: Optional[str] = None
    subdir: Optional[str] = None


@dataclass(frozen=True)
class SearchRequest:
    """Parameters for unified Bilibili search and container discovery."""

    scope: Optional[str] = None
    keyword: str = ""
    search_type: Optional[SearchType] = None
    sort: SearchSort = SearchSort.DEFAULT
    max_items: Optional[int] = None
    output_dir: Optional[Path] = None
    output_file: Optional[Path] = None
    conflict: ConflictPolicy = ConflictPolicy.SKIP


@dataclass(frozen=True)
class CommentRequest:
    """Parameters for exporting main comments, complete reply trees, or a single thread."""

    output_dir: Optional[Path] = None
    root_id: Optional[str] = None
    sort: CommentSort = CommentSort.NEWEST
    limit: Optional[int] = DEFAULT_COMMENT_LIMIT
    fields: CommentFields = CommentFields.LEAN
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    filename_template: Optional[str] = None
    with_replies: bool = False
    reply_limit: Optional[int] = DEFAULT_REPLY_LIMIT
    subdir: Optional[str] = None


TaskRequest = MediaRequest | SubtitleRequest | CoverRequest | DigestRequest | CommentRequest


@dataclass(frozen=True)
class TaskResult:
    """Structured outcome for a single target operation."""

    target: str
    status: TaskStatus
    artifacts: tuple[Artifact, ...] = ()
    warnings: tuple[WarningInfo, ...] = ()
    error: Optional[ErrorInfo] = None

    @property
    def ok(self) -> bool:
        return self.status in {TaskStatus.SUCCEEDED, TaskStatus.SKIPPED}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "target": self.target,
            "status": str(self.status),
            "artifacts": [item.to_dict() for item in self.artifacts],
            "warnings": [item.to_dict() for item in self.warnings],
        }
        if self.error is not None:
            payload["error"] = self.error.to_dict()
        return payload


@dataclass(frozen=True)
class BatchResult:
    """Aggregated outcome for a multi-target batch run."""

    items: tuple[TaskResult, ...]

    @property
    def succeeded(self) -> int:
        return sum(1 for item in self.items if item.status == TaskStatus.SUCCEEDED)

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.items if item.status == TaskStatus.SKIPPED)

    @property
    def partial(self) -> int:
        return sum(1 for item in self.items if item.status == TaskStatus.PARTIAL)

    @property
    def failed(self) -> int:
        return sum(1 for item in self.items if item.status == TaskStatus.FAILED)

    @property
    def cancelled(self) -> int:
        return sum(1 for item in self.items if item.status == TaskStatus.CANCELLED)

    @property
    def failed_targets(self) -> tuple[str, ...]:
        return tuple(item.target for item in self.items if not item.ok)

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.items)

    @property
    def status(self) -> TaskStatus:
        """Aggregate outcome status for the entire batch run."""
        if self.cancelled > 0:
            return TaskStatus.CANCELLED
        if self.failed > 0 or self.partial > 0:
            return TaskStatus.PARTIAL if (self.succeeded + self.skipped) > 0 else TaskStatus.FAILED
        if self.succeeded == 0 and self.skipped > 0:
            return TaskStatus.SKIPPED
        return TaskStatus.SUCCEEDED

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": str(self.status),
            "counts": {
                "total": len(self.items),
                "succeeded": self.succeeded,
                "skipped": self.skipped,
                "partial": self.partial,
                "failed": self.failed,
                "cancelled": self.cancelled,
            },
            "items": [item.to_dict() for item in self.items],
        }
