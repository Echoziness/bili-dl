"""Unified Bilibili target and video-metadata resolution."""

from __future__ import annotations

from .lists import (
    ClassifiedInput,
    ParsedListReference,
    classify_input,
    parse_list_reference,
    parse_user_input,
    resolve_list_reference,
    validate_list_target,
)
from .resolver import (
    VIDEO_INFO_API,
    PageMeta,
    ParsedReference,
    PartSelector,
    TargetKind,
    VideoMeta,
    VideoStats,
    extract_reference_text,
    is_short_link,
    is_valid_bvid,
    parse_batch_text,
    parse_reference,
    read_batch_file,
    resolve_target,
    resolve_video_meta,
    validate_video_target,
)

__all__ = [
    "VIDEO_INFO_API",
    "ClassifiedInput",
    "PageMeta",
    "ParsedListReference",
    "ParsedReference",
    "PartSelector",
    "TargetKind",
    "VideoMeta",
    "VideoStats",
    "classify_input",
    "extract_reference_text",
    "is_short_link",
    "is_valid_bvid",
    "parse_batch_text",
    "parse_list_reference",
    "parse_reference",
    "parse_user_input",
    "read_batch_file",
    "resolve_list_reference",
    "resolve_target",
    "resolve_video_meta",
    "validate_list_target",
    "validate_video_target",
]
