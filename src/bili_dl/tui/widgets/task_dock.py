"""Player-style bottom task dock + collapsible log drawer (zero empty monitor clutter when idle)."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, ProgressBar, RichLog, Static

from ...core.events import (
    STAGE_LABELS,
    ArtifactEvent,
    Event,
    ProgressEvent,
    StageEvent,
    WarningEvent,
)
from ...core.models import BatchResult, TaskResult, TaskStatus
from ..runner import (
    compact_path,
    format_bytes,
    format_duration,
    format_speed,
    sanitize_text,
)

_STAGE_LABELS = STAGE_LABELS


class TaskDock(Vertical):
    """Hidden-when-idle bottom activity bar with on-demand slide-open log drawer."""

    class CancelRequested(Message):
        """Posted when the user cancels the active task from the dock."""

    def __init__(self, *, id: Optional[str] = "task-dock") -> None:
        super().__init__(id=id)
        self._running = False
        self._queued_count = 0
        self._current_title = ""
        self._last_progress_paint = 0.0
        self._log_open = False

    def compose(self) -> ComposeResult:
        with Vertical(id="log-drawer", classes="hidden"):
            with Horizontal(id="log-drawer-header"):
                yield Static(Text("活动日志", style="bold"), id="log-drawer-title")
                yield Button("清空", id="btn-log-clear", compact=True, flat=True)
                yield Button("收起", id="btn-log-close", compact=True, flat=True)
            yield RichLog(
                id="task-log",
                max_lines=400,
                min_width=20,
                wrap=True,
                highlight=False,
                markup=False,
                auto_scroll=True,
            )

        with Vertical(id="dock-bar", classes="hidden"):
            with Horizontal(id="dock-top-row"):
                yield Static(Text(""), id="dock-title", classes="dock-status-running")
                yield Static(Text(""), id="dock-metrics", classes="dock-metrics")
                yield Button("日志", id="btn-dock-log", compact=True, flat=True)
                yield Button(
                    "取消",
                    id="btn-cancel-task",
                    variant="error",
                    compact=True,
                    flat=True,
                    classes="hidden",
                )
                yield Button("×", id="btn-dock-dismiss", compact=True, flat=True, classes="hidden")
            yield ProgressBar(total=100, show_eta=False, id="task-progress")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-cancel-task":
            self.post_message(self.CancelRequested())
        elif bid == "btn-dock-log":
            self.toggle_log_drawer()
        elif bid == "btn-log-close":
            self.set_log_drawer(False)
        elif bid == "btn-log-clear":
            self.query_one("#task-log", RichLog).clear()
        elif bid == "btn-dock-dismiss":
            if not self._running:
                self.query_one("#dock-bar", Vertical).add_class("hidden")
        else:
            return
        event.stop()

    def toggle_log_drawer(self) -> None:
        self.set_log_drawer(not self._log_open)

    def set_log_drawer(self, visible: bool) -> None:
        self._log_open = visible
        self.query_one("#log-drawer", Vertical).set_class(not visible, "hidden")

    def _now(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def log_line(self, message: str, *, style: str = "") -> None:
        log = self.query_one("#task-log", RichLog)
        line = Text()
        line.append(f"{self._now()}  ", style="dim")
        line.append(sanitize_text(message), style=style)
        log.write(line)

    def _set_dock_state(self, state_cls: str, title: str, metrics: str = "") -> None:
        bar = self.query_one("#dock-bar", Vertical)
        bar.set_classes(state_cls)
        title_widget = self.query_one("#dock-title", Static)
        title_widget.set_classes(f"dock-status-{state_cls}")
        title_widget.update(Text(sanitize_text(title)))
        self.query_one("#dock-metrics", Static).update(Text(sanitize_text(metrics)))

    def _format_title(self, base: str) -> str:
        if self._queued_count > 0:
            return f"{base}  [排队 +{self._queued_count}]"
        return base

    def update_queued_count(self, count: int) -> None:
        self._queued_count = max(0, count)
        if self._running and self._current_title:
            self.query_one("#dock-title", Static).update(
                Text(sanitize_text(self._format_title(self._current_title)))
            )

    def begin_task(self, label: str, *, queued: int = 0) -> None:
        self._running = True
        self._queued_count = max(0, queued)
        self._last_progress_paint = 0.0
        clean = sanitize_text(label)
        self._current_title = f"⟳  {clean}"
        self._set_dock_state("running", self._format_title(self._current_title), "准备中...")
        self.query_one("#btn-cancel-task", Button).remove_class("hidden")
        self.query_one("#btn-cancel-task", Button).disabled = False
        self.query_one("#btn-dock-dismiss", Button).add_class("hidden")
        progress = self.query_one("#task-progress", ProgressBar)
        progress.remove_class("hidden")
        progress.update(total=None, progress=0)
        self.log_line(f"开始任务：{clean}", style="bold")

    def mark_cancelling(self) -> None:
        if not self._running:
            return
        self._set_dock_state("warning", "◌  正在安全取消...", "等待当前阶段收尾")
        self.query_one("#btn-cancel-task", Button).disabled = True
        self.log_line("已发送取消信号，等待安全收尾...", style="yellow")

    def handle_event(self, event: Event) -> None:
        if isinstance(event, StageEvent):
            stage_text = _STAGE_LABELS.get(event.stage, event.stage)
            detail = sanitize_text(event.detail)
            self._current_title = f"⟳  {stage_text}" + (f" · {detail}" if detail else "")
            self.query_one("#dock-title", Static).update(
                Text(self._format_title(self._current_title))
            )
            self.log_line(f"[{stage_text}] {detail}")
            return

        if isinstance(event, WarningEvent):
            self.log_line(f"[警告] {event.message}", style="yellow")
            return

        if isinstance(event, ArtifactEvent):
            tag = "已跳过" if event.artifact.skipped else "已保存"
            style = "dim" if event.artifact.skipped else "green"
            self.log_line(
                f"[{tag}] ({event.artifact.kind.value}) {compact_path(event.artifact.path)}",
                style=style,
            )
            return

        if isinstance(event, ProgressEvent):
            now = time.monotonic()
            is_complete = event.total is not None and event.completed >= event.total
            if not is_complete and (now - self._last_progress_paint) < 0.05:
                return
            self._last_progress_paint = now
            progress = self.query_one("#task-progress", ProgressBar)
            label = sanitize_text(event.label)
            if event.unit == "bytes":
                if event.total is not None and event.total > 0:
                    progress.update(total=float(event.total), progress=float(event.completed))
                    parts = [f"{label} {format_bytes(event.completed)}/{format_bytes(event.total)}"]
                else:
                    progress.update(total=None)
                    parts = [f"{label} {format_bytes(event.completed)}"]
                speed = format_speed(event.speed)
                if speed:
                    parts.append(speed)
                if event.eta_seconds is not None and event.eta_seconds >= 0:
                    parts.append(f"剩余 {format_duration(event.eta_seconds)}")
                self.query_one("#dock-metrics", Static).update(Text(" · ".join(parts)))
            else:
                progress.update(total=None)
                self.query_one("#dock-metrics", Static).update(
                    Text(f"{label} · 已获取 {event.completed} 条")
                )

    def finish_task(
        self,
        *,
        label: str,
        result: Optional[TaskResult] = None,
        batch: Optional[BatchResult] = None,
        error: Optional[str] = None,
    ) -> None:
        self._running = False
        self.query_one("#btn-cancel-task", Button).add_class("hidden")
        self.query_one("#btn-cancel-task", Button).disabled = True
        self.query_one("#btn-dock-dismiss", Button).remove_class("hidden")
        progress = self.query_one("#task-progress", ProgressBar)
        progress.add_class("hidden")

        if error is not None:
            self._set_dock_state("error", "✕  任务失败", sanitize_text(error))
            self.log_line(f"任务失败：{error}", style="red")
            return

        if batch is not None:
            total = len(batch.items)
            summary = (
                f"成功 {batch.succeeded} · 跳过 {batch.skipped}"
                f" · 部分 {batch.partial} · 失败 {batch.failed}"
            )
            if batch.failed == 0 and batch.partial == 0 and batch.cancelled == 0:
                self._set_dock_state("success", f"✓  批量完成（共 {total} 项）", summary)
                self.log_line(f"批量完成：{summary}", style="green")
            elif batch.cancelled > 0:
                self._set_dock_state("warning", f"◌  批量已取消（共 {total} 项）", summary)
                self.log_line(f"批量取消：{summary}", style="yellow")
            else:
                self._set_dock_state("warning", f"⚠  批量部分完成（共 {total} 项）", summary)
                self.log_line(f"批量部分完成：{summary}", style="yellow")
            return

        if result is None:
            self.query_one("#dock-bar", Vertical).add_class("hidden")
            return

        if result.status == TaskStatus.SUCCEEDED:
            self._set_dock_state(
                "success",
                f"✓  已完成 · {sanitize_text(label)}",
                f"{len(result.artifacts)} 个产物",
            )
            self.log_line(f"完成：{label}", style="green")
        elif result.status == TaskStatus.SKIPPED:
            self._set_dock_state("running", "↷  已跳过（目标文件已存在）", "conflict = skip")
            self.log_line(f"已跳过：{result.target}", style="dim")
        elif result.status == TaskStatus.PARTIAL:
            msg = result.error.message if result.error else "部分后处理未完成"
            self._set_dock_state("warning", "⚠  部分完成", msg)
            self.log_line(f"部分完成：{msg}", style="yellow")
        elif result.status == TaskStatus.CANCELLED:
            self._set_dock_state("warning", "◌  任务已取消", "未改动已有文件")
            self.log_line(f"已取消：{label}", style="yellow")
        else:
            msg = result.error.message if result.error else "任务执行失败"
            self._set_dock_state("error", "✕  任务失败", msg)
            self.log_line(f"失败：{msg}", style="red")
