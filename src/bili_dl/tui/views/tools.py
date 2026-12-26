"""Borderless editorial toolbox view: cover, AI digest, batch list manifest & metadata."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Input, Static

from ...core.config import AppConfig
from ...core.models import (
    ArtifactKind,
    CommentDepth,
    ConflictPolicy,
    CoverRequest,
    DigestRequest,
    ListRequest,
    TaskResult,
    TaskStatus,
)
from ...targets.resolver import VideoMeta
from ..runner import (
    compact_path,
    format_video_meta,
    sanitize_text,
    validate_list_target,
    validate_target,
)
from ..widgets.pills import PillGroup

_CONFLICT_OPTIONS: list[tuple[str, str]] = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("自动重命名", ConflictPolicy.RENAME.value),
]

_DIGEST_DEPTH_OPTIONS: list[tuple[str, str]] = [
    ("不拉评论", CommentDepth.NONE.value),
    ("简略 20条", CommentDepth.BRIEF.value),
    ("标准 20+热评楼中楼", CommentDepth.STANDARD.value),
    ("深入 50+热评楼中楼", CommentDepth.DEEP.value),
]

_LIST_LIMIT_OPTIONS: list[tuple[str, str]] = [
    ("30 条", "30"),
    ("100 条", "100"),
    ("300 条", "300"),
]


class ToolsView(VerticalScroll):
    """Lightweight standalone utility stage for cover extraction, digest JSON & metadata lookup."""

    class InspectVideo(Message):
        def __init__(self, *, target: str) -> None:
            super().__init__()
            self.target = target

    class SaveCover(Message):
        def __init__(self, *, target: str, request: CoverRequest) -> None:
            super().__init__()
            self.target = target
            self.request = request

    class ExportDigest(Message):
        def __init__(self, *, target: str, request: DigestRequest) -> None:
            super().__init__()
            self.target = target
            self.request = request

    class ExportList(Message):
        def __init__(self, *, target: str, request: ListRequest) -> None:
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
                    placeholder="粘贴视频链接 / BV 号，或合集 / 收藏夹 / UP 主空间链接",
                    id="tools-target",
                )

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row"):
                    yield Static(Text("冲突"), classes="option-key")
                    yield PillGroup(
                        _CONFLICT_OPTIONS,
                        value=self._config.download.conflict.value,
                        id="tools-conflict",
                    )
                with Horizontal(classes="option-row"):
                    yield Static(Text("摘要评论"), classes="option-key")
                    yield PillGroup(
                        _DIGEST_DEPTH_OPTIONS,
                        value=CommentDepth.STANDARD.value,
                        id="tools-digest-depth",
                    )
                with Horizontal(classes="option-row-last"):
                    yield Static(Text("清单上限"), classes="option-key")
                    yield PillGroup(
                        _LIST_LIMIT_OPTIONS,
                        value="100",
                        id="tools-list-limit",
                    )

            with Horizontal(classes="action-bar"):
                yield Button("保存封面", id="btn-tools-cover", variant="primary", flat=True)
                yield Button("AI 摘要", id="btn-tools-digest", flat=True)
                yield Button("批量清单", id="btn-tools-list", flat=True)
                yield Button("视频信息", id="btn-tools-info", flat=True)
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
            Text(f"封面图、AI 摘要 (.md) 与批量清单 (.txt) 保存至 {out_dir}", style="dim")
        )
        if sync_controls:
            self.query_one("#tools-conflict", PillGroup).set_value_silent(
                config.download.conflict.value
            )

    def set_busy(self, busy: bool) -> None:
        for btn_id in (
            "#btn-tools-cover",
            "#btn-tools-digest",
            "#btn-tools-list",
            "#btn-tools-info",
        ):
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
        self.show_task_result(result, subject="封面")

    def show_task_result(self, result: TaskResult, *, subject: str = "封面") -> None:
        if any(art.kind == ArtifactKind.DIGEST for art in result.artifacts):
            subject = "摘要"
        elif any(art.kind == ArtifactKind.LIST for art in result.artifacts):
            subject = "清单"
        body = Text()
        for idx, art in enumerate(result.artifacts[:4]):
            if idx > 0:
                body.append("\n")
            icon = "↷ " if art.skipped else "✓ "
            body.append(icon, style="dim" if art.skipped else "green")
            body.append(compact_path(art.path))
            if art.kind == ArtifactKind.DIGEST and art.metadata and not art.skipped:
                tracks = art.metadata.get("subtitle_tracks", 0)
                comments = art.metadata.get("comments_fetched", 0)
                body.append(f"  （字幕 {tracks} 轨 · 评论 {comments} 条）", style="dim")
            elif art.kind == ArtifactKind.LIST and art.metadata:
                valid = art.metadata.get("valid_count", 0)
                invalid = art.metadata.get("invalid_count", 0)
                detail = f"有效 {valid} 条"
                if invalid:
                    detail += f" · 已注释失效 {invalid} 条"
                body.append(f"  （{detail}，可直接导入批量页）", style="dim")

        if result.warnings:
            for warn in result.warnings[:3]:
                body.append(f"\n! {sanitize_text(warn.message)}", style="yellow")

        if result.status == TaskStatus.SUCCEEDED:
            self._show_sheet(f"{subject}保存完成", body, tone="ok")
        elif result.status == TaskStatus.SKIPPED:
            self._show_sheet(f"已跳过（{subject}已存在）", body)
        elif result.status == TaskStatus.CANCELLED:
            self._show_sheet("已取消", Text("已安全取消。", style="dim"), tone="warn")
        else:
            msg = result.error.message if result.error else f"{subject}任务失败"
            self._show_sheet(
                f"{subject}保存失败", Text(sanitize_text(msg), style="red"), tone="err"
            )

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

    def _submit_digest(self) -> None:
        target = self._validated_target()
        if target is None:
            return
        conflict = ConflictPolicy(self.query_one("#tools-conflict", PillGroup).value)
        depth = CommentDepth(self.query_one("#tools-digest-depth", PillGroup).value)
        req = DigestRequest(
            comment_depth=depth,
            languages=self._config.subtitles.languages,
            conflict=conflict,
            filename_template=self._config.download.filename_template,
        )
        self.post_message(self.ExportDigest(target=target, request=req))

    def _validated_list_target(self) -> Optional[str]:
        target = self.query_one("#tools-target", Input).value.strip()
        err = validate_list_target(target)
        if err:
            self.app.notify(err, severity="warning")
            self.query_one("#tools-target", Input).focus()
            return None
        return target

    def _submit_list(self) -> None:
        target = self._validated_list_target()
        if target is None:
            return
        conflict = ConflictPolicy(self.query_one("#tools-conflict", PillGroup).value)
        max_items = int(self.query_one("#tools-list-limit", PillGroup).value)
        req = ListRequest(max_items=max_items, conflict=conflict)
        self.post_message(self.ExportList(target=target, request=req))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "tools-target":
            raw = event.input.value.strip()
            if validate_list_target(raw) is None and validate_target(raw) is not None:
                self._submit_list()
            else:
                self._submit_cover()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-tools-cover":
            self._submit_cover()
        elif bid == "btn-tools-digest":
            self._submit_digest()
        elif bid == "btn-tools-list":
            self._submit_list()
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
