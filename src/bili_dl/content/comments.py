"""Comment download service: streaming atomic UTF-8 JSON export with dedupe and limits."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Optional

from ..core.config import AppConfig
from ..core.errors import (
    BiliError,
    CancelledError,
    CommentProtocolError,
    RateLimitedError,
    SessionExpiredError,
)
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    ProgressEvent,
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
from ..core.http import BiliHttpClient
from ..core.models import (
    Artifact,
    ArtifactKind,
    CommentFields,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.wbi import WbiSigner
from ..targets.resolver import VideoMeta, resolve_video_meta
from .comment_api import CommentClient, CommentPage, comment_id

COMMENT_PAGE_DELAY = 0.3


def _dump_compact(value: object, stream: IO[str]) -> None:
    json.dump(value, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _item_reply_count(item: dict[str, Any]) -> int:
    raw = item.get("rcount")
    return raw if type(raw) is int and raw > 0 else 0


@dataclass(frozen=True)
class _CommentExportSpec:
    """Validated, parse-once export specification derived from :class:`CommentRequest`."""

    root_id: Optional[str]
    with_replies: bool
    sort: CommentSort
    fields: CommentFields
    limit: Optional[int]
    reply_limit: Optional[int]
    suffix: str
    stage_detail: str
    kind: str
    items_key: str
    artifact_kind: ArtifactKind
    request_meta: dict[str, Any]

    @property
    def root_count(self) -> int:
        return int(self.root_id is not None)


def _build_export_spec(request: CommentRequest) -> _CommentExportSpec:
    if request.limit is not None and (type(request.limit) is not int or request.limit < 1):
        raise CommentProtocolError("评论数量上限必须是正整数")
    root_id = comment_id(request.root_id) if request.root_id is not None else None
    if request.with_replies and root_id is not None:
        raise CommentProtocolError("完整回复树模式不能与指定楼中楼（--root）同时使用")
    if (
        request.with_replies
        and request.reply_limit is not None
        and (type(request.reply_limit) is not int or request.reply_limit < 1)
    ):
        raise CommentProtocolError("每条主评论的回复上限必须是正整数")

    if root_id is not None:
        return _CommentExportSpec(
            root_id=root_id,
            with_replies=False,
            sort=request.sort,
            fields=request.fields,
            limit=request.limit,
            reply_limit=None,
            suffix=f"comment-{root_id}",
            stage_detail=f"replies:{root_id}",
            kind="comment_thread",
            items_key="replies",
            artifact_kind=ArtifactKind.REPLIES,
            request_meta={
                "root_id": root_id,
                "limit": request.limit,
                "fields": request.fields.value,
            },
        )
    if request.with_replies:
        return _CommentExportSpec(
            root_id=None,
            with_replies=True,
            sort=request.sort,
            fields=request.fields,
            limit=request.limit,
            reply_limit=request.reply_limit,
            suffix="comments.tree" if request.sort == CommentSort.NEWEST else "comments.hot.tree",
            stage_detail=f"tree:{request.sort.value}",
            kind="comment_tree",
            items_key="comments",
            artifact_kind=ArtifactKind.COMMENTS,
            request_meta={
                "sort": request.sort.value,
                "limit": request.limit,
                "fields": request.fields.value,
                "with_replies": True,
                "reply_limit": request.reply_limit,
            },
        )
    return _CommentExportSpec(
        root_id=None,
        with_replies=False,
        sort=request.sort,
        fields=request.fields,
        limit=request.limit,
        reply_limit=None,
        suffix="comments" if request.sort == CommentSort.NEWEST else "comments.hot",
        stage_detail=request.sort.value,
        kind="main_comments",
        items_key="comments",
        artifact_kind=ArtifactKind.COMMENTS,
        request_meta={
            "sort": request.sort.value,
            "limit": request.limit,
            "fields": request.fields.value,
        },
    )


@dataclass(frozen=True)
class _RootReplyBatch:
    replies: list[dict[str, Any]]
    meta: dict[str, Any]
    requests_made: int
    truncated: bool
    error: Optional[BiliError]


@dataclass
class _ExportStats:
    reported_first: Optional[int]
    reported_last: Optional[int]
    seen_count: int = 0
    pages: int = 0
    reason: str = "end"
    pinned_ids: list[str] = field(default_factory=list)
    total_tree_replies: int = 0
    total_reply_requests: int = 0
    replies_truncated_roots: int = 0
    replies_failed_roots: int = 0
    first_reply_error: Optional[BiliError] = None

    def build_result_meta(self, spec: _CommentExportSpec) -> dict[str, Any]:
        finished_at = datetime.now(UTC).isoformat()
        if spec.with_replies:
            tree_complete = (
                self.reason == "end"
                and self.replies_failed_roots == 0
                and self.replies_truncated_roots == 0
            )
            return {
                "complete": tree_complete,
                "stopped_reason": self.reason,
                "fetched_count": self.seen_count + self.total_tree_replies,
                "fetched_root_count": self.seen_count,
                "fetched_reply_count": self.total_tree_replies,
                "reply_requests": self.total_reply_requests,
                "replies_truncated_roots": self.replies_truncated_roots,
                "replies_failed_roots": self.replies_failed_roots,
                "pages": self.pages,
                "reported_count": self.reported_first,
                "reported_count_last": self.reported_last,
                "pinned_ids": self.pinned_ids,
                "finished_at": finished_at,
            }
        result_meta: dict[str, Any] = {
            "complete": self.reason == "end",
            "stopped_reason": self.reason,
            "fetched_count": self.seen_count + spec.root_count,
            "pages": self.pages,
            "finished_at": finished_at,
        }
        if spec.root_id is None:
            result_meta.update(
                reported_count=self.reported_first,
                reported_count_last=self.reported_last,
                pinned_ids=self.pinned_ids,
            )
        else:
            result_meta.update(
                fetched_reply_count=self.seen_count,
                reported_reply_count=self.reported_last,
                reported_reply_count_first=self.reported_first,
            )
        return result_meta

    def build_artifact_meta(
        self, spec: _CommentExportSpec, result_meta: dict[str, Any]
    ) -> dict[str, Any]:
        art_meta: dict[str, Any] = {
            "fetched_count": self.seen_count + spec.root_count + self.total_tree_replies,
            "pages": self.pages,
            "complete": bool(result_meta["complete"]),
            "stopped_reason": self.reason,
        }
        if spec.with_replies:
            art_meta["fetched_root_count"] = self.seen_count
            art_meta["fetched_reply_count"] = self.total_tree_replies
        return art_meta


class _CommentJsonWriter:
    """Streaming UTF-8 JSON envelope writer for comment lists and reply trees."""

    def __init__(self, path: Path, header: dict[str, Any], items_key: str) -> None:
        self._path = path
        self._header = header
        self._items_key = items_key
        self._stream: Optional[IO[str]] = None
        self._count = 0

    def __enter__(self) -> _CommentJsonWriter:
        stream = self._path.open("w", encoding="utf-8", newline="\n")
        self._stream = stream
        stream.write("{\n")
        for key, value in self._header.items():
            _dump_compact(key, stream)
            stream.write(":")
            _dump_compact(value, stream)
            stream.write(",\n")
        stream.write(f'"{self._items_key}":[\n')
        return self

    def write_item(self, item: dict[str, Any]) -> None:
        stream = self._stream
        if stream is None:
            raise CommentProtocolError("评论输出流尚未打开")
        if self._count > 0:
            stream.write(",\n")
        _dump_compact(item, stream)
        self._count += 1

    def finish(self, result_meta: dict[str, Any]) -> None:
        stream = self._stream
        if stream is None:
            raise CommentProtocolError("评论输出流尚未打开")
        stream.write('\n],\n"result":')
        _dump_compact(result_meta, stream)
        stream.write("\n}\n")

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None


class CommentService:
    """Export main comments, complete reply trees, or a single thread to streaming JSON."""

    def __init__(self, config: AppConfig, *, page_delay: float = COMMENT_PAGE_DELAY) -> None:
        self.config = config
        self.page_delay = page_delay

    def _sleep(self, cancel: Optional[CancelToken]) -> None:
        if self.page_delay <= 0:
            return
        if cancel is not None:
            if cancel.wait(self.page_delay):
                cancel.raise_if_cancelled()
        else:
            time.sleep(self.page_delay)

    def _fetch_root_replies(
        self,
        client: CommentClient,
        aid: int,
        rpid: str,
        reported_rcount: int,
        reply_limit: Optional[int],
        *,
        cancel: Optional[CancelToken],
    ) -> _RootReplyBatch:
        if reported_rcount <= 0:
            return _RootReplyBatch(
                replies=[],
                meta={"fetched_count": 0, "reported_count": 0, "complete": True},
                requests_made=0,
                truncated=False,
                error=None,
            )

        replies: list[dict[str, Any]] = []
        seen_replies: set[str] = set()
        requests_made = 0
        reported_latest: Optional[int] = reported_rcount
        truncated_by_limit = False

        try:
            page_num = 1
            while True:
                if cancel is not None:
                    cancel.raise_if_cancelled()
                self._sleep(cancel)
                reply_page = client.fetch_replies(aid, rpid, page_num)
                requests_made += 1
                if reply_page.reported_count is not None:
                    reported_latest = reply_page.reported_count

                added = 0
                for rep in reply_page.comments:
                    rep_id = rep["rpid_str"]
                    if rep_id in seen_replies:
                        continue
                    if reply_limit is not None and len(replies) >= reply_limit:
                        truncated_by_limit = True
                        break
                    seen_replies.add(rep_id)
                    replies.append(rep)
                    added += 1

                if truncated_by_limit or reply_page.end:
                    break
                if reply_limit is not None and len(replies) >= reply_limit:
                    if reported_latest is None or len(replies) < reported_latest:
                        truncated_by_limit = True
                    break
                if added == 0:
                    break
                page_num += 1
        except (CancelledError, RateLimitedError, SessionExpiredError):
            raise
        except BiliError as exc:
            meta: dict[str, Any] = {
                "fetched_count": len(replies),
                "reported_count": reported_latest,
                "complete": False,
                "error": exc.message,
            }
            return _RootReplyBatch(replies, meta, requests_made, False, exc)

        meta = {
            "fetched_count": len(replies),
            "reported_count": reported_latest,
            "complete": not truncated_by_limit,
        }
        if truncated_by_limit:
            meta["stopped_reason"] = "reply_limit"
        return _RootReplyBatch(replies, meta, requests_made, truncated_by_limit, None)

    def _enrich_item_with_replies(
        self,
        item: dict[str, Any],
        *,
        rpid: str,
        client: CommentClient,
        aid: int,
        spec: _CommentExportSpec,
        stats: _ExportStats,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> dict[str, Any]:
        batch = self._fetch_root_replies(
            client,
            aid,
            rpid,
            _item_reply_count(item),
            spec.reply_limit,
            cancel=cancel,
        )
        stats.total_tree_replies += len(batch.replies)
        stats.total_reply_requests += batch.requests_made
        if batch.truncated:
            stats.replies_truncated_roots += 1
        if batch.error is not None:
            stats.replies_failed_roots += 1
            if stats.first_reply_error is None:
                stats.first_reply_error = batch.error
            add_warning(
                "reply_fetch_failed",
                f"主评论 {rpid} 的楼中楼抓取失败：{batch.error.message}",
            )
        if batch.requests_made > 0:
            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label=f"第 {stats.pages} 页 · 回复树",
                    completed=stats.seen_count + 1 + stats.total_tree_replies,
                    total=None,
                    unit="comments",
                ),
            )
        return {**item, "replies": batch.replies, "replies_meta": batch.meta}

    def _stream_pages(
        self,
        writer: _CommentJsonWriter,
        client: CommentClient,
        meta: VideoMeta,
        spec: _CommentExportSpec,
        first_page: CommentPage,
        *,
        task_id: str,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
        add_warning: Callable[[str, str], None],
    ) -> _ExportStats:
        stats = _ExportStats(
            reported_first=first_page.reported_count,
            reported_last=first_page.reported_count,
        )
        seen: set[str] = set()
        offset_history: set[str] = set()
        page = first_page

        while True:
            if cancel is not None:
                cancel.raise_if_cancelled()
            stats.pages += 1
            stats.reported_last = page.reported_count
            added = 0
            truncated = False

            for item in page.comments:
                rpid = item["rpid_str"]
                if rpid in seen:
                    continue
                if spec.limit is not None and stats.seen_count + spec.root_count >= spec.limit:
                    truncated = True
                    break
                if rpid in page.pinned_ids:
                    stats.pinned_ids.append(rpid)
                    if spec.fields == CommentFields.LEAN:
                        item = {**item, "pinned": True}
                if spec.with_replies:
                    item = self._enrich_item_with_replies(
                        item,
                        rpid=rpid,
                        client=client,
                        aid=meta.aid,
                        spec=spec,
                        stats=stats,
                        task_id=task_id,
                        on_event=on_event,
                        cancel=cancel,
                        add_warning=add_warning,
                    )
                writer.write_item(item)
                seen.add(rpid)
                stats.seen_count = len(seen)
                added += 1

            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label=f"第 {stats.pages} 页 · 回复树"
                    if spec.with_replies
                    else f"第 {stats.pages} 页",
                    completed=stats.seen_count + spec.root_count + stats.total_tree_replies,
                    total=None,
                    unit="comments",
                ),
            )

            if truncated:
                stats.reason = "limit"
                break
            if page.end:
                break
            if spec.limit is not None and stats.seen_count + spec.root_count >= spec.limit:
                stats.reason = "limit"
                break
            if added == 0:
                raise CommentProtocolError("评论分页没有继续推进，已停止以避免无限请求")
            if spec.root_id is None and spec.sort == CommentSort.NEWEST:
                if page.offset in offset_history:
                    raise CommentProtocolError("最新评论游标循环，已停止下载")
                offset_history.add(page.offset)

            self._sleep(cancel)
            page = (
                client.fetch_main(meta.aid, spec.sort, page.offset)
                if spec.root_id is None
                else client.fetch_replies(meta.aid, spec.root_id, stats.pages + 1)
            )

        return stats

    def download(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        target: str,
        request: CommentRequest,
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

            spec = _build_export_spec(request)
            output_dir = self.config.resolved_output_dir(request.output_dir)
            policy = request.conflict
            started_at = datetime.now(UTC).isoformat()

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target)

            base_template = (
                request.filename_template
                or self.config.download.filename_template
                or DEFAULT_SINGLE_TEMPLATE
            )
            variables: dict[str, str | int] = {
                "title": meta.title,
                "bvid": meta.bvid,
                "aid": meta.aid,
                "owner": meta.owner_name,
                "sort": spec.sort.value,
                "root_id": spec.root_id or "",
            }
            dest = render_output_path(
                output_dir,
                f"{base_template}.{spec.suffix}",
                variables,
                extension="json",
                fallback_stem="comments",
            )

            resolved, should_skip = resolve_destination(dest, policy)
            if should_skip and policy == ConflictPolicy.SKIP:
                art = Artifact(spec.artifact_kind, resolved, skipped=True)
                emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                return TaskResult(target=target, status=TaskStatus.SKIPPED, artifacts=(art,))

            emit_event(
                on_event, StageEvent(task_id=task_id, stage="comments", detail=spec.stage_detail)
            )
            client = CommentClient(http, signer, fields=spec.fields, cancel=cancel)
            first_page = (
                client.fetch_main(meta.aid, spec.sort, "")
                if spec.root_id is None
                else client.fetch_replies(meta.aid, spec.root_id, 1)
            )

            header: dict[str, Any] = {
                "schema_version": 2,
                "kind": spec.kind,
                "video": {"aid": meta.aid, "bvid": meta.bvid, "title": meta.title},
                "request": spec.request_meta,
                "started_at": started_at,
            }
            if spec.root_id is not None:
                header["root_comment"] = first_page.root

            with staging_dir(output_dir, on_warning=add_warning) as stage:
                staged_json = stage / "comments.json"
                with _CommentJsonWriter(staged_json, header, spec.items_key) as writer:
                    stats = self._stream_pages(
                        writer,
                        client,
                        meta,
                        spec,
                        first_page,
                        task_id=task_id,
                        on_event=on_event,
                        cancel=cancel,
                        add_warning=add_warning,
                    )
                    result_meta = stats.build_result_meta(spec)
                    writer.finish(result_meta)
                published, skipped = atomic_publish(staged_json, dest, policy, cancel=cancel)

            art = Artifact(
                spec.artifact_kind,
                published,
                skipped=skipped,
                metadata=stats.build_artifact_meta(spec, result_meta),
            )
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
            if stats.first_reply_error is not None:
                return TaskResult(
                    target=target,
                    status=TaskStatus.PARTIAL,
                    artifacts=(art,),
                    warnings=tuple(warnings),
                    error=stats.first_reply_error.to_info(),
                )
            return TaskResult(
                target=target,
                status=TaskStatus.SUCCEEDED,
                artifacts=(art,),
                warnings=tuple(warnings),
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
