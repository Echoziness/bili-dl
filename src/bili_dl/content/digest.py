"""Single-file video digest: video metadata + timed subtitles + bounded hot comments."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.errors import (
    BiliError,
    CancelledError,
    ConfigError,
    ErrorCode,
    RateLimitedError,
    SessionExpiredError,
    SubtitleNotFoundError,
)
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    StageEvent,
    WarningCollector,
    emit_event,
    sleep_or_cancel,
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
    CommentDepth,
    CommentFields,
    ConflictPolicy,
    DigestFormat,
    DigestRequest,
    StorageBucket,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.wbi import WbiSigner
from ..targets.resolver import VideoMeta, resolve_video_meta
from .comment_api import CommentClient
from .comments import COMMENT_PAGE_DELAY
from .subtitles import fetch_part_tracks, parse_subtitle_cues, select_tracks

DIGEST_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class CommentDepthBudget:
    """Bounded comment sampling limits for one :class:`CommentDepth` preset."""

    max_comments: int
    reply_top: int
    reply_limit: int


@dataclass(frozen=True)
class VideoDigest:
    """In-memory structured video digest returned by :meth:`BiliClient.build_digest`."""

    payload: dict[str, Any]
    warnings: tuple[WarningInfo, ...] = ()

    def format(self, output_format: DigestFormat = DigestFormat.MD) -> str:
        """Render the digest payload into Markdown or formatted JSON."""
        return format_digest(self.payload, output_format)

    def to_dict(self) -> dict[str, Any]:
        """Return a shallow copy of the schema-v1 JSON digest payload."""
        return dict(self.payload)


COMMENT_DEPTH_PRESETS: dict[CommentDepth, CommentDepthBudget] = {
    CommentDepth.NONE: CommentDepthBudget(max_comments=0, reply_top=0, reply_limit=0),
    CommentDepth.BRIEF: CommentDepthBudget(max_comments=20, reply_top=0, reply_limit=0),
    CommentDepth.STANDARD: CommentDepthBudget(max_comments=20, reply_top=5, reply_limit=5),
    CommentDepth.DEEP: CommentDepthBudget(max_comments=50, reply_top=15, reply_limit=10),
}


def _serialize_video(meta: VideoMeta) -> dict[str, Any]:
    owner: dict[str, Any] = {"name": meta.owner_name}
    if meta.owner_mid is not None:
        owner["mid"] = meta.owner_mid

    payload: dict[str, Any] = {
        "bvid": meta.bvid,
        "aid": meta.aid,
        "url": meta.canonical_url,
        "title": meta.title,
        "owner": owner,
    }
    if meta.tname:
        payload["tname"] = meta.tname
    if meta.pubdate is not None:
        payload["pubdate"] = meta.pubdate
        payload["published_at"] = (
            datetime.fromtimestamp(meta.pubdate, tz=UTC).isoformat().replace("+00:00", "Z")
        )
    if meta.duration_seconds is not None:
        payload["duration_seconds"] = meta.duration_seconds
    if meta.description:
        payload["description"] = meta.description
    if meta.cover_url:
        payload["cover_url"] = meta.cover_url
    if meta.stats is not None:
        stats = meta.stats.to_dict()
        if stats:
            payload["stats"] = stats

    parts: list[dict[str, Any]] = []
    for page in meta.selected_parts:
        entry: dict[str, Any] = {
            "part": page.part,
            "cid": page.cid,
            "title": page.title,
        }
        if page.duration_seconds is not None:
            entry["duration_seconds"] = page.duration_seconds
        parts.append(entry)
    payload["parts"] = parts
    return payload


def _format_hms(seconds: int | float) -> str:
    total = max(0, round(float(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _extract_subtitle_lines(body: Any) -> list[str]:
    lines: list[str] = []
    for start, _end, text in parse_subtitle_cues(body):
        cleaned = " ".join(part.strip() for part in text.splitlines() if part.strip())
        if cleaned:
            lines.append(f"{_format_hms(start)} {cleaned}")
    return lines


def _compact_comment(
    item: dict[str, Any],
    *,
    owner_mid: Optional[int],
    pinned: bool = False,
    include_reply_count: bool = True,
) -> dict[str, Any]:
    member = item.get("member")
    member = member if isinstance(member, dict) else {}
    content = item.get("content")
    content = content if isinstance(content, dict) else {}

    entry: dict[str, Any] = {
        "id": str(item.get("rpid_str", "")),
        "author": member["uname"] if isinstance(member.get("uname"), str) else "",
    }
    if owner_mid is not None and str(member.get("mid", "")) == str(owner_mid):
        entry["is_up"] = True
    if pinned:
        entry["pinned"] = True
    entry["likes"] = item["like"] if type(item.get("like")) is int else 0
    if isinstance(item.get("time"), str) and item["time"]:
        entry["time"] = item["time"]
    entry["content"] = content["message"] if isinstance(content.get("message"), str) else ""
    pictures = content.get("pictures")
    if isinstance(pictures, list) and pictures:
        entry["pictures"] = list(pictures)
    if item.get("up_liked") is True:
        entry["up_liked"] = True
    if include_reply_count:
        rcount = item.get("rcount")
        entry["reply_count"] = rcount if type(rcount) is int and rcount > 0 else 0
    return entry


def _render_video_lines(video: dict[str, Any]) -> list[str]:
    owner = video.get("owner", {})
    out: list[str] = [f"# {video.get('title', '')}"]
    if video.get("url"):
        out.append(f"url: {video['url']}")
    owner_name = owner.get("name", "")
    if owner_name:
        mid = owner.get("mid")
        out.append(f"up: {owner_name} (mid: {mid})" if mid is not None else f"up: {owner_name}")

    meta_bits: list[str] = []
    if video.get("tname"):
        meta_bits.append(f"category: {video['tname']}")
    published = video.get("published_at")
    if isinstance(published, str) and len(published) >= 10:
        meta_bits.append(f"published: {published[:10]}")
    dur = video.get("duration_seconds")
    if isinstance(dur, (int, float)) and not isinstance(dur, bool):
        meta_bits.append(f"duration: {_format_hms(dur)}")
    if meta_bits:
        out.append(" | ".join(meta_bits))

    stats = video.get("stats")
    if isinstance(stats, dict) and stats:
        out.append("stats: " + " | ".join(f"{k}={val}" for k, val in stats.items()))

    parts = video.get("parts")
    if isinstance(parts, list) and len(parts) > 1:
        out.extend(["", f"## Parts ({len(parts)})"])
        for page in parts:
            pdur = page.get("duration_seconds")
            dur_tag = f" [{_format_hms(pdur)}]" if isinstance(pdur, (int, float)) else ""
            out.append(f"- P{page.get('part', 0)}{dur_tag} {page.get('title', '')}")

    desc = video.get("description")
    if isinstance(desc, str) and desc.strip():
        out.extend(["", "## Description", desc.replace("\r\n", "\n").strip()])
    return out


def _render_subtitle_lines(sub: Any) -> list[str]:
    tracks = sub.get("tracks") if isinstance(sub, dict) else None
    out: list[str] = [""]
    if isinstance(tracks, list) and tracks:
        for idx, track in enumerate(tracks):
            if idx > 0:
                out.append("")
            ai_tag = ", ai" if track.get("is_ai") else ""
            out.append(f"## Subtitles (P{track.get('part', 1)} · {track.get('lan', '')}{ai_tag})")
            for line in track.get("lines", []):
                text = str(line)
                ts, sep, body = text.partition(" ")
                out.append(f"[{ts}] {body}" if sep else text)
    else:
        status = sub.get("status", "unavailable") if isinstance(sub, dict) else "unavailable"
        out.append(f"## Subtitles ({status})")
    if isinstance(sub, dict) and sub.get("error"):
        out.append(f"- error: {sub['error']}")
    return out


def _format_comment_entry(item: dict[str, Any], *, indent: str = "") -> str:
    flags: list[str] = []
    if item.get("pinned"):
        flags.append("置顶")
    if item.get("is_up"):
        flags.append("UP")
    if item.get("up_liked"):
        flags.append("UP赞")
    flag_str = "".join(f"[{f}]" for f in flags)
    prefix = f"{indent}- {flag_str} " if flag_str else f"{indent}- "

    meta_parts = [f"赞{item.get('likes', 0)}"]
    if item.get("time"):
        meta_parts.append(str(item["time"]))
    pics = item.get("pictures")
    pic_note = f" [图片×{len(pics)}]" if isinstance(pics, list) and pics else ""

    header = f"{prefix}{item.get('author', '')} ({', '.join(meta_parts)})"
    body = str(item.get("content", "")).replace("\r\n", "\n").strip() + pic_note
    if "\n" in body:
        body_pad = f"{indent}  "
        indented = "\n".join(f"{body_pad}{ln}" for ln in body.splitlines())
        return f"{header}:\n{indented}"
    return f"{header}: {body}"


def _render_comment_lines(comments: Any) -> list[str]:
    c_status = comments.get("status", "disabled") if isinstance(comments, dict) else "disabled"
    if c_status == "disabled":
        return ["", "## Comments (disabled)"]

    depth = comments.get("depth", "standard")
    sort = comments.get("sort", "hot")
    fetched = comments.get("fetched", 0)
    reported = comments.get("reported_total")
    count_label = f"{fetched}/{reported}" if reported is not None else str(fetched)
    hdr_bits = [str(depth), str(sort), count_label]
    if c_status != "ok":
        hdr_bits.append(str(c_status))
    elif comments.get("truncated") and reported is None:
        hdr_bits.append("truncated")

    out: list[str] = ["", f"## Comments ({', '.join(hdr_bits)})"]
    for item in comments.get("items", []):
        out.append(_format_comment_entry(item))
        for rep in item.get("replies", []):
            out.append(_format_comment_entry(rep, indent="  "))
        if item.get("replies_truncated"):
            out.append(f"  - ... (更多楼中楼已截断，共 {item.get('reply_count', 0)} 条)")
    return out


def render_digest_markdown(payload: dict[str, Any]) -> str:
    """Render a digest dict into compact, LLM- and editor-friendly structured Markdown."""
    lines: list[str] = []
    lines.extend(_render_video_lines(payload.get("video", {})))
    lines.extend(_render_subtitle_lines(payload.get("subtitles", {})))
    lines.extend(_render_comment_lines(payload.get("comments", {})))
    return "\n".join(lines)


def format_digest(payload: dict[str, Any], fmt: DigestFormat = DigestFormat.MD) -> str:
    """Serialize a digest payload as structured Markdown (default) or standard indented JSON."""
    if fmt == DigestFormat.JSON:
        return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    return render_digest_markdown(payload)


def _raw_reply_count(item: dict[str, Any]) -> int:
    raw = item.get("rcount")
    return raw if type(raw) is int and raw > 0 else 0


MAX_DIGEST_COMMENT_LIMIT = 2000


@dataclass(frozen=True)
class _BoundedCommentsBatch:
    raw_items: list[dict[str, Any]]
    pinned_ids: set[str]
    reported_total: Optional[int]
    status: str
    truncated: bool
    stopped_reason: Optional[str]


class DigestService:
    """Orchestrate metadata, subtitles, and bounded comments into one compact digest."""

    def __init__(self, config: AppConfig, *, page_delay: float = COMMENT_PAGE_DELAY) -> None:
        self.config = config
        self.page_delay = page_delay

    def _sleep(self, cancel: Optional[CancelToken]) -> None:
        sleep_or_cancel(self.page_delay, cancel)

    @staticmethod
    def _validate_request(request: DigestRequest) -> None:
        if request.comment_limit is not None and (
            type(request.comment_limit) is not int
            or request.comment_limit < 0
            or request.comment_limit > MAX_DIGEST_COMMENT_LIMIT
        ):
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"摘要评论上限必须是 0 到 {MAX_DIGEST_COMMENT_LIMIT} 之间的整数",
            )

    def _collect_subtitles(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        meta: VideoMeta,
        request: DigestRequest,
        *,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> dict[str, Any]:
        languages = request.languages or self.config.subtitles.languages
        public_http = http.public()
        tracks_out: list[dict[str, Any]] = []
        last_error: Optional[str] = None

        for page in meta.selected_parts:
            if cancel is not None:
                cancel.raise_if_cancelled()
            emit_event(
                on_event,
                StageEvent(task_id=task_id, stage="digest_subtitles", detail=f"p{page.part}"),
            )
            try:
                available = fetch_part_tracks(signer, meta.aid, page.cid)
                selected = select_tracks(
                    available,
                    languages=languages,
                    all_tracks=request.all_subtitle_tracks,
                )
            except (CancelledError, SessionExpiredError):
                raise
            except SubtitleNotFoundError:
                continue
            except BiliError as exc:
                last_error = exc.message
                add_warning("subtitle_partial", f"P{page.part} 字幕获取失败：{exc.message}")
                continue

            for track in selected:
                if cancel is not None:
                    cancel.raise_if_cancelled()
                try:
                    body_payload = public_http.get_json(track.url, timeout=DEFAULT_TIMEOUT)
                    lines = _extract_subtitle_lines(body_payload.get("body"))
                except (CancelledError, SessionExpiredError):
                    raise
                except BiliError as exc:
                    last_error = exc.message
                    add_warning(
                        "subtitle_partial",
                        f"P{page.part} 字幕轨 {track.lan} 下载失败：{exc.message}",
                    )
                    continue

                tracks_out.append(
                    {
                        "part": page.part,
                        "lan": track.lan,
                        "lan_doc": track.lan_doc,
                        "is_ai": track.is_ai,
                        "lines": lines,
                    }
                )

        if tracks_out and last_error is None:
            status = "ok"
        elif tracks_out and last_error is not None:
            status = "partial"
        elif last_error is not None:
            status = "error"
        else:
            status = "unavailable"

        section: dict[str, Any] = {"status": status, "tracks": tracks_out}
        if last_error is not None:
            section["error"] = last_error
        return section

    def _fetch_bounded_main_comments(
        self,
        client: CommentClient,
        aid: int,
        request: DigestRequest,
        max_comments: int,
        *,
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> _BoundedCommentsBatch:
        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        pinned_ids: set[str] = set()
        reported_total: Optional[int] = None
        offset = ""
        truncated = False
        stopped_reason: Optional[str] = None
        status = "ok"
        first_page = True

        try:
            while len(raw_items) < max_comments:
                if cancel is not None:
                    cancel.raise_if_cancelled()
                if not first_page:
                    self._sleep(cancel)
                first_page = False

                page = client.fetch_main(aid, request.comment_sort, offset)
                if page.reported_count is not None:
                    reported_total = page.reported_count
                pinned_ids.update(page.pinned_ids)

                added = 0
                for item in page.comments:
                    rpid = item["rpid_str"]
                    if rpid in seen_ids:
                        continue
                    if len(raw_items) >= max_comments:
                        truncated = True
                        stopped_reason = "limit"
                        break
                    seen_ids.add(rpid)
                    raw_items.append(item)
                    added += 1

                if truncated or page.end:
                    break
                if len(raw_items) >= max_comments:
                    truncated = True
                    stopped_reason = "limit"
                    break
                if added == 0:
                    break
                offset = page.offset
        except (CancelledError, SessionExpiredError):
            raise
        except RateLimitedError as exc:
            status = "partial" if raw_items else "rate_limited"
            truncated = True
            stopped_reason = "rate_limited"
            add_warning("comment_rate_limited", f"评论拉取触发风控，已提前终止：{exc.message}")
        except BiliError as exc:
            status = "partial" if raw_items else "error"
            truncated = True
            stopped_reason = "error"
            add_warning("comment_partial", f"评论拉取中断，已保留已获取内容：{exc.message}")

        return _BoundedCommentsBatch(
            raw_items=raw_items,
            pinned_ids=pinned_ids,
            reported_total=reported_total,
            status=status,
            truncated=truncated,
            stopped_reason=stopped_reason,
        )

    def _fetch_root_replies_bounded(
        self,
        client: CommentClient,
        aid: int,
        rpid: str,
        owner_mid: Optional[int],
        reply_limit: int,
        *,
        cancel: Optional[CancelToken],
    ) -> tuple[list[dict[str, Any]], bool]:
        replies_out: list[dict[str, Any]] = []
        seen_replies: set[str] = set()
        replies_truncated = False
        page_num = 1
        while len(replies_out) < reply_limit:
            self._sleep(cancel)
            rpage = client.fetch_replies(aid, rpid, page_num)
            added_rep = 0
            for rep in rpage.comments:
                rep_id = rep["rpid_str"]
                if rep_id in seen_replies:
                    continue
                if len(replies_out) >= reply_limit:
                    replies_truncated = True
                    break
                seen_replies.add(rep_id)
                replies_out.append(
                    _compact_comment(
                        rep, owner_mid=owner_mid, pinned=False, include_reply_count=False
                    )
                )
                added_rep += 1
            if replies_truncated or rpage.end:
                break
            if rpage.reported_count is not None and len(replies_out) >= rpage.reported_count:
                break
            if len(replies_out) >= reply_limit:
                replies_truncated = True
                break
            if added_rep == 0:
                break
            page_num += 1
        return replies_out, replies_truncated

    def _expand_top_replies(
        self,
        client: CommentClient,
        meta: VideoMeta,
        raw_items: list[dict[str, Any]],
        compact_items: list[dict[str, Any]],
        pinned_ids: set[str],
        *,
        reply_top: int,
        reply_limit: int,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> bool:
        """Expand replies for top pinned/hot comments; return True if aborted by rate limit."""
        candidates = [
            (idx, raw_items[idx])
            for idx in range(len(raw_items))
            if _raw_reply_count(raw_items[idx]) > 0
        ]
        candidates.sort(key=lambda pair: 0 if pair[1]["rpid_str"] in pinned_ids else 1)
        selected = candidates[:reply_top]
        if not selected:
            return False

        emit_event(
            on_event,
            StageEvent(task_id=task_id, stage="digest_replies", detail=f"top {len(selected)}"),
        )
        for idx, raw_root in selected:
            if cancel is not None:
                cancel.raise_if_cancelled()
            rpid = raw_root["rpid_str"]
            try:
                replies_out, replies_truncated = self._fetch_root_replies_bounded(
                    client, meta.aid, rpid, meta.owner_mid, reply_limit, cancel=cancel
                )
            except (CancelledError, SessionExpiredError):
                raise
            except RateLimitedError as exc:
                add_warning(
                    "comment_rate_limited", f"楼中楼拉取触发风控，已提前终止：{exc.message}"
                )
                return True
            except BiliError as exc:
                add_warning("reply_partial", f"主评论 {rpid} 楼中楼拉取失败：{exc.message}")
                continue

            if replies_out:
                compact_items[idx]["replies"] = replies_out
                if replies_truncated:
                    compact_items[idx]["replies_truncated"] = True
        return False

    def _collect_comments(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        meta: VideoMeta,
        request: DigestRequest,
        *,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> dict[str, Any]:
        preset = COMMENT_DEPTH_PRESETS[request.comment_depth]
        if request.comment_depth == CommentDepth.NONE or request.comment_limit == 0:
            return {"status": "disabled", "depth": CommentDepth.NONE.value, "items": []}

        max_comments = (
            request.comment_limit if request.comment_limit is not None else preset.max_comments
        )
        emit_event(
            on_event,
            StageEvent(
                task_id=task_id,
                stage="digest_comments",
                detail=f"{request.comment_depth.value} (<= {max_comments})",
            ),
        )

        client = CommentClient(http, signer, fields=CommentFields.LEAN, cancel=cancel)
        batch = self._fetch_bounded_main_comments(
            client,
            meta.aid,
            request,
            max_comments,
            cancel=cancel,
            add_warning=add_warning,
        )
        status = batch.status
        truncated = batch.truncated
        stopped_reason = batch.stopped_reason
        compact_items = [
            _compact_comment(
                item,
                owner_mid=meta.owner_mid,
                pinned=item["rpid_str"] in batch.pinned_ids,
                include_reply_count=True,
            )
            for item in batch.raw_items
        ]

        if status == "ok" and preset.reply_top > 0 and preset.reply_limit > 0 and batch.raw_items:
            rate_limited = self._expand_top_replies(
                client,
                meta,
                batch.raw_items,
                compact_items,
                batch.pinned_ids,
                reply_top=preset.reply_top,
                reply_limit=preset.reply_limit,
                task_id=task_id,
                on_event=on_event,
                cancel=cancel,
                add_warning=add_warning,
            )
            if rate_limited:
                status = "partial"
                truncated = True
                stopped_reason = "rate_limited"

        section: dict[str, Any] = {
            "status": status,
            "depth": request.comment_depth.value,
            "sort": request.comment_sort.value,
            "fetched": len(compact_items),
            "truncated": truncated,
            "items": compact_items,
        }
        if batch.reported_total is not None:
            section["reported_total"] = batch.reported_total
        if stopped_reason is not None:
            section["stopped_reason"] = stopped_reason
        return section

    def _build_from_meta(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        meta: VideoMeta,
        request: DigestRequest,
        *,
        task_id: str,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoDigest:
        warnings = WarningCollector(task_id, on_event)
        if cancel is not None:
            cancel.raise_if_cancelled()

        subtitles = self._collect_subtitles(
            http,
            signer,
            meta,
            request,
            task_id=task_id,
            on_event=on_event,
            cancel=cancel,
            add_warning=warnings,
        )
        comments = self._collect_comments(
            http,
            signer,
            meta,
            request,
            task_id=task_id,
            on_event=on_event,
            cancel=cancel,
            add_warning=warnings,
        )

        payload: dict[str, Any] = {
            "schema_version": DIGEST_SCHEMA_VERSION,
            "fetched_at": datetime.now(tz=UTC).isoformat().replace("+00:00", "Z"),
            "video": _serialize_video(meta),
            "subtitles": subtitles,
            "comments": comments,
        }
        return VideoDigest(payload=payload, warnings=warnings.as_tuple())

    def build(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        target: str,
        request: DigestRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoDigest:
        """Assemble the structured digest in memory without writing to disk."""
        self._validate_request(request)
        task_id = uuid.uuid4().hex[:8]
        if cancel is not None:
            cancel.raise_if_cancelled()
        emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
        meta = resolve_video_meta(http, target, parts=request.parts)
        return self._build_from_meta(
            http,
            signer,
            meta,
            request,
            task_id=task_id,
            on_event=on_event,
            cancel=cancel,
        )

    def _resolve_dest(
        self,
        request: DigestRequest,
        *,
        title: str,
        bvid: str,
        aid: int,
        owner: str,
    ) -> tuple[Path, Path, str]:
        output_dir = self.config.resolve_dir(
            StorageBucket.DOC, override=request.output_dir, subdir=request.subdir
        )
        base_template = (
            request.filename_template
            or self.config.download.filename_template
            or DEFAULT_SINGLE_TEMPLATE
        )
        if request.output_format == DigestFormat.JSON:
            template = (
                base_template if base_template.endswith(".digest") else f"{base_template}.digest"
            )
            ext = "json"
        else:
            template = base_template
            ext = "md"
        variables: dict[str, str | int] = {
            "title": title,
            "bvid": bvid,
            "aid": aid,
            "owner": owner,
        }
        dest = render_output_path(
            output_dir,
            template,
            variables,
            extension=ext,
            fallback_stem="digest",
        )
        return output_dir, dest, ext

    def publish(
        self,
        digest: VideoDigest,
        request: DigestRequest,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        task_id: Optional[str] = None,
    ) -> TaskResult:
        """Atomically persist an already-built :class:`VideoDigest` to disk."""
        tid = task_id or uuid.uuid4().hex[:8]
        payload = digest.payload
        warnings = WarningCollector(tid, on_event, initial=digest.warnings)

        raw_video = payload.get("video")
        video: dict[str, Any] = raw_video if isinstance(raw_video, dict) else {}
        raw_owner = video.get("owner")
        owner: dict[str, Any] = raw_owner if isinstance(raw_owner, dict) else {}
        bvid = str(video.get("bvid") or "")
        effective_target = target or bvid or "digest"
        try:
            self._validate_request(request)
            if cancel is not None:
                cancel.raise_if_cancelled()
            policy = request.conflict
            output_dir, dest, ext = self._resolve_dest(
                request,
                title=str(video.get("title") or bvid or "digest"),
                bvid=bvid,
                aid=video["aid"] if type(video.get("aid")) is int else 0,
                owner=str(owner.get("name") or ""),
            )
            resolved, should_skip = resolve_destination(dest, policy)
            if should_skip and policy == ConflictPolicy.SKIP:
                art = Artifact(ArtifactKind.DIGEST, resolved, skipped=True)
                emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
                return TaskResult(
                    target=effective_target,
                    status=TaskStatus.SKIPPED,
                    artifacts=(art,),
                    warnings=warnings.as_tuple(),
                )

            emit_event(on_event, StageEvent(task_id=tid, stage="publishing", detail=dest.name))
            with staging_dir(output_dir, on_warning=warnings) as stage:
                staged_file = stage / f"digest.{ext}"
                with staged_file.open("w", encoding="utf-8", newline="\n") as handle:
                    handle.write(digest.format(request.output_format))
                    handle.write("\n")
                published, skipped = atomic_publish(staged_file, dest, policy, cancel=cancel)

            subtitles = payload.get("subtitles")
            tracks = subtitles.get("tracks") if isinstance(subtitles, dict) else []
            comments = payload.get("comments")
            comments_dict = comments if isinstance(comments, dict) else {}
            art = Artifact(
                ArtifactKind.DIGEST,
                published,
                skipped=skipped,
                metadata={
                    "format": request.output_format.value,
                    "subtitle_tracks": len(tracks) if isinstance(tracks, list) else 0,
                    "comments_fetched": comments_dict.get("fetched", 0),
                    "comment_depth": comments_dict.get("depth", "none"),
                },
            )
            emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
            return TaskResult(
                target=effective_target,
                status=TaskStatus.SKIPPED if skipped else TaskStatus.SUCCEEDED,
                artifacts=(art,),
                warnings=warnings.as_tuple(),
            )
        except CancelledError as exc:
            return TaskResult(
                target=effective_target,
                status=TaskStatus.CANCELLED,
                warnings=warnings.as_tuple(),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                target=effective_target,
                status=TaskStatus.FAILED,
                warnings=warnings.as_tuple(),
                error=exc.to_info(),
            )

    def download(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        target: str,
        request: DigestRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Build the digest (Markdown or JSON) and atomically publish it to disk."""
        task_id = uuid.uuid4().hex[:8]
        try:
            self._validate_request(request)
            if cancel is not None:
                cancel.raise_if_cancelled()

            policy = request.conflict
            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target, parts=request.parts)

            _output_dir, dest, _ext = self._resolve_dest(
                request,
                title=meta.title,
                bvid=meta.bvid,
                aid=meta.aid,
                owner=meta.owner_name,
            )
            resolved, should_skip = resolve_destination(dest, policy)
            if should_skip and policy == ConflictPolicy.SKIP:
                art = Artifact(ArtifactKind.DIGEST, resolved, skipped=True)
                emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                return TaskResult(target=target, status=TaskStatus.SKIPPED, artifacts=(art,))

            digest = self._build_from_meta(
                http,
                signer,
                meta,
                request,
                task_id=task_id,
                on_event=on_event,
                cancel=cancel,
            )
            return self.publish(
                digest,
                request,
                target=target,
                on_event=on_event,
                cancel=cancel,
                task_id=task_id,
            )
        except CancelledError as exc:
            return TaskResult(target=target, status=TaskStatus.CANCELLED, error=exc.to_info())
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
