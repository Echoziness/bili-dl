"""Media downloading, ISO BMFF inspection, and lossless FFmpeg post-processing."""

from __future__ import annotations

from .ffmpeg import (
    REPAIR_MIN_SIZE_RATIO,
    ContainerMetadata,
    embed_media_metadata,
    extract_audio_single_pass,
    find_ffmpeg,
    mux_dash_streams,
    prepare_cover_image,
    repair_audio_container,
    repair_flac_video_container,
)
from .isobmff import has_flac_sample_entry, iter_boxes, top_level_boxes
from .playurl import DashStream, NativeFallbackRequired, PlayPlan, fetch_play_info, select_play_plan
from .service import MediaService
from .stream import StreamDownloadResult, download_stream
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
    "DashStream",
    "MediaService",
    "NativeFallbackRequired",
    "PlayPlan",
    "StagedDownload",
    "StreamDownloadResult",
    "build_format_selector",
    "download_stream",
    "download_to_staging",
    "embed_media_metadata",
    "extract_audio_single_pass",
    "fetch_play_info",
    "find_ffmpeg",
    "has_flac_sample_entry",
    "iter_boxes",
    "mux_dash_streams",
    "prepare_cover_image",
    "repair_audio_container",
    "repair_flac_video_container",
    "select_play_plan",
    "top_level_boxes",
    "ytdlp_available",
]
