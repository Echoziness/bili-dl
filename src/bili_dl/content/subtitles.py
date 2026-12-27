"""WBI-signed multi-track subtitle listing and UTF-8 BOM + CRLF SRT export."""

from __future__ import annotations

import math
import time
import urllib.parse
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.errors import (
    BiliError,
    CancelledError,
    ContentError,
    ErrorCode,
    SessionExpiredError,
    SubtitleNotFoundError,
)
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
    atomic_write_text,
    render_output_path,
    resolve_destination,
    staging_dir,
)
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient, host_matches_domain, unwrap_api_data
from ..core.models import (
    Artifact,
    ArtifactKind,
    ConflictPolicy,
    SubtitleRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.wbi import WbiSigner
from ..targets.resolver import PageMeta, VideoMeta, resolve_video_meta

PLAYER_INFO_API = "https://api.bilibili.com/x/player/wbi/v2"
_SUBTITLE_HOSTS = ("hdslb.com", "bilibili.com")


@dataclass(frozen=True)
class SubtitleTrack:
    """One available Bilibili subtitle track returned by ``/x/player/wbi/v2``."""

    lan: str
    lan_doc: str
    url: str
    is_ai: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "lan": self.lan,
            "lan_doc": self.lan_doc,
            "is_ai": self.is_ai,
        }


def _validate_subtitle_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨缺少可用地址，请检查登录状态后重试")
    raw = value.strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError as exc:
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨地址格式异常") from exc
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or not any(host_matches_domain(host, domain) for domain in _SUBTITLE_HOSTS)
    ):
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨地址来源异常")
    return str(urllib.parse.urlunsplit(parsed._replace(scheme="https")))


def _format_timestamp(seconds: int | float) -> str:
    milliseconds = int((Decimal(str(seconds)) * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds_int, ms = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds_int:02},{ms:03}"


def parse_subtitle_cues(body: Any) -> list[tuple[float, float, str]]:
    """Validate subtitle cues, skipping blank clearing entries, and return ``(start, end, text)``."""
    if not isinstance(body, list) or not body:
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨内容为空或格式异常")
    cues: list[tuple[float, float, str]] = []
    for index, cue in enumerate(body, 1):
        if not isinstance(cue, dict):
            raise ContentError(ErrorCode.SUBTITLE_ERROR, f"第 {index} 条字幕格式异常")
        start, end, content = cue.get("from"), cue.get("to"), cue.get("content")
        if (
            isinstance(start, bool)
            or not isinstance(start, (int, float))
            or isinstance(end, bool)
            or not isinstance(end, (int, float))
            or not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end < start
            or not isinstance(content, str)
        ):
            raise ContentError(ErrorCode.SUBTITLE_ERROR, f"第 {index} 条字幕的时间戳或正文异常")
        text = "\n".join(line for line in content.splitlines() if line.strip())
        if not text:
            continue
        cues.append((float(start), float(end), text))
    if not cues:
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨内容为空或格式异常")
    return cues


def cues_to_srt(body: Any) -> str:
    """Strictly validate every cue and render timed SRT text."""
    return "".join(
        f"{index}\n{_format_timestamp(start)} --> {_format_timestamp(end)}\n{text}\n\n"
        for index, (start, end, text) in enumerate(parse_subtitle_cues(body), 1)
    )


def fetch_part_tracks(
    signer: WbiSigner,
    aid: int,
    cid: int,
) -> tuple[SubtitleTrack, ...]:
    """Query WBI-signed ``/x/player/wbi/v2`` for all available subtitle tracks."""
    payload = signer.get_signed_json(
        PLAYER_INFO_API,
        {"aid": aid, "cid": cid},
        timeout=DEFAULT_TIMEOUT,
    )
    player = unwrap_api_data(payload, stage="获取字幕列表")
    if player.get("need_login_subtitle"):
        raise SessionExpiredError("此视频字幕需要有效登录，请运行 bili-dl auth login 后重试")
    subtitle = player.get("subtitle")
    raw_tracks = subtitle.get("subtitles") if isinstance(subtitle, dict) else None
    if not isinstance(raw_tracks, list):
        raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕列表格式异常")

    tracks: list[SubtitleTrack] = []
    for item in raw_tracks:
        if not isinstance(item, dict):
            raise ContentError(ErrorCode.SUBTITLE_ERROR, "字幕轨格式异常")
        lan = str(item.get("lan") or "unknown").strip() or "unknown"
        lan_doc = str(item.get("lan_doc") or lan).strip() or lan
        url = _validate_subtitle_url(item.get("subtitle_url"))
        is_ai = lan.lower().startswith("ai-") or bool(item.get("ai_type"))
        tracks.append(SubtitleTrack(lan=lan, lan_doc=lan_doc, url=url, is_ai=is_ai))
    return tuple(tracks)


def select_tracks(
    tracks: Sequence[SubtitleTrack],
    *,
    languages: Sequence[str] = (),
    all_tracks: bool = False,
) -> list[SubtitleTrack]:
    """Select tracks according to user preference (default: first available track)."""
    if not tracks:
        raise SubtitleNotFoundError("当前分 P 没有可提取的字幕")
    if all_tracks:
        return list(tracks)
    if not languages:
        return [tracks[0]]

    chosen: list[SubtitleTrack] = []
    seen_lans: set[str] = set()
    for pref in languages:
        key = pref.strip().lower()
        if not key:
            continue
        match = next(
            (t for t in tracks if t.lan.lower() == key and t.lan not in seen_lans),
            None,
        )
        if match is None:
            match = next(
                (
                    t
                    for t in tracks
                    if (t.lan.lower().startswith(f"{key}-") or t.lan.lower().endswith(f"-{key}"))
                    and t.lan not in seen_lans
                ),
                None,
            )
        if match is not None:
            chosen.append(match)
            seen_lans.add(match.lan)

    if not chosen:
        available = ", ".join(t.lan for t in tracks)
        raise SubtitleNotFoundError(f"未找到匹配语言的字幕轨（可用语言：{available}）")
    return chosen


class SubtitleService:
    """Coordinate subtitle listing, CDN fetching (cookie-less), and atomic SRT output."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def list_tracks(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        target: str,
        *,
        parts: Optional[str] = None,
        meta: Optional[VideoMeta] = None,
        cancel: Optional[CancelToken] = None,
        page_delay: float = 0.0,
    ) -> list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]:
        resolved = meta if meta is not None else resolve_video_meta(http, target, parts=parts)
        results: list[tuple[PageMeta, tuple[SubtitleTrack, ...]]] = []
        for idx, page in enumerate(resolved.selected_parts):
            if cancel is not None:
                cancel.raise_if_cancelled()
            if idx > 0 and page_delay > 0:
                if cancel is not None:
                    if cancel.wait(page_delay):
                        cancel.raise_if_cancelled()
                else:
                    time.sleep(page_delay)
            results.append((page, fetch_part_tracks(signer, resolved.aid, page.cid)))
        return results

    def download(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        target: str,
        request: SubtitleRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        task_id = uuid.uuid4().hex[:8]
        artifacts: list[Artifact] = []
        warnings: list[WarningInfo] = []

        def add_warning(code: str, message: str) -> None:
            info = WarningInfo(code, message)
            warnings.append(info)
            emit_event(on_event, WarningEvent(task_id=task_id, code=code, message=message))

        try:
            if cancel is not None:
                cancel.raise_if_cancelled()

            output_dir = self.config.resolved_output_dir(request.output_dir)
            languages = request.languages or self.config.subtitles.languages
            policy = request.conflict

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target, parts=request.parts)

            public_http = http.public()

            for page in meta.selected_parts:
                if cancel is not None:
                    cancel.raise_if_cancelled()
                emit_event(
                    on_event,
                    StageEvent(task_id=task_id, stage="subtitles", detail=f"p{page.part}"),
                )
                tracks = fetch_part_tracks(signer, meta.aid, page.cid)
                selected = select_tracks(
                    tracks,
                    languages=languages,
                    all_tracks=request.all_tracks,
                )
                default_template = (
                    DEFAULT_MULTI_TEMPLATE if len(meta.pages) > 1 else DEFAULT_SINGLE_TEMPLATE
                )
                base_template = (
                    request.filename_template
                    or self.config.download.filename_template
                    or default_template
                )

                for track in selected:
                    if cancel is not None:
                        cancel.raise_if_cancelled()
                    variables: dict[str, str | int] = {
                        "title": meta.title,
                        "bvid": meta.bvid,
                        "aid": meta.aid,
                        "part": page.part,
                        "part_title": page.title,
                        "owner": meta.owner_name,
                        "lan": track.lan,
                    }
                    # Append language tag cleanly when the template doesn't already reference {lan}.
                    template = (
                        base_template if "{lan" in base_template else f"{base_template}.{{lan}}"
                    )
                    dest = render_output_path(
                        output_dir,
                        template,
                        variables,
                        extension="srt",
                        fallback_stem="subtitle",
                    )
                    resolved, should_skip = resolve_destination(dest, policy)
                    if should_skip and policy == ConflictPolicy.SKIP:
                        art = Artifact(
                            ArtifactKind.SUBTITLE,
                            resolved,
                            skipped=True,
                            metadata={
                                "part": page.part,
                                "lan": track.lan,
                                "lan_doc": track.lan_doc,
                            },
                        )
                        artifacts.append(art)
                        emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                        continue

                    # Subtitle CDN requests NEVER carry session cookies.
                    payload = public_http.get_json(track.url, timeout=DEFAULT_TIMEOUT)
                    srt_text = cues_to_srt(payload.get("body"))

                    with staging_dir(output_dir, on_warning=add_warning) as stage:
                        staged_srt = stage / "subtitle.srt"
                        # Fixed UTF-8 BOM + CRLF on all platforms for player compatibility.
                        atomic_write_text(
                            staged_srt, srt_text, encoding="utf-8-sig", newline="\r\n"
                        )
                        published, skipped = atomic_publish(staged_srt, dest, policy, cancel=cancel)

                    art = Artifact(
                        ArtifactKind.SUBTITLE,
                        published,
                        skipped=skipped,
                        metadata={"part": page.part, "lan": track.lan, "lan_doc": track.lan_doc},
                    )
                    artifacts.append(art)
                    emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))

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
                artifacts=tuple(artifacts),
                warnings=tuple(warnings),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                target=target,
                status=TaskStatus.PARTIAL if artifacts else TaskStatus.FAILED,
                artifacts=tuple(artifacts),
                warnings=tuple(warnings),
                error=exc.to_info(),
            )
