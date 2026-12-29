"""Single source of truth for assembling typed SDK requests from ``AppConfig``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import AppConfig
from .errors import ConfigError, ErrorCode
from .models import (
    DEFAULT_COMMENT_LIMIT,
    DEFAULT_REPLY_LIMIT,
    AudioCodecPreference,
    CommentDepth,
    CommentFields,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    CoverRequest,
    DigestFormat,
    DigestRequest,
    MediaMode,
    MediaRequest,
    QualityPreference,
    SearchRequest,
    SearchSort,
    SearchType,
    SubtitleRequest,
    TaskRequest,
    VideoCodecPreference,
)


@dataclass(frozen=True)
class RequestDefaults:
    """Assemble typed SDK request dataclasses using ``AppConfig`` as the single source of defaults."""

    config: AppConfig

    def _template(self, override: Optional[str]) -> Optional[str]:
        return override if override is not None else self.config.download.filename_template

    def _conflict(self, override: Optional[ConflictPolicy]) -> ConflictPolicy:
        return override if override is not None else self.config.download.conflict

    def _languages(self, override: Optional[Sequence[str]]) -> tuple[str, ...]:
        if override:
            return tuple(override)
        return self.config.subtitles.languages

    def media(
        self,
        *,
        mode: Optional[MediaMode] = None,
        output_dir: Optional[Path] = None,
        audio_dir: Optional[Path] = None,
        conflict: Optional[ConflictPolicy] = None,
        quality: Optional[QualityPreference] = None,
        vcodec: Optional[VideoCodecPreference] = None,
        acodec: Optional[AudioCodecPreference] = None,
        format_override: Optional[str] = None,
        filename_template: Optional[str] = None,
        parts: Optional[str] = None,
        embed_metadata: bool = True,
        subdir: Optional[str] = None,
    ) -> MediaRequest:
        dl = self.config.download
        return MediaRequest(
            mode=mode if mode is not None else dl.mode,
            output_dir=output_dir,
            audio_dir=audio_dir,
            conflict=self._conflict(conflict),
            quality=quality if quality is not None else dl.quality,
            vcodec=vcodec if vcodec is not None else dl.vcodec,
            acodec=acodec if acodec is not None else dl.acodec,
            format_override=format_override,
            filename_template=self._template(filename_template),
            parts=parts,
            embed_metadata=embed_metadata,
            subdir=subdir,
        )

    def subtitle(
        self,
        *,
        output_dir: Optional[Path] = None,
        languages: Optional[Sequence[str]] = None,
        all_tracks: bool = False,
        conflict: Optional[ConflictPolicy] = None,
        filename_template: Optional[str] = None,
        parts: Optional[str] = None,
        subdir: Optional[str] = None,
    ) -> SubtitleRequest:
        return SubtitleRequest(
            output_dir=output_dir,
            languages=self._languages(languages),
            all_tracks=all_tracks,
            conflict=self._conflict(conflict),
            filename_template=self._template(filename_template),
            parts=parts,
            subdir=subdir,
        )

    def subtitle_from_media(self, request: MediaRequest) -> SubtitleRequest:
        """Convert a ``MediaMode.SUBTITLE`` request into a typed ``SubtitleRequest``."""
        return self.subtitle(
            output_dir=request.output_dir,
            conflict=request.conflict,
            filename_template=request.filename_template,
            parts=request.parts,
            subdir=request.subdir,
        )

    def cover(
        self,
        *,
        output_dir: Optional[Path] = None,
        conflict: Optional[ConflictPolicy] = None,
        filename_template: Optional[str] = None,
        subdir: Optional[str] = None,
    ) -> CoverRequest:
        return CoverRequest(
            output_dir=output_dir,
            conflict=self._conflict(conflict),
            filename_template=self._template(filename_template),
            subdir=subdir,
        )

    def comments(
        self,
        *,
        output_dir: Optional[Path] = None,
        root_id: Optional[str] = None,
        sort: Optional[CommentSort] = None,
        limit: Optional[int] = DEFAULT_COMMENT_LIMIT,
        fields: Optional[CommentFields] = None,
        conflict: Optional[ConflictPolicy] = None,
        filename_template: Optional[str] = None,
        with_replies: bool = False,
        reply_limit: Optional[int] = DEFAULT_REPLY_LIMIT,
        subdir: Optional[str] = None,
    ) -> CommentRequest:
        cmts = self.config.comments
        return CommentRequest(
            output_dir=output_dir,
            root_id=root_id,
            sort=sort if sort is not None else cmts.sort,
            limit=limit,
            fields=fields if fields is not None else cmts.fields,
            conflict=self._conflict(conflict),
            filename_template=self._template(filename_template),
            with_replies=with_replies,
            reply_limit=reply_limit,
            subdir=subdir,
        )

    def digest(
        self,
        *,
        output_dir: Optional[Path] = None,
        output_format: DigestFormat = DigestFormat.MD,
        comment_depth: CommentDepth = CommentDepth.STANDARD,
        comment_sort: CommentSort = CommentSort.HOT,
        comment_limit: Optional[int] = None,
        languages: Optional[Sequence[str]] = None,
        all_subtitle_tracks: bool = False,
        parts: Optional[str] = None,
        conflict: Optional[ConflictPolicy] = None,
        filename_template: Optional[str] = None,
        subdir: Optional[str] = None,
    ) -> DigestRequest:
        return DigestRequest(
            output_dir=output_dir,
            output_format=output_format,
            comment_depth=comment_depth,
            comment_sort=comment_sort,
            comment_limit=comment_limit,
            languages=self._languages(languages),
            all_subtitle_tracks=all_subtitle_tracks,
            parts=parts,
            conflict=self._conflict(conflict),
            filename_template=self._template(filename_template),
            subdir=subdir,
        )

    def search(
        self,
        *,
        scope: Optional[str] = None,
        keyword: str = "",
        search_type: Optional[SearchType] = None,
        sort: SearchSort = SearchSort.DEFAULT,
        max_items: Optional[int] = None,
        output_dir: Optional[Path] = None,
        output_file: Optional[Path] = None,
        conflict: Optional[ConflictPolicy] = None,
    ) -> SearchRequest:
        return SearchRequest(
            scope=scope,
            keyword=keyword,
            search_type=search_type,
            sort=sort,
            max_items=max_items,
            output_dir=output_dir,
            output_file=output_file,
            conflict=self._conflict(conflict),
        )

    def for_action(
        self,
        action: str,
        *,
        mode: Optional[MediaMode] = None,
        output_dir: Optional[Path] = None,
        audio_dir: Optional[Path] = None,
        conflict: Optional[ConflictPolicy] = None,
        quality: Optional[QualityPreference] = None,
        parts: Optional[str] = None,
        embed_metadata: bool = True,
        all_tracks: bool = False,
        digest_format: DigestFormat = DigestFormat.MD,
        comment_depth: CommentDepth = CommentDepth.STANDARD,
        comment_sort: CommentSort = CommentSort.HOT,
        sort: Optional[CommentSort] = None,
        limit: Optional[int] = DEFAULT_COMMENT_LIMIT,
        fields: Optional[CommentFields] = None,
        with_replies: bool = False,
        reply_limit: Optional[int] = DEFAULT_REPLY_LIMIT,
        subdir: Optional[str] = None,
    ) -> TaskRequest:
        """Build a typed request for a named frontend action (media/video/audio/all/subtitle/cover/digest/comments)."""
        if action in {"video", "audio", "all"}:
            return self.media(
                mode=MediaMode(action),
                output_dir=output_dir,
                audio_dir=audio_dir,
                conflict=conflict,
                quality=quality,
                parts=parts,
                embed_metadata=embed_metadata,
                subdir=subdir,
            )
        if action == "media":
            return self.media(
                mode=mode,
                output_dir=output_dir,
                audio_dir=audio_dir,
                conflict=conflict,
                quality=quality,
                parts=parts,
                embed_metadata=embed_metadata,
                subdir=subdir,
            )
        if action == "subtitle":
            return self.subtitle(
                output_dir=output_dir,
                all_tracks=all_tracks,
                conflict=conflict,
                parts=parts,
                subdir=subdir,
            )
        if action == "cover":
            return self.cover(output_dir=output_dir, conflict=conflict, subdir=subdir)
        if action == "digest":
            return self.digest(
                output_dir=output_dir,
                output_format=digest_format,
                comment_depth=comment_depth,
                comment_sort=comment_sort,
                parts=parts,
                conflict=conflict,
                subdir=subdir,
            )
        if action == "comments":
            return self.comments(
                output_dir=output_dir,
                sort=sort,
                limit=limit,
                fields=fields,
                conflict=conflict,
                with_replies=with_replies,
                reply_limit=reply_limit,
                subdir=subdir,
            )
        raise ConfigError(ErrorCode.CONFIG_INVALID, "不支持的任务类型。")
