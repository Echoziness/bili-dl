"""Borderless editorial comments export view with pill selectors."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Input, Static

from ...core.config import AppConfig
from ...core.models import (
    DEFAULT_REPLY_LIMIT,
    CommentFields,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    TaskResult,
    TaskStatus,
)
from ..runner import (
    compact_path,
    sanitize_text,
    validate_non_negative_int,
    validate_positive_int,
    validate_target,
)
from ..widgets.pills import PillGroup

_SCOPE_OPTIONS: list[tuple[str, str]] = [
    ("主评论列表", "main"),
    ("完整回复树", "tree"),
    ("指定楼中楼", "replies"),
]

_SORT_OPTIONS: list[tuple[str, str]] = [
    ("最新", CommentSort.NEWEST.value),
    ("热门", CommentSort.HOT.value),
]

_FIELDS_OPTIONS: list[tuple[str, str]] = [
    ("精简字段", CommentFields.LEAN.value),
    ("完整原始字段", CommentFields.FULL.value),
]

_CONFLICT_OPTIONS: list[tuple[str, str]] = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("自动重命名", ConflictPolicy.RENAME.value),
]


class CommentsView(VerticalScroll):
    """Borderless single-column comment export view."""

    class StartComments(Message):
        def __init__(self, *, target: str, request: CommentRequest) -> None:
            super().__init__()
            self.target = target
            self.request = request

    def __init__(self, config: AppConfig, *, id: Optional[str] = "comments-view") -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config

    def compose(self) -> ComposeResult:
        with Vertical(classes="stage-column"):
            yield Static(Text("导出评论"), classes="page-title")
            yield Static(
                Text("原子流式写入 UTF-8 JSON（schema_version 2）· 自动去重并剥离嵌套预览"),
                classes="page-subtitle",
            )

            with Vertical(classes="hero-sheet"):
                yield Input(
                    placeholder="粘贴视频链接、分享文本或 BV / AV 号",
                    id="cmt-target",
                )

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row"):
                    yield Static(Text("范围"), classes="option-key")
                    yield PillGroup(_SCOPE_OPTIONS, value="main", id="cmt-scope")

                with Horizontal(classes="option-row", id="cmt-sort-wrap"):
                    yield Static(Text("排序"), classes="option-key")
                    yield PillGroup(
                        _SORT_OPTIONS,
                        value=self._config.comments.sort.value,
                        id="cmt-sort",
                    )

                with Vertical(id="cmt-root-wrap", classes="hidden"):
                    yield Static(
                        Text("主评论 ID（来自主评论 JSON 的 rpid_str）"), classes="sheet-label"
                    )
                    yield Input(placeholder="例如 234567890123", id="cmt-root-id")

                with Vertical(id="cmt-reply-limit-wrap", classes="hidden"):
                    yield Static(
                        Text(
                            f"单条主评楼中楼上限（默认 {DEFAULT_REPLY_LIMIT}；填 0 或留空不限，过多回复耗时较长）"
                        ),
                        classes="sheet-label",
                    )
                    yield Input(
                        value=str(DEFAULT_REPLY_LIMIT),
                        placeholder=f"默认 {DEFAULT_REPLY_LIMIT}，0 或留空不限",
                        id="cmt-reply-limit",
                    )

                with Horizontal(classes="option-row"):
                    yield Static(Text("字段"), classes="option-key")
                    yield PillGroup(
                        _FIELDS_OPTIONS,
                        value=self._config.comments.fields.value,
                        id="cmt-fields",
                    )

                with Horizontal(classes="option-row"):
                    yield Static(Text("冲突"), classes="option-key")
                    yield PillGroup(
                        _CONFLICT_OPTIONS,
                        value=self._config.download.conflict.value,
                        id="cmt-conflict",
                    )

                yield Static(Text("数量上限（留空抓取全部可获取评论）"), classes="sheet-label")
                yield Input(placeholder="留空全部，或填正整数如 100", id="cmt-limit")

            with Horizontal(classes="action-bar"):
                yield Button("▶ 导出 JSON", id="btn-cmt-start", variant="primary", flat=True)
                yield Button("清空", id="btn-cmt-clear", flat=True, classes="ghost")

            with Vertical(id="cmt-result-sheet", classes="feedback-sheet hidden"):
                with Horizontal(classes="feedback-header"):
                    yield Static(Text(""), id="cmt-result-title", classes="feedback-title")
                    yield Button("× 收起", id="btn-cmt-result-close", compact=True, flat=True)
                yield Static(Text(""), id="cmt-result-body")

    def on_mount(self) -> None:
        self._sync_scope_visibility()

    def apply_config(self, config: AppConfig) -> None:
        self._config = config
        self.query_one("#cmt-sort", PillGroup).set_value_silent(config.comments.sort.value)
        self.query_one("#cmt-fields", PillGroup).set_value_silent(config.comments.fields.value)
        self.query_one("#cmt-conflict", PillGroup).set_value_silent(config.download.conflict.value)

    def set_busy(self, busy: bool) -> None:
        self.query_one("#btn-cmt-start", Button).disabled = busy

    def _sync_scope_visibility(self) -> None:
        scope = self.query_one("#cmt-scope", PillGroup).value
        self.query_one("#cmt-sort-wrap", Horizontal).set_class(scope == "replies", "hidden")
        self.query_one("#cmt-root-wrap", Vertical).set_class(scope != "replies", "hidden")
        self.query_one("#cmt-reply-limit-wrap", Vertical).set_class(scope != "tree", "hidden")

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id == "cmt-scope":
            self._sync_scope_visibility()

    def show_result(self, result: TaskResult) -> None:
        sheet = self.query_one("#cmt-result-sheet", Vertical)
        body = Text()
        for idx, art in enumerate(result.artifacts[:6]):
            if idx > 0:
                body.append("\n")
            icon = "↷ " if art.skipped else "✓ "
            body.append(icon, style="dim" if art.skipped else "green")
            body.append(compact_path(art.path))

        if result.status == TaskStatus.SUCCEEDED:
            sheet.set_classes("feedback-sheet ok")
            title = "评论导出完成"
        elif result.status == TaskStatus.PARTIAL:
            sheet.set_classes("feedback-sheet warn")
            title = "部分完成（个别楼中楼抓取失败）"
            if result.error:
                body.append(f"\n\n提示：{sanitize_text(result.error.message)}", style="yellow")
        elif result.status == TaskStatus.SKIPPED:
            sheet.set_classes("feedback-sheet")
            title = "已跳过（文件已存在）"
        elif result.status == TaskStatus.CANCELLED:
            sheet.set_classes("feedback-sheet warn")
            title = "已取消"
            body = Text("已安全取消，未改动已有文件。", style="dim")
        else:
            sheet.set_classes("feedback-sheet err")
            title = "导出失败"
            msg = result.error.message if result.error else "评论导出失败"
            body = Text(sanitize_text(msg), style="red")

        self.query_one("#cmt-result-title", Static).update(Text(title))
        self.query_one("#cmt-result-body", Static).update(body)

    def _submit(self) -> None:
        target = self.query_one("#cmt-target", Input).value.strip()
        target_err = validate_target(target)
        if target_err:
            self.app.notify(target_err, severity="warning")
            self.query_one("#cmt-target", Input).focus()
            return

        scope = self.query_one("#cmt-scope", PillGroup).value
        root_id: Optional[str] = None
        with_replies = scope == "tree"
        reply_limit: Optional[int] = DEFAULT_REPLY_LIMIT
        if scope == "replies":
            raw_root = self.query_one("#cmt-root-id", Input).value.strip()
            root_err = validate_positive_int(raw_root, label="主评论 ID")
            if root_err:
                self.app.notify(root_err, severity="warning")
                self.query_one("#cmt-root-id", Input).focus()
                return
            root_id = raw_root
        elif with_replies:
            raw_rlimit = self.query_one("#cmt-reply-limit", Input).value.strip()
            rlimit_err = validate_non_negative_int(raw_rlimit, label="单条主评回复上限")
            if rlimit_err:
                self.app.notify(rlimit_err, severity="warning")
                self.query_one("#cmt-reply-limit", Input).focus()
                return
            reply_limit = int(raw_rlimit) if (raw_rlimit and int(raw_rlimit) > 0) else None

        raw_limit = self.query_one("#cmt-limit", Input).value.strip()
        limit_err = validate_positive_int(raw_limit, label="数量上限", allow_empty=True)
        if limit_err:
            self.app.notify(limit_err, severity="warning")
            self.query_one("#cmt-limit", Input).focus()
            return
        limit = int(raw_limit) if raw_limit else None

        sort = CommentSort(self.query_one("#cmt-sort", PillGroup).value)
        fields = CommentFields(self.query_one("#cmt-fields", PillGroup).value)
        conflict = ConflictPolicy(self.query_one("#cmt-conflict", PillGroup).value)

        req = CommentRequest(
            root_id=root_id,
            sort=sort,
            limit=limit,
            fields=fields,
            conflict=conflict,
            filename_template=self._config.download.filename_template,
            with_replies=with_replies,
            reply_limit=reply_limit,
        )
        self.post_message(self.StartComments(target=target, request=req))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in {"cmt-target", "cmt-root-id", "cmt-reply-limit", "cmt-limit"}:
            self._submit()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-cmt-start":
            self._submit()
        elif bid == "btn-cmt-clear":
            self.query_one("#cmt-target", Input).value = ""
            self.query_one("#cmt-root-id", Input).value = ""
            self.query_one("#cmt-reply-limit", Input).value = str(DEFAULT_REPLY_LIMIT)
            self.query_one("#cmt-limit", Input).value = ""
            self.query_one("#cmt-result-sheet", Vertical).add_class("hidden")
            self.app.notify("已清空。")
        elif bid == "btn-cmt-result-close":
            self.query_one("#cmt-result-sheet", Vertical).add_class("hidden")
        else:
            return
        event.stop()
