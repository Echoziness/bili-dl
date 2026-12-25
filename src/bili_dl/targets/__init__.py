"""Unified Bilibili target and video-metadata resolution."""

from __future__ import annotations

from .resolver import (
    VIDEO_INFO_API,
    PageMeta,
    ParsedReference,
    PartSelector,
    TargetKind,
    VideoMeta,
    VideoStats,
    extract_reference_text,
    parse_reference,
    read_batch_file,
    resolve_target,
    resolve_video_meta,
)

__all__ = [
    "VIDEO_INFO_API",
    "PageMeta",
    "ParsedReference",
    "PartSelector",
    "TargetKind",
    "VideoMeta",
    "VideoStats",
    "extract_reference_text",
    "parse_reference",
    "read_batch_file",
    "resolve_target",
    "resolve_video_meta",
]
