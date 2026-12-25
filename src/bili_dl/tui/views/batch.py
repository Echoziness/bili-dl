"""Borderless editorial batch view with multi-line paste, file import, and retry-failed table."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, DataTable, Input, Static, TextArea

from ...core.config import AppConfig
from ...core.errors import BiliError
from ...core.models import (
    BatchResult,
    CommentRequest,
    ConflictPolicy,
    MediaMode,
    MediaRequest,
    SubtitleRequest,
    TaskStatus,
)
from ...core.paths import expand_path
from ...targets.resolver import read_batch_file
from ..runner import parse_batch_lines, sanitize_text
from ..widgets.pills import PillGroup

_BATCH_TYPE_OPTIONS: list[tuple[str, str]] = [
    ("下载媒体 / 字幕", "media"),
    ("导出主评论", "comments"),
]

_MODE_OPTIONS: list[tuple[str, str]] = [
    ("视 + 音", MediaMode.ALL.value),
    ("仅视频", MediaMode.VIDEO.value),
    ("仅音频", MediaMode.AUDIO.value),
    ("仅字幕", MediaMode.SUBTITLE.value),
]

_CONFLICT_OPTIONS: list[tuple[str, str]] = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("自动重命名", ConflictPolicy.RENAME.value),
]

_STATUS_BADGE: dict[TaskStatus, tuple[str, str]] = {
    TaskStatus.SUCCEEDED: ("✓ 成功", "green"),
    TaskStatus.SKIPPED: ("↷ 跳过", "dim"),
    TaskStatus.PARTIAL: ("⚠ 部分", "yellow"),
    TaskStatus.CANCELLED: ("◌ 取消", "yellow"),
    TaskStatus.FAILED: ("✕ 失败", "red"),
}


class BatchView(VerticalScroll):
    """Multi-target batch runner with progressive result table disclosure."""

    class StartBatch(Message):
        def __init__(
            self,
            *,
            targets: list[str],
            media_request: Optional[MediaRequest] = None,
            subtitle_request: Optional[SubtitleRequest] = None,
            comment_request: Optional[CommentRequest] = None,
        ) -> None:
            super().__init__()
            self.targets = targets
            self.media_request = media_request
            self.subtitle_request = subtitle_request
            self.comment_request = comment_request

    def __init__(self, config: AppConfig, *, id: Optional[str] = "batch-view") -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config
        self._failed_targets: tuple[str, ...] = ()

    def compose(self) -> ComposeResult:
        with Vertical(classes="stage-column"):
            yield Static(Text("批量任务"), classes="page-title")
            yield Static(
                Text("直接多行粘贴链接，或从 UTF-8 文本文件导入 · 失败项可一键单独重试"),
                classes="page-subtitle",
            )

            with Vertical(classes="hero-sheet"):
                with Horizontal(classes="row-inline"):
                    yield Input(
                        placeholder="从清单文件导入（可选），例如 ./urls.txt",
                        id="batch-file",
                    )
                    yield Button("读取文件", id="btn-batch-load", flat=True)
                yield TextArea(
                    "",
                    placeholder="每行一个 B 站链接、分享文本或 BV / AV 号（# 开头自动忽略）",
                    soft_wrap=True,
                    id="batch-targets",
                )

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row"):
                    yield Static(Text("类型"), classes="option-key")
                    yield PillGroup(_BATCH_TYPE_OPTIONS, value="media", id="batch-type")

                with Horizontal(classes="option-row", id="batch-media-mode-wrap"):
                    yield Static(Text("内容"), classes="option-key")
                    yield PillGroup(
                        _MODE_OPTIONS,
                        value=self._config.download.mode.value,
                        id="batch-mode",
                    )

                with Horizontal(classes="option-row-last"):
                    yield Static(Text("冲突"), classes="option-key")
                    yield PillGroup(
                        _CONFLICT_OPTIONS,
                        value=self._config.download.conflict.value,
                        id="batch-conflict",
                    )

            with Horizontal(classes="action-bar"):
                yield Button("▶ 开始批量", id="btn-batch-start", variant="primary", flat=True)
                yield Button(
                    "↻ 仅重试失败项",
                    id="btn-batch-retry-failed",
                    variant="warning",
                    flat=True,
                    disabled=True,
                    classes="hidden",
                )
                yield Button("清空", id="btn-batch-clear", flat=True, classes="ghost")

            with Vertical(id="batch-result-section", classes="hidden"):
                yield Static(Text("执行结果"), classes="sheet-label")
                yield DataTable(id="batch-table", zebra_stripes=True, cursor_type="row")

    def on_mount(self) -> None:
        table = self.query_one("#batch-table", DataTable)
        table.add_columns("#", "目标", "状态", "产物", "说明")
        self._sync_type_visibility()

    def apply_config(self, config: AppConfig) -> None:
        self._config = config
        self.query_one("#batch-mode", PillGroup).set_value_silent(config.download.mode.value)
        self.query_one("#batch-conflict", PillGroup).set_value_silent(
            config.download.conflict.value
        )

    def set_busy(self, busy: bool) -> None:
        self.query_one("#btn-batch-start", Button).disabled = busy
        self.query_one("#btn-batch-load", Button).disabled = busy
        retry_btn = self.query_one("#btn-batch-retry-failed", Button)
        retry_btn.disabled = busy or not self._failed_targets

    def _sync_type_visibility(self) -> None:
        task_type = self.query_one("#batch-type", PillGroup).value
        self.query_one("#batch-media-mode-wrap", Horizontal).set_class(
            task_type != "media", "hidden"
        )

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id == "batch-type":
            self._sync_type_visibility()

    def show_batch_result(self, batch: BatchResult) -> None:
        self._failed_targets = batch.failed_targets
        self.query_one("#batch-result-section", Vertical).remove_class("hidden")
        table = self.query_one("#batch-table", DataTable)
        table.clear()
        for idx, item in enumerate(batch.items, 1):
            label, style = _STATUS_BADGE.get(item.status, (item.status.value, ""))
            note = item.error.message if item.error else ""
            table.add_row(
                str(idx),
                sanitize_text(item.target),
                Text(label, style=style),
                str(len(item.artifacts)),
                sanitize_text(note),
            )
        retry_btn = self.query_one("#btn-batch-retry-failed", Button)
        if self._failed_targets:
            retry_btn.label = f"↻ 仅重试失败项 ({len(self._failed_targets)})"
            retry_btn.disabled = False
            retry_btn.remove_class("hidden")
        else:
            retry_btn.label = "↻ 仅重试失败项"
            retry_btn.disabled = True
            retry_btn.add_class("hidden")

    def _load_file(self) -> None:
        raw_path = self.query_one("#batch-file", Input).value.strip()
        if not raw_path:
            self.app.notify("请先输入批量文件路径。", severity="warning")
            return
        try:
            targets = read_batch_file(expand_path(raw_path))
        except BiliError as exc:
            self.app.notify(exc.message, severity="error")
            return
        if not targets:
            self.app.notify("文件中没有有效链接。", severity="warning")
            return
        self.query_one("#batch-targets", TextArea).load_text("\n".join(targets))
        self.app.notify(f"已读取 {len(targets)} 条目标链接。")

    def _dispatch_targets(self, targets: list[str]) -> None:
        if not targets:
            self.app.notify("请先粘贴目标链接或读取批量文件。", severity="warning")
            return

        task_type = self.query_one("#batch-type", PillGroup).value
        conflict = ConflictPolicy(self.query_one("#batch-conflict", PillGroup).value)
        if task_type == "comments":
            cmt_req = CommentRequest(
                sort=self._config.comments.sort,
                fields=self._config.comments.fields,
                conflict=conflict,
                filename_template=self._config.download.filename_template,
            )
            self.post_message(self.StartBatch(targets=targets, comment_request=cmt_req))
            return

        mode = MediaMode(self.query_one("#batch-mode", PillGroup).value)
        if mode == MediaMode.SUBTITLE:
            sub_req = SubtitleRequest(
                languages=self._config.subtitles.languages,
                conflict=conflict,
                filename_template=self._config.download.filename_template,
            )
            self.post_message(self.StartBatch(targets=targets, subtitle_request=sub_req))
            return

        media_req = MediaRequest(
            mode=mode,
            conflict=conflict,
            quality=self._config.download.quality,
            vcodec=self._config.download.vcodec,
            acodec=self._config.download.acodec,
            filename_template=self._config.download.filename_template,
        )
        self.post_message(self.StartBatch(targets=targets, media_request=media_req))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-batch-load":
            self._load_file()
        elif bid == "btn-batch-start":
            targets = parse_batch_lines(self.query_one("#batch-targets", TextArea).text)
            self._dispatch_targets(targets)
        elif bid == "btn-batch-retry-failed":
            if self._failed_targets:
                failed = list(self._failed_targets)
                self.query_one("#batch-targets", TextArea).load_text("\n".join(failed))
                self._dispatch_targets(failed)
        elif bid == "btn-batch-clear":
            self.query_one("#batch-targets", TextArea).load_text("")
            self.query_one("#batch-table", DataTable).clear()
            self.query_one("#batch-result-section", Vertical).add_class("hidden")
            self._failed_targets = ()
            retry_btn = self.query_one("#btn-batch-retry-failed", Button)
            retry_btn.label = "↻ 仅重试失败项"
            retry_btn.disabled = True
            retry_btn.add_class("hidden")
        else:
            return
        event.stop()
