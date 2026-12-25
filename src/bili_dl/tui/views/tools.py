"""Borderless editorial toolbox view: standalone cover extractor and video metadata inspector."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Input, Static

from ...core.config import AppConfig
from ...core.models import ConflictPolicy, CoverRequest, TaskResult, TaskStatus
from ...targets.resolver import VideoMeta
from ..runner import compact_path, format_video_meta, sanitize_text, validate_target
from ..widgets.pills import PillGroup

_CONFLICT_OPTIONS: list[tuple[str, str]] = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("自动重命名", ConflictPolicy.RENAME.value),
]


class ToolsView(VerticalScroll):
    """Lightweight standalone utility stage for cover image extraction & metadata lookup."""

    class InspectVideo(Message):
        def __init__(self, *, target: str) -> None:
            super().__init__()
            self.target = target

    class SaveCover(Message):
        def __init__(self, *, target: str, request: CoverRequest) -> None:
            super().__init__()
            self.target = target
            self.request = request

    def __init__(self, config: AppConfig, *, id: Optional[str] = "tools-view") -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config

    def compose(self) -> ComposeResult:
        with Vertical(classes="stage-column"):
            yield Static(Text("实用工具"), classes="page-title")
            yield Static(Text(""), id="tools-dir-hint", classes="page-subtitle")

            with Vertical(classes="hero-sheet"):
                yield Input(
                    placeholder="粘贴 B 站视频链接、分享文本或 BV / AV 号",
                    id="tools-target",
                )

            with Vertical(classes="surface-sheet"), Horizontal(classes="option-row-last"):
                yield Static(Text("冲突"), classes="option-key")
                yield PillGroup(
                    _CONFLICT_OPTIONS,
                    value=self._config.download.conflict.value,
                    id="tools-conflict",
                )

            with Horizontal(classes="action-bar"):
                yield Button("保存高清封面", id="btn-tools-cover", variant="primary", flat=True)
                yield Button("解析视频信息", id="btn-tools-info", flat=True)
                yield Button("清空", id="btn-tools-clear", flat=True, classes="ghost")

            with Vertical(id="tools-result-sheet", classes="feedback-sheet hidden"):
                with Horizontal(classes="feedback-header"):
                    yield Static(Text(""), id="tools-result-title", classes="feedback-title")
                    yield Button("× 收起", id="btn-tools-result-close", compact=True, flat=True)
                yield Static(Text(""), id="tools-result-body")

    def on_mount(self) -> None:
        self.apply_config(self._config, sync_controls=False)

    def apply_config(self, config: AppConfig, *, sync_controls: bool = True) -> None:
        self._config = config
        out_dir = compact_path(config.resolved_output_dir())
        self.query_one("#tools-dir-hint", Static).update(
            Text(f"高清原图封面保存至 {out_dir}   ·   无 Cookie 公开直拉原图", style="dim")
        )
        if sync_controls:
            self.query_one("#tools-conflict", PillGroup).set_value_silent(
                config.download.conflict.value
            )

    def set_busy(self, busy: bool) -> None:
        for btn_id in ("#btn-tools-cover", "#btn-tools-info"):
            self.query_one(btn_id, Button).disabled = busy

    def _show_sheet(self, title: str, body: Text, *, tone: str = "") -> None:
        sheet = self.query_one("#tools-result-sheet", Vertical)
        sheet.set_classes(f"feedback-sheet {tone}".strip())
        self.query_one("#tools-result-title", Static).update(Text(sanitize_text(title)))
        self.query_one("#tools-result-body", Static).update(body)
        sheet.scroll_visible(animate=False)

    def show_video_meta(self, meta: VideoMeta) -> None:
        body = format_video_meta(meta)
        if meta.cover_url:
            body.append(f"\n\n封面原图：{sanitize_text(meta.cover_url)}", style="dim")
        self._show_sheet("视频完整元信息", body)

    def show_cover_result(self, result: TaskResult) -> None:
        body = Text()
        for idx, art in enumerate(result.artifacts[:4]):
            if idx > 0:
                body.append("\n")
            icon = "↷ " if art.skipped else "✓ "
            body.append(icon, style="dim" if art.skipped else "green")
            body.append(compact_path(art.path))

        if result.status == TaskStatus.SUCCEEDED:
            self._show_sheet("封面保存完成", body, tone="ok")
        elif result.status == TaskStatus.SKIPPED:
            self._show_sheet("已跳过（封面已存在）", body)
        elif result.status == TaskStatus.CANCELLED:
            self._show_sheet("已取消", Text("已安全取消。", style="dim"), tone="warn")
        else:
            msg = result.error.message if result.error else "封面下载失败"
            self._show_sheet("封面下载失败", Text(sanitize_text(msg), style="red"), tone="err")

    def _validated_target(self) -> Optional[str]:
        target = self.query_one("#tools-target", Input).value.strip()
        err = validate_target(target)
        if err:
            self.app.notify(err, severity="warning")
            self.query_one("#tools-target", Input).focus()
            return None
        return target

    def _submit_cover(self) -> None:
        target = self._validated_target()
        if target is None:
            return
        conflict = ConflictPolicy(self.query_one("#tools-conflict", PillGroup).value)
        req = CoverRequest(
            conflict=conflict,
            filename_template=self._config.download.filename_template,
        )
        self.post_message(self.SaveCover(target=target, request=req))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "tools-target":
            self._submit_cover()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-tools-cover":
            self._submit_cover()
        elif bid == "btn-tools-info":
            target = self._validated_target()
            if target is not None:
                self.post_message(self.InspectVideo(target=target))
        elif bid == "btn-tools-clear":
            self.query_one("#tools-target", Input).value = ""
            self.query_one("#tools-result-sheet", Vertical).add_class("hidden")
            self.app.notify("已清空。")
        elif bid == "btn-tools-result-close":
            self.query_one("#tools-result-sheet", Vertical).add_class("hidden")
        else:
            return
        event.stop()
