"""Comment download service: streaming atomic UTF-8 JSON export with dedupe and limits."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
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
from ..targets.resolver import resolve_video_meta
from .comment_api import CommentClient, comment_id

COMMENT_PAGE_DELAY = 0.3


def _dump_compact(value: object, stream: IO[str]) -> None:
    json.dump(value, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _item_reply_count(item: dict[str, Any]) -> int:
    raw = item.get("rcount")
    return raw if type(raw) is int and raw > 0 else 0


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
    ) -> tuple[list[dict[str, Any]], dict[str, Any], int, bool, Optional[BiliError]]:
        if reported_rcount <= 0:
            return (
                [],
                {"fetched_count": 0, "reported_count": 0, "complete": True},
                0,
                False,
                None,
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

                if truncated_by_limit:
                    break
                if reply_page.end:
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
            return replies, meta, requests_made, False, exc

        meta = {
            "fetched_count": len(replies),
            "reported_count": reported_latest,
            "complete": not truncated_by_limit,
        }
        if truncated_by_limit:
            meta["stopped_reason"] = "reply_limit"
        return replies, meta, requests_made, truncated_by_limit, None

    def download(  # noqa: C901 - audited pagination, reply-tree, dedup & staging stream loop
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

            output_dir = self.config.resolved_output_dir(request.output_dir)
            policy = request.conflict
            started_at = datetime.now(UTC).isoformat()

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target)

            if root_id is not None:
                suffix = f"comment-{root_id}"
            elif request.with_replies:
                suffix = (
                    "comments.tree" if request.sort == CommentSort.NEWEST else "comments.hot.tree"
                )
            else:
                suffix = "comments" if request.sort == CommentSort.NEWEST else "comments.hot"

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
                "sort": request.sort.value,
                "root_id": root_id or "",
            }
            dest = render_output_path(
                output_dir,
                f"{base_template}.{suffix}",
                variables,
                extension="json",
                fallback_stem="comments",
            )

            resolved, should_skip = resolve_destination(dest, policy)
            if should_skip and policy == ConflictPolicy.SKIP:
                art = Artifact(
                    ArtifactKind.COMMENTS if root_id is None else ArtifactKind.REPLIES,
                    resolved,
                    skipped=True,
                )
                emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                return TaskResult(target=target, status=TaskStatus.SKIPPED, artifacts=(art,))

            stage_detail = (
                f"replies:{root_id}"
                if root_id
                else (f"tree:{request.sort.value}" if request.with_replies else request.sort.value)
            )
            emit_event(
                on_event,
                StageEvent(task_id=task_id, stage="comments", detail=stage_detail),
            )
            client = CommentClient(http, signer, fields=request.fields, cancel=cancel)
            page = (
                client.fetch_main(meta.aid, request.sort, "")
                if root_id is None
                else client.fetch_replies(meta.aid, root_id, 1)
            )

            if root_id is not None:
                kind_str = "comment_thread"
                req_meta: dict[str, Any] = {
                    "root_id": root_id,
                    "limit": request.limit,
                    "fields": request.fields.value,
                }
            elif request.with_replies:
                kind_str = "comment_tree"
                req_meta = {
                    "sort": request.sort.value,
                    "limit": request.limit,
                    "fields": request.fields.value,
                    "with_replies": True,
                    "reply_limit": request.reply_limit,
                }
            else:
                kind_str = "main_comments"
                req_meta = {
                    "sort": request.sort.value,
                    "limit": request.limit,
                    "fields": request.fields.value,
                }

            header: dict[str, Any] = {
                "schema_version": 2,
                "kind": kind_str,
                "video": {"aid": meta.aid, "bvid": meta.bvid, "title": meta.title},
                "request": req_meta,
                "started_at": started_at,
            }
            if root_id is not None:
                header["root_comment"] = page.root

            seen: set[str] = set()
            pinned_ids: list[str] = []
            offset_history: set[str] = set()
            root_count = int(root_id is not None)
            pages = 0
            reported_first = page.reported_count
            reason = "end"

            total_tree_replies = 0
            total_reply_requests = 0
            replies_truncated_roots = 0
            replies_failed_roots = 0
            first_reply_error: Optional[BiliError] = None

            with staging_dir(output_dir) as stage:
                staged_json = stage / "comments.json"
                with staged_json.open("w", encoding="utf-8", newline="\n") as stream:
                    stream.write("{\n")
                    for key, value in header.items():
                        _dump_compact(key, stream)
                        stream.write(":")
                        _dump_compact(value, stream)
                        stream.write(",\n")
                    stream.write('"comments":[\n' if root_id is None else '"replies":[\n')

                    while True:
                        if cancel is not None:
                            cancel.raise_if_cancelled()
                        pages += 1
                        added = 0
                        truncated = False
                        for item in page.comments:
                            rpid = item["rpid_str"]
                            if rpid in seen:
                                continue
                            if (
                                request.limit is not None
                                and len(seen) + root_count >= request.limit
                            ):
                                truncated = True
                                break
                            if rpid in page.pinned_ids:
                                pinned_ids.append(rpid)
                                if request.fields == CommentFields.LEAN:
                                    item = {**item, "pinned": True}

                            if request.with_replies:
                                (
                                    sub_replies,
                                    sub_meta,
                                    sub_reqs,
                                    sub_trunc,
                                    sub_err,
                                ) = self._fetch_root_replies(
                                    client,
                                    meta.aid,
                                    rpid,
                                    _item_reply_count(item),
                                    request.reply_limit,
                                    cancel=cancel,
                                )
                                total_tree_replies += len(sub_replies)
                                total_reply_requests += sub_reqs
                                if sub_trunc:
                                    replies_truncated_roots += 1
                                if sub_err is not None:
                                    replies_failed_roots += 1
                                    if first_reply_error is None:
                                        first_reply_error = sub_err
                                    add_warning(
                                        "reply_fetch_failed",
                                        f"主评论 {rpid} 的楼中楼抓取失败：{sub_err.message}",
                                    )
                                item = {
                                    **item,
                                    "replies": sub_replies,
                                    "replies_meta": sub_meta,
                                }
                                if sub_reqs > 0:
                                    emit_event(
                                        on_event,
                                        ProgressEvent(
                                            task_id=task_id,
                                            label=f"第 {pages} 页 · 回复树",
                                            completed=len(seen) + 1 + total_tree_replies,
                                            total=None,
                                            unit="comments",
                                        ),
                                    )

                            if seen:
                                stream.write(",\n")
                            _dump_compact(item, stream)
                            seen.add(rpid)
                            added += 1

                        emit_event(
                            on_event,
                            ProgressEvent(
                                task_id=task_id,
                                label=(
                                    f"第 {pages} 页 · 回复树"
                                    if request.with_replies
                                    else f"第 {pages} 页"
                                ),
                                completed=len(seen) + root_count + total_tree_replies,
                                total=None,
                                unit="comments",
                            ),
                        )

                        if truncated:
                            reason = "limit"
                            break
                        if page.end:
                            break
                        if request.limit is not None and len(seen) + root_count >= request.limit:
                            reason = "limit"
                            break
                        if added == 0:
                            raise CommentProtocolError("评论分页没有继续推进，已停止以避免无限请求")
                        if root_id is None and request.sort == CommentSort.NEWEST:
                            if page.offset in offset_history:
                                raise CommentProtocolError("最新评论游标循环，已停止下载")
                            offset_history.add(page.offset)

                        self._sleep(cancel)

                        page = (
                            client.fetch_main(meta.aid, request.sort, page.offset)
                            if root_id is None
                            else client.fetch_replies(meta.aid, root_id, pages + 1)
                        )

                    if request.with_replies:
                        tree_complete = (
                            reason == "end"
                            and replies_failed_roots == 0
                            and replies_truncated_roots == 0
                        )
                        result_meta: dict[str, Any] = {
                            "complete": tree_complete,
                            "stopped_reason": reason,
                            "fetched_count": len(seen) + total_tree_replies,
                            "fetched_root_count": len(seen),
                            "fetched_reply_count": total_tree_replies,
                            "reply_requests": total_reply_requests,
                            "replies_truncated_roots": replies_truncated_roots,
                            "replies_failed_roots": replies_failed_roots,
                            "pages": pages,
                            "reported_count": reported_first,
                            "reported_count_last": page.reported_count,
                            "pinned_ids": pinned_ids,
                            "finished_at": datetime.now(UTC).isoformat(),
                        }
                    else:
                        result_meta = {
                            "complete": reason == "end",
                            "stopped_reason": reason,
                            "fetched_count": len(seen) + root_count,
                            "pages": pages,
                            "finished_at": datetime.now(UTC).isoformat(),
                        }
                        if root_id is None:
                            result_meta.update(
                                reported_count=reported_first,
                                reported_count_last=page.reported_count,
                                pinned_ids=pinned_ids,
                            )
                        else:
                            result_meta.update(
                                fetched_reply_count=len(seen),
                                reported_reply_count=page.reported_count,
                                reported_reply_count_first=reported_first,
                            )
                    stream.write('\n],\n"result":')
                    _dump_compact(result_meta, stream)
                    stream.write("\n}\n")

                published, skipped = atomic_publish(staged_json, dest, policy)

            art_meta: dict[str, Any] = {
                "fetched_count": len(seen) + root_count + total_tree_replies,
                "pages": pages,
                "complete": bool(result_meta["complete"]),
                "stopped_reason": reason,
            }
            if request.with_replies:
                art_meta["fetched_root_count"] = len(seen)
                art_meta["fetched_reply_count"] = total_tree_replies
            art = Artifact(
                ArtifactKind.COMMENTS if root_id is None else ArtifactKind.REPLIES,
                published,
                skipped=skipped,
                metadata=art_meta,
            )
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
            if first_reply_error is not None:
                return TaskResult(
                    target=target,
                    status=TaskStatus.PARTIAL,
                    artifacts=(art,),
                    warnings=tuple(warnings),
                    error=first_reply_error.to_info(),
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
