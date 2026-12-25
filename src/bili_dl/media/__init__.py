"""Media downloading, ISO BMFF inspection, and lossless FFmpeg post-processing."""

from __future__ import annotations

from .ffmpeg import (
    REPAIR_MIN_SIZE_RATIO,
    ContainerMetadata,
    embed_media_metadata,
    extract_audio_single_pass,
    find_ffmpeg,
    prepare_cover_image,
    repair_audio_container,
    repair_flac_video_container,
)
from .isobmff import has_flac_sample_entry, iter_boxes, top_level_boxes
from .service import MediaService
from .ytdlp_adapter import (
    FMT_AUDIO_DEFAULT,
    FMT_AV_DEFAULT,
    StagedDownload,
    build_format_selector,
    download_to_staging,
    ytdlp_available,
)

__all__ = [
    "FMT_AUDIO_DEFAULT",
    "FMT_AV_DEFAULT",
    "REPAIR_MIN_SIZE_RATIO",
    "ContainerMetadata",
    "MediaService",
    "StagedDownload",
    "build_format_selector",
    "download_to_staging",
    "embed_media_metadata",
    "extract_audio_single_pass",
    "find_ffmpeg",
    "has_flac_sample_entry",
    "iter_boxes",
    "prepare_cover_image",
    "repair_audio_container",
    "repair_flac_video_container",
    "top_level_boxes",
    "ytdlp_available",
]
