"""Native Bilibili UGC WBI playurl fetching and DASH/progressive stream selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from ..core.http import BiliHttpClient, unwrap_api_data
from ..core.models import (
    AudioCodecPreference,
    MediaMode,
    MediaRequest,
    QualityPreference,
    VideoCodecPreference,
)
from ..core.wbi import WbiSigner
from .cdn import rank_stream_urls

PLAYURL_API = "https://api.bilibili.com/x/player/wbi/playurl"
# Bitmask: 16 DASH | 64 HDR | 128 4K | 256 Dolby Audio | 512 Dolby Vision | 1024 8K | 2048 AV1
_DASH_FNVAL = 4048
_HEIGHT_CAPS: dict[QualityPreference, int] = {
    QualityPreference.UHD_4K: 2160,
    QualityPreference.FHD_1080: 1080,
    QualityPreference.HD_720: 720,
}


class NativeFallbackRequired(Exception):
    """Signal that playurl lacks a directly supported DASH/single-file layout."""


@dataclass(frozen=True)
class DashStream:
    """Normalized Bilibili DASH track with CDN-ranked candidate URLs."""

    stream_id: int
    urls: tuple[str, ...]
    codecs: str = ""
    codecid: int = 0
    bandwidth: int = 0
    width: int = 0
    height: int = 0
    is_flac: bool = False
    is_dolby: bool = False


@dataclass(frozen=True)
class PlayPlan:
    """Selected native stream plan ready for direct HTTP streaming and single-pass muxing."""

    video: Optional[DashStream] = None
    audio: Optional[DashStream] = None
    single_file_urls: tuple[str, ...] = ()
    single_file_ext: str = "mp4"


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return default


def _extract_urls(entry: dict[str, Any]) -> tuple[str, ...]:
    base = entry.get("baseUrl") or entry.get("base_url") or entry.get("url")
    base_url = base if isinstance(base, str) else ""
    backups: list[str] = []
    for key in ("backupUrl", "backup_url"):
        raw = entry.get(key)
        if isinstance(raw, list):
            backups.extend(u for u in raw if isinstance(u, str))
    return rank_stream_urls(base_url, backups)


def _parse_stream(
    raw: Any, *, is_flac: bool = False, is_dolby: bool = False
) -> Optional[DashStream]:
    if not isinstance(raw, dict):
        return None
    urls = _extract_urls(raw)
    if not urls:
        return None
    codecs = str(raw.get("codecs") or "")
    lower_codecs = codecs.lower()
    stream_id = _as_int(raw.get("id"))
    return DashStream(
        stream_id=stream_id,
        urls=urls,
        codecs=codecs,
        codecid=_as_int(raw.get("codecid")),
        bandwidth=_as_int(raw.get("bandwidth")),
        width=_as_int(raw.get("width")),
        height=_as_int(raw.get("height")),
        is_flac=is_flac or stream_id == 30251 or "flac" in lower_codecs,
        is_dolby=is_dolby or stream_id == 30250 or "ec-3" in lower_codecs,
    )


def _collect_audio_streams(dash: dict[str, Any]) -> list[DashStream]:
    streams: list[DashStream] = []
    raw_audio = dash.get("audio")
    if isinstance(raw_audio, list):
        for item in raw_audio:
            if parsed := _parse_stream(item):
                streams.append(parsed)

    dolby = dash.get("dolby")
    if isinstance(dolby, dict) and isinstance(dolby.get("audio"), list):
        for item in dolby["audio"]:
            if parsed := _parse_stream(item, is_dolby=True):
                streams.append(parsed)

    flac = dash.get("flac")
    if isinstance(flac, dict):
        if parsed := _parse_stream(flac.get("audio"), is_flac=True):
            streams.append(parsed)
    return streams


def _matches_vcodec(stream: DashStream, pref: VideoCodecPreference) -> bool:
    lower = stream.codecs.lower()
    if pref == VideoCodecPreference.AVC:
        return stream.codecid == 7 or lower.startswith("avc")
    if pref == VideoCodecPreference.HEVC:
        return stream.codecid == 12 or lower.startswith(("hev", "hvc"))
    if pref == VideoCodecPreference.AV1:
        return stream.codecid == 13 or lower.startswith("av01")
    return True


def _matches_acodec(stream: DashStream, pref: AudioCodecPreference) -> bool:
    lower = stream.codecs.lower()
    if pref == AudioCodecPreference.FLAC:
        return stream.is_flac
    if pref == AudioCodecPreference.AAC:
        return not stream.is_flac and not stream.is_dolby and ("mp4a" in lower or not lower)
    return True


def _select_video(
    videos: list[DashStream],
    quality: QualityPreference,
    vcodec: VideoCodecPreference,
) -> Optional[DashStream]:
    if not videos:
        return None
    pool = videos
    cap = _HEIGHT_CAPS.get(quality)
    if cap is not None:
        capped = [s for s in pool if s.height <= cap]
        pool = capped if capped else [min(pool, key=lambda s: (s.height, s.stream_id))]

    if vcodec != VideoCodecPreference.ANY:
        matched = [s for s in pool if _matches_vcodec(s, vcodec)]
        if matched:
            pool = matched
    return max(pool, key=lambda s: (s.height, s.stream_id, s.bandwidth))


def _select_audio(
    audios: list[DashStream],
    acodec: AudioCodecPreference,
) -> Optional[DashStream]:
    if not audios:
        return None
    pool = audios
    if acodec != AudioCodecPreference.ANY:
        matched = [s for s in pool if _matches_acodec(s, acodec)]
        if matched:
            pool = matched

    def _rank(stream: DashStream) -> tuple[int, int, int]:
        tier = 2 if stream.is_flac else (1 if stream.is_dolby else 0)
        return (tier, stream.bandwidth, stream.stream_id)

    return max(pool, key=_rank)


def fetch_play_info(
    http: BiliHttpClient,
    wbi: WbiSigner,
    *,
    bvid: str,
    cid: int,
) -> dict[str, Any]:
    """Fetch WBI-signed UGC playurl metadata for a resolved ``(bvid, cid)``."""
    signed = wbi.sign(
        {
            "bvid": bvid,
            "cid": cid,
            "qn": 127,
            "fnval": _DASH_FNVAL,
            "fnver": 0,
            "fourk": 1,
        }
    )
    payload = http.get_json(PLAYURL_API, params=signed)
    return unwrap_api_data(payload, stage="获取播放地址")


def select_play_plan(play_info: dict[str, Any], request: MediaRequest) -> PlayPlan:
    """Select video/audio streams from *play_info*, or request compatibility fallback."""
    dash = play_info.get("dash")
    if isinstance(dash, dict):
        raw_videos = dash.get("video")
        videos = [
            parsed
            for item in (raw_videos if isinstance(raw_videos, list) else [])
            if (parsed := _parse_stream(item)) is not None
        ]
        audios = _collect_audio_streams(dash)

        chosen_audio = _select_audio(audios, request.acodec)
        if request.mode == MediaMode.AUDIO:
            if chosen_audio is None:
                raise NativeFallbackRequired("DASH 响应中未找到可用音轨")
            return PlayPlan(audio=chosen_audio)

        chosen_video = _select_video(videos, request.quality, request.vcodec)
        if chosen_video is None:
            raise NativeFallbackRequired("DASH 响应中未找到可用视频轨")
        return PlayPlan(video=chosen_video, audio=chosen_audio)

    durl = play_info.get("durl")
    if isinstance(durl, list) and len(durl) == 1 and isinstance(durl[0], dict):
        urls = _extract_urls(durl[0])
        if urls and request.mode != MediaMode.AUDIO:
            fmt = str(play_info.get("format") or "").lower()
            ext = "mp4" if "mp4" in fmt or not fmt else "flv"
            if ext == "mp4":
                return PlayPlan(single_file_urls=urls, single_file_ext=ext)
    raise NativeFallbackRequired("该视频未返回标准 DASH 流")
