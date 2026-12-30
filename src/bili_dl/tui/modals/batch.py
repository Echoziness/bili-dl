"""Unified Batch & List extraction modal (Stage 2 progressive disclosure)."""

from __future__ import annotations

from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static, TextArea

from ...content.search import SearchResult
from ...core.config import AppConfig
from ...core.errors import BiliError
from ...core.models import (
    BatchResult,
    ConflictPolicy,
    MediaMode,
    SearchRequest,
    SearchType,
    TaskRequest,
    TaskStatus,
)
from ...core.paths import expand_path
from ...core.requests import RequestDefaults
from ...targets.resolver import BatchManifest, parse_batch_manifest, read_batch_manifest
from ..runner import sanitize_text, validate_scope_target
from ..widgets.pills import PillGroup

_LIST_LIMIT_OPTIONS = [("30 条", "30"), ("100 条", "100"), ("300 条", "300")]
_BATCH_ACTION_OPTIONS = [
    ("视频", "video"),
    ("音频", "audio"),
    ("视+音", "all"),
    ("字幕", "subtitle"),
    ("文稿", "digest"),
    ("封面", "cover"),
    ("评论", "comments"),
]
_CONFLICT_OPTIONS = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("重命名", ConflictPolicy.RENAME.value),
]
_STATUS_BADGE = {
    TaskStatus.SUCCEEDED: ("✓ 成功", "green"),
    TaskStatus.SKIPPED: ("↷ 跳过", "dim"),
    TaskStatus.PARTIAL: ("⚠ 部分", "yellow"),
    TaskStatus.CANCELLED: ("◌ 取消", "yellow"),
    TaskStatus.FAILED: ("✕ 失败", "red"),
}


class BatchModal(ModalScreen[None]):
    """Modal combining list extraction (collection/favorite/UP) with full-capability batch queue."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close_or_cancel", "关闭/取消", priority=True),
    ]

    class FetchScopeRequested(Message):
        def __init__(self, target: str, request: SearchRequest) -> None:
            super().__init__()
            self.target, self.request = target, request

    class SaveScopeRequested(Message):
        def __init__(
            self,
            *,
            target: str,
            request: SearchRequest,
            cached_result: Optional[SearchResult] = None,
        ) -> None:
            super().__init__()
            self.target, self.request, self.cached_result = target, request, cached_result

    class StartBatchRequested(Message):
        def __init__(self, *, targets: list[str], action_label: str, request: TaskRequest) -> None:
            super().__init__()
            self.targets, self.action_label, self.request = targets, action_label, request

    class CancelRequested(Message):
        """User cancelled the running batch/list task from inside the modal."""

    def __init__(
        self,
        config: AppConfig,
        *,
        embed_metadata: bool = True,
        initial_list_url: str = "",
        initial_targets_text: str = "",
        auto_extract: bool = False,
        busy: bool = False,
    ) -> None:
        super().__init__()
        self._config = config
        self._embed_metadata = embed_metadata
        self._initial_list_url = initial_list_url
        self._initial_targets_text = initial_targets_text
        self._auto_extract = auto_extract
        self._busy = busy
        self._failed_targets: tuple[str, ...] = ()
        self._last_subdir: Optional[str] = None
        self._cached_result: Optional[SearchResult] = None
        self._cached_result_key: Optional[tuple[str, str, int]] = None

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="sheet-modal"):
            with Horizontal(classes="sheet-modal-header"):
                yield Static(Text("批量与清单"), classes="modal-title")
                yield Button("×", id="btn-batch-close", compact=True, flat=True)
            yield Static(
                Text("粘贴合集/收藏夹/UP 空间一键提取到队列，或直接多行粘贴 BV 号批量处理"),
                classes="sheet-subtitle",
            )

            with Vertical(classes="surface-sheet"):
                yield Static(
                    Text("从合集 / 收藏夹 / 稍后再看 / UP 空间提取"), classes="sheet-label"
                )
                with Horizontal(classes="row-inline"):
                    yield Input(
                        value=self._initial_list_url,
                        placeholder="粘贴范围链接、ml 收藏夹号、watchlater 或 UP UID",
                        id="batch-list-url",
                    )
                    yield Button("提取到队列", id="btn-list-fetch", variant="primary", flat=True)
                    yield Button("另存 .txt", id="btn-list-save", flat=True)
                yield Input(
                    placeholder="可选：仅保留包含该关键词的标题（留空提取全部）",
                    id="batch-scope-keyword",
                )
                with Horizontal(classes="option-row-last field-gap"):
                    yield Static(Text("提取上限"), classes="option-key")
                    yield PillGroup(_LIST_LIMIT_OPTIONS, value="100", id="batch-list-limit")

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="row-inline"):
                    yield Input(
                        placeholder="或从本地 UTF-8 清单文件导入（如 ./urls.txt）", id="batch-file"
                    )
                    yield Button("读取文件", id="btn-batch-load", flat=True)
                yield TextArea(
                    self._initial_targets_text,
                    placeholder="每行一个视频链接或 BV / AV 号（# 开头注释行自动忽略）",
                    soft_wrap=True,
                    id="batch-targets",
                )
                with Horizontal(classes="option-row field-gap"):
                    yield Static(Text("执行动作"), classes="option-key")
                    yield PillGroup(
                        _BATCH_ACTION_OPTIONS,
                        value=self._config.download.mode.value,
                        id="batch-action",
                    )
                with Horizontal(classes="option-row-last"):
                    yield Static(Text("冲突策略"), classes="option-key")
                    yield PillGroup(
                        _CONFLICT_OPTIONS,
                        value=self._config.download.conflict.value,
                        id="batch-conflict",
                    )

            with Horizontal(id="batch-live-row", classes="hidden"):
                yield Static(Text(""), id="batch-live-status")
                yield Button(
                    "取消", id="btn-batch-cancel", variant="error", compact=True, flat=True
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
                yield Button("关闭 (Esc)", id="btn-batch-done", flat=True, classes="ghost")

            with Vertical(id="batch-result-section", classes="hidden"):
                yield Static(Text("执行结果"), classes="sheet-label")
                yield DataTable(id="batch-table", zebra_stripes=True, cursor_type="row")

    def on_mount(self) -> None:
        self.query_one("#batch-table", DataTable).add_columns("#", "目标", "状态", "产物", "说明")
        self.set_busy(self._busy)
        if self._auto_extract and self._initial_list_url:
            self._trigger_list(save=False)
        else:
            self.query_one("#batch-list-url", Input).focus()

    def set_busy(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        for bid in ("btn-list-fetch", "btn-list-save", "btn-batch-load", "btn-batch-start"):
            self.query_one(f"#{bid}", Button).disabled = busy
        self.query_one("#btn-batch-retry-failed", Button).disabled = (
            busy or not self._failed_targets
        )
        self.query_one("#batch-live-row", Horizontal).set_class(not busy, "hidden")
        if busy and status_text:
            self.update_live_status(status_text)

    def update_live_status(self, message: str) -> None:
        self.query_one("#batch-live-status", Static).update(Text(sanitize_text(message)))

    def apply_fetched_result(self, target: str, result: SearchResult) -> None:
        limit = int(self.query_one("#batch-list-limit", PillGroup).value)
        keyword = self.query_one("#batch-scope-keyword", Input).value.strip()
        self._cached_result, self._cached_result_key = result, (target, keyword, limit)
        self.query_one("#batch-targets", TextArea).load_text(result.to_manifest())
        self.app.notify(f"已提取 {result.valid_count} 条有效视频到批量队列。")

    def show_batch_result(self, batch: BatchResult) -> None:
        self._failed_targets = batch.failed_targets
        self.query_one("#batch-result-section", Vertical).remove_class("hidden")
        table = self.query_one("#batch-table", DataTable)
        table.clear()
        for idx, item in enumerate(batch.items, 1):
            label, style = _STATUS_BADGE.get(item.status, (item.status.value, ""))
            table.add_row(
                str(idx),
                sanitize_text(item.target),
                Text(label, style=style),
                str(len(item.artifacts)),
                sanitize_text(item.error.message if item.error else ""),
            )
        retry_btn = self.query_one("#btn-batch-retry-failed", Button)
        has_failed = bool(self._failed_targets)
        retry_btn.label = (
            f"↻ 仅重试失败项 ({len(self._failed_targets)})" if has_failed else "↻ 仅重试失败项"
        )
        retry_btn.disabled = self._busy or not has_failed
        retry_btn.set_class(not has_failed, "hidden")

    def _trigger_list(self, *, save: bool) -> None:
        target = self.query_one("#batch-list-url", Input).value.strip()
        if err := validate_scope_target(target):
            self.app.notify(err, severity="warning")
            self.query_one("#batch-list-url", Input).focus()
            return
        keyword = self.query_one("#batch-scope-keyword", Input).value.strip()
        max_items = int(self.query_one("#batch-list-limit", PillGroup).value)
        req = RequestDefaults(self._config).search(
            scope=target,
            keyword=keyword,
            search_type=SearchType.VIDEO,
            max_items=max_items,
            conflict=ConflictPolicy(self.query_one("#batch-conflict", PillGroup).value),
        )
        if save:
            cached = (
                self._cached_result
                if self._cached_result_key == (target, keyword, max_items)
                else None
            )
            self.post_message(
                self.SaveScopeRequested(target=target, request=req, cached_result=cached)
            )
        else:
            self.post_message(self.FetchScopeRequested(target, req))

    def _load_file(self) -> None:
        raw_path = self.query_one("#batch-file", Input).value.strip()
        if not raw_path:
            self.app.notify("请先输入批量文件路径。", severity="warning")
            return
        try:
            manifest = read_batch_manifest(expand_path(raw_path))
        except BiliError as exc:
            self.app.notify(exc.message, severity="error")
            return
        if not manifest.targets:
            self.app.notify("文件中没有有效链接。", severity="warning")
            return
        self.query_one("#batch-targets", TextArea).load_text(manifest.to_text())
        self.app.notify(f"已读取 {len(manifest.targets)} 条目标链接。")

    def _dispatch_targets(self, targets: list[str], *, subdir: Optional[str] = None) -> None:
        if not targets:
            self.app.notify("请先提取列表、粘贴链接或读取批量文件。", severity="warning")
            return
        self._last_subdir = subdir
        action = self.query_one("#batch-action", PillGroup).value
        conflict = ConflictPolicy(self.query_one("#batch-conflict", PillGroup).value)
        labels = {
            "comments": "评论",
            "digest": "视频文稿",
            "cover": "封面",
            "subtitle": "字幕",
        }
        defaults = RequestDefaults(self._config)
        req: TaskRequest
        if action in {"video", "audio", "all"}:
            req = defaults.media(
                mode=MediaMode(action),
                conflict=conflict,
                embed_metadata=self._embed_metadata,
                subdir=subdir,
            )
        elif action == "subtitle":
            req = defaults.subtitle(conflict=conflict, subdir=subdir)
        elif action == "cover":
            req = defaults.cover(conflict=conflict, subdir=subdir)
        elif action == "digest":
            req = defaults.digest(conflict=conflict, subdir=subdir)
        else:
            req = defaults.comments(conflict=conflict, subdir=subdir)
        self.post_message(
            self.StartBatchRequested(
                targets=targets, action_label=labels.get(action, action), request=req
            )
        )

    def action_close_or_cancel(self) -> None:
        if self._busy:
            self.post_message(self.CancelRequested())
            return
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in {"batch-list-url", "batch-scope-keyword"}:
            self._trigger_list(save=False)
            event.stop()
        elif event.input.id == "batch-file":
            self._load_file()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-list-fetch":
            self._trigger_list(save=False)
        elif bid == "btn-list-save":
            self._trigger_list(save=True)
        elif bid == "btn-batch-load":
            self._load_file()
        elif bid == "btn-batch-start":
            manifest = parse_batch_manifest(self.query_one("#batch-targets", TextArea).text)
            self._dispatch_targets(list(manifest.targets), subdir=manifest.subdir)
        elif bid == "btn-batch-retry-failed" and self._failed_targets:
            failed = list(self._failed_targets)
            text = BatchManifest(targets=tuple(failed), subdir=self._last_subdir).to_text()
            self.query_one("#batch-targets", TextArea).load_text(text)
            self._dispatch_targets(failed, subdir=self._last_subdir)
        elif bid == "btn-batch-clear":
            self.query_one("#batch-targets", TextArea).load_text("")
            self.query_one("#batch-table", DataTable).clear()
            self.query_one("#batch-result-section", Vertical).add_class("hidden")
            self._failed_targets = ()
            retry_btn = self.query_one("#btn-batch-retry-failed", Button)
            retry_btn.label, retry_btn.disabled = "↻ 仅重试失败项", True
            retry_btn.add_class("hidden")
        elif bid == "btn-batch-cancel":
            self.post_message(self.CancelRequested())
        elif bid in {"btn-batch-close", "btn-batch-done"}:
            self.action_close_or_cancel()
        else:
            return
        event.stop()
