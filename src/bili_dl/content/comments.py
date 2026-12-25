"""Comment download service: streaming atomic UTF-8 JSON export with dedupe and limits."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from typing import IO, Any, Optional

from ..core.config import AppConfig
from ..core.errors import BiliError, CancelledError, CommentProtocolError
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    ProgressEvent,
    StageEvent,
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
)
from ..core.wbi import WbiSigner
from ..targets.resolver import resolve_video_meta
from .comment_api import CommentClient, comment_id

COMMENT_PAGE_DELAY = 0.3


def _dump_compact(value: object, stream: IO[str]) -> None:
    json.dump(value, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class CommentService:
    """Export main comments or a reply thread to atomic streaming JSON (schema v2)."""

    def __init__(self, config: AppConfig, *, page_delay: float = COMMENT_PAGE_DELAY) -> None:
        self.config = config
        self.page_delay = page_delay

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
        try:
            if cancel is not None:
                cancel.raise_if_cancelled()

            if request.limit is not None and (type(request.limit) is not int or request.limit < 1):
                raise CommentProtocolError("评论数量上限必须是正整数")
            root_id = comment_id(request.root_id) if request.root_id is not None else None

            output_dir = self.config.resolved_output_dir(request.output_dir)
            policy = request.conflict
            started_at = datetime.now(UTC).isoformat()

            emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
            meta = resolve_video_meta(http, target)

            suffix = (
                ("comments" if request.sort == CommentSort.NEWEST else "comments.hot")
                if root_id is None
                else f"comment-{root_id}"
            )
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

            emit_event(
                on_event,
                StageEvent(
                    task_id=task_id,
                    stage="comments",
                    detail=f"replies:{root_id}" if root_id else request.sort.value,
                ),
            )
            client = CommentClient(http, signer, fields=request.fields, cancel=cancel)
            page = (
                client.fetch_main(meta.aid, request.sort, "")
                if root_id is None
                else client.fetch_replies(meta.aid, root_id, 1)
            )

            header: dict[str, Any] = {
                "schema_version": 2,
                "kind": "main_comments" if root_id is None else "comment_thread",
                "video": {"aid": meta.aid, "bvid": meta.bvid, "title": meta.title},
                "request": (
                    {
                        "sort": request.sort.value,
                        "limit": request.limit,
                        "fields": request.fields.value,
                    }
                    if root_id is None
                    else {
                        "root_id": root_id,
                        "limit": request.limit,
                        "fields": request.fields.value,
                    }
                ),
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
                            if seen:
                                stream.write(",\n")
                            _dump_compact(item, stream)
                            seen.add(rpid)
                            added += 1

                        emit_event(
                            on_event,
                            ProgressEvent(
                                task_id=task_id,
                                label=f"第 {pages} 页",
                                completed=len(seen) + root_count,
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

                        if self.page_delay > 0:
                            if cancel is not None:
                                if cancel.wait(self.page_delay):
                                    cancel.raise_if_cancelled()
                            else:
                                time.sleep(self.page_delay)

                        page = (
                            client.fetch_main(meta.aid, request.sort, page.offset)
                            if root_id is None
                            else client.fetch_replies(meta.aid, root_id, pages + 1)
                        )

                    result_meta: dict[str, Any] = {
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

            art = Artifact(
                ArtifactKind.COMMENTS if root_id is None else ArtifactKind.REPLIES,
                published,
                skipped=skipped,
                metadata={
                    "fetched_count": len(seen) + root_count,
                    "pages": pages,
                    "complete": reason == "end",
                    "stopped_reason": reason,
                },
            )
            emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED, artifacts=(art,))
        except CancelledError as exc:
            return TaskResult(target=target, status=TaskStatus.CANCELLED, error=exc.to_info())
        except BiliError as exc:
            return TaskResult(target=target, status=TaskStatus.FAILED, error=exc.to_info())
