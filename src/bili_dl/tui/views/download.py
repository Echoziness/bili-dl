"""Borderless editorial download stage with segmented pill controls and inline preview sheet."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Collapsible, Input, Static, Switch

from ...content.subtitles import SubtitleTrack
from ...core.config import AppConfig
from ...core.models import (
    AudioCodecPreference,
    ConflictPolicy,
    CoverRequest,
    MediaMode,
    MediaRequest,
    QualityPreference,
    SubtitleRequest,
    TaskResult,
    TaskStatus,
    VideoCodecPreference,
)
from ...targets.resolver import PageMeta, VideoMeta
from ..runner import (
    compact_path,
    format_video_meta,
    sanitize_text,
    validate_parts,
    validate_target,
)
from ..widgets.pills import PillGroup

_MODE_OPTIONS: list[tuple[str, str]] = [
    ("视 + 音", MediaMode.ALL.value),
    ("仅视频", MediaMode.VIDEO.value),
    ("仅音频 (无损)", MediaMode.AUDIO.value),
    ("仅字幕", MediaMode.SUBTITLE.value),
]

_QUALITY_OPTIONS: list[tuple[str, str]] = [
    ("最高", QualityPreference.BEST.value),
    ("4K", QualityPreference.UHD_4K.value),
    ("1080P", QualityPreference.FHD_1080.value),
    ("720P", QualityPreference.HD_720.value),
]

_CONFLICT_OPTIONS: list[tuple[str, str]] = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("自动重命名", ConflictPolicy.RENAME.value),
]

_VCODEC_OPTIONS: list[tuple[str, str]] = [
    ("自动", VideoCodecPreference.ANY.value),
    ("AV1", VideoCodecPreference.AV1.value),
    ("HEVC", VideoCodecPreference.HEVC.value),
    ("AVC", VideoCodecPreference.AVC.value),
]

_ACODEC_OPTIONS: list[tuple[str, str]] = [
    ("自动", AudioCodecPreference.ANY.value),
    ("FLAC 无损", AudioCodecPreference.FLAC.value),
    ("AAC", AudioCodecPreference.AAC.value),
]

_SUB_STRATEGY_OPTIONS: list[tuple[str, str]] = [
    ("首条轨道", "first"),
    ("全部轨道", "all"),
    ("指定语言", "lang"),
]


class DownloadView(VerticalScroll):
    """Airy borderless single-target download stage with dynamic preview & result sheet."""

    class StartDownload(Message):
        def __init__(
            self,
            *,
            target: str,
            mode: MediaMode,
            media_request: Optional[MediaRequest] = None,
            subtitle_request: Optional[SubtitleRequest] = None,
        ) -> None:
            super().__init__()
            self.target = target
            self.mode = mode
            self.media_request = media_request
            self.subtitle_request = subtitle_request

    class InspectVideo(Message):
        def __init__(self, *, target: str, parts: Optional[str]) -> None:
            super().__init__()
            self.target = target
            self.parts = parts

    class InspectSubtitles(Message):
        def __init__(self, *, target: str, parts: Optional[str]) -> None:
            super().__init__()
            self.target = target
            self.parts = parts

    class SaveCover(Message):
        def __init__(self, *, target: str, request: CoverRequest) -> None:
            super().__init__()
            self.target = target
            self.request = request

    def __init__(self, config: AppConfig, *, id: Optional[str] = "download-view") -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config
        self._preview_target: Optional[str] = None

    def compose(self) -> ComposeResult:
        dl = self._config.download
        sub_default = "lang" if self._config.subtitles.languages else "first"
        lang_default = ",".join(self._config.subtitles.languages)

        with Vertical(classes="stage-column"):
            yield Static(Text("下载媒体"), classes="page-title")
            yield Static(Text(""), id="dl-dir-hint", classes="page-subtitle")

            with Vertical(classes="hero-sheet"), Horizontal(classes="row-inline"):
                yield Input(
                    placeholder="粘贴 B 站视频链接、分享文本或 BV / AV 号，按 Enter 开始",
                    id="dl-target",
                )
                yield Button("解析预览", id="btn-dl-preview", flat=True)

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row"):
                    yield Static(Text("内容"), classes="option-key")
                    yield PillGroup(_MODE_OPTIONS, value=dl.mode.value, id="dl-mode")

                with Horizontal(classes="option-row", id="dl-quality-wrap"):
                    yield Static(Text("画质"), classes="option-key")
                    yield PillGroup(_QUALITY_OPTIONS, value=dl.quality.value, id="dl-quality")

                with Horizontal(classes="option-row-last"):
                    yield Static(Text("冲突"), classes="option-key")
                    yield PillGroup(_CONFLICT_OPTIONS, value=dl.conflict.value, id="dl-conflict")

                with Vertical(id="dl-subtitle-box", classes="hidden"):
                    with Horizontal(classes="option-row field-gap"):
                        yield Static(Text("字幕"), classes="option-key")
                        yield PillGroup(
                            _SUB_STRATEGY_OPTIONS,
                            value=sub_default,
                            id="dl-sub-strategy",
                        )
                        yield Button("探查轨道", id="btn-dl-sub-probe", compact=True, flat=True)
                    yield Input(
                        value=lang_default,
                        placeholder="语言代码，逗号分隔，如 zh-CN,ai-zh,en-US",
                        id="dl-sub-langs",
                        classes="hidden",
                    )

            with Collapsible(title="进阶选项 · 分 P / 编码偏好 / 文件名模板", collapsed=True):
                yield Static(
                    Text("分 P 范围（留空默认，支持 1-3,5 或 all）"), classes="sheet-label"
                )
                yield Input(placeholder="例如 1-3 或 all", id="dl-parts")
                with Horizontal(classes="option-row field-gap"):
                    yield Static(Text("视频编码"), classes="option-key")
                    yield PillGroup(_VCODEC_OPTIONS, value=dl.vcodec.value, id="dl-vcodec")
                with Horizontal(classes="option-row"):
                    yield Static(Text("音频编码"), classes="option-key")
                    yield PillGroup(_ACODEC_OPTIONS, value=dl.acodec.value, id="dl-acodec")
                yield Static(Text("文件名模板（留空使用默认模板）"), classes="sheet-label")
                yield Input(
                    value=dl.filename_template or "",
                    placeholder="支持 {title} {bvid} {aid} {owner} {part} {part_title}",
                    id="dl-template",
                )
                with Horizontal(classes="switch-row"):
                    yield Switch(value=True, id="dl-embed-meta")
                    yield Static(
                        Text("自动写入视频/音频容器元数据（标题 / UP 主 / 发布日期 / 简介）"),
                        classes="switch-label",
                    )

            with Horizontal(classes="action-bar"):
                yield Button("▶ 开始保存", id="btn-dl-start", variant="primary", flat=True)
                yield Button("重置", id="btn-dl-reset", flat=True, classes="ghost")

            with Vertical(id="dl-feedback-sheet", classes="feedback-sheet hidden"):
                with Horizontal(classes="feedback-header"):
                    yield Static(Text(""), id="dl-feedback-title", classes="feedback-title")
                    yield Button(
                        "保存封面",
                        id="btn-dl-save-cover",
                        compact=True,
                        flat=True,
                        classes="hidden",
                    )
                    yield Button("× 收起", id="btn-dl-feedback-close", compact=True, flat=True)
                yield Static(Text(""), id="dl-feedback-body")

    def on_mount(self) -> None:
        self.apply_config(self._config, sync_controls=False)
        self._sync_mode_visibility()

    def apply_config(self, config: AppConfig, *, sync_controls: bool = True) -> None:
        self._config = config
        out_dir = compact_path(config.resolved_output_dir())
        audio_dir = compact_path(config.resolved_audio_dir())
        self.query_one("#dl-dir-hint", Static).update(
            Text(f"保存到 {out_dir}   ·   音频 {audio_dir}", style="dim")
        )
        if sync_controls:
            self.query_one("#dl-mode", PillGroup).set_value_silent(config.download.mode.value)
            self.query_one("#dl-conflict", PillGroup).set_value_silent(
                config.download.conflict.value
            )
            self.query_one("#dl-quality", PillGroup).set_value_silent(config.download.quality.value)
            self.query_one("#dl-vcodec", PillGroup).set_value_silent(config.download.vcodec.value)
            self.query_one("#dl-acodec", PillGroup).set_value_silent(config.download.acodec.value)
            self.query_one("#dl-template", Input).value = config.download.filename_template or ""
            self._sync_mode_visibility()

    def set_busy(self, busy: bool) -> None:
        for btn_id in (
            "#btn-dl-start",
            "#btn-dl-preview",
            "#btn-dl-sub-probe",
            "#btn-dl-save-cover",
        ):
            self.query_one(btn_id, Button).disabled = busy

    def _sync_mode_visibility(self) -> None:
        mode = MediaMode(self.query_one("#dl-mode", PillGroup).value)
        self.query_one("#dl-subtitle-box", Vertical).set_class(mode != MediaMode.SUBTITLE, "hidden")
        self.query_one("#dl-quality-wrap", Horizontal).set_class(
            mode in {MediaMode.AUDIO, MediaMode.SUBTITLE}, "hidden"
        )
        strategy = self.query_one("#dl-sub-strategy", PillGroup).value
        self.query_one("#dl-sub-langs", Input).set_class(strategy != "lang", "hidden")

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id in {"dl-mode", "dl-sub-strategy"}:
            self._sync_mode_visibility()

    def _show_feedback(
        self,
        title: str,
        body: Text,
        *,
        tone: str = "",
        allow_cover: bool = False,
    ) -> None:
        sheet = self.query_one("#dl-feedback-sheet", Vertical)
        sheet.set_classes(f"feedback-sheet {tone}".strip())
        self.query_one("#dl-feedback-title", Static).update(Text(sanitize_text(title)))
        self.query_one("#btn-dl-save-cover", Button).set_class(not allow_cover, "hidden")
        self.query_one("#dl-feedback-body", Static).update(body)
        sheet.scroll_visible(animate=False)

    def show_video_preview(self, meta: VideoMeta) -> None:
        self._preview_target = meta.bvid
        body = format_video_meta(meta, show_multip_hint=True)
        self._show_feedback("视频解析预览", body, allow_cover=bool(meta.cover_url))

    def show_subtitle_preview(
        self, items: list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]
    ) -> None:
        body = Text()
        total_tracks = 0
        for idx, (page, tracks) in enumerate(items[:8]):
            if idx > 0:
                body.append("\n")
            body.append(f"P{page.part}  {sanitize_text(page.title)}\n", style="bold")
            if not tracks:
                body.append("  暂无可用字幕轨道", style="dim")
                continue
            for track in tracks:
                total_tracks += 1
                ai_tag = " [AI]" if track.is_ai else ""
                body.append(f"  {sanitize_text(track.lan):<10s}", style="bold")
                body.append(f"{sanitize_text(track.lan_doc)}{ai_tag}\n", style="dim")
        if total_tracks == 0:
            body.append("\n未发现可用字幕轨道。", style="yellow")
        self._show_feedback(f"可用字幕轨道（{total_tracks}）", body)

    def show_task_result(self, result: TaskResult) -> None:
        body = Text()
        for idx, art in enumerate(result.artifacts[:12]):
            if idx > 0:
                body.append("\n")
            icon = "↷ " if art.skipped else "✓ "
            style = "dim" if art.skipped else "green"
            body.append(icon, style=style)
            body.append(f"{art.kind.value:<8s} ", style="dim")
            body.append(compact_path(art.path), style="dim" if art.skipped else "")

        if result.status == TaskStatus.SUCCEEDED:
            self._show_feedback("保存完成", body or Text("任务已完成。"), tone="ok")
        elif result.status == TaskStatus.SKIPPED:
            self._show_feedback(
                "已跳过（文件已存在）",
                body or Text("当前冲突策略为 skip，已保留本地文件。", style="dim"),
            )
        elif result.status == TaskStatus.PARTIAL:
            if result.error:
                body.append(f"\n\n提示：{sanitize_text(result.error.message)}", style="yellow")
            self._show_feedback("部分完成", body, tone="warn")
        elif result.status == TaskStatus.CANCELLED:
            self._show_feedback(
                "已取消", Text("已安全取消，未破坏已有文件。", style="dim"), tone="warn"
            )
        else:
            msg = result.error.message if result.error else "任务执行失败"
            self._show_feedback("任务失败", Text(sanitize_text(msg), style="red"), tone="err")

    def _validated_target_and_parts(self) -> Optional[tuple[str, Optional[str]]]:
        target = self.query_one("#dl-target", Input).value.strip()
        err = validate_target(target)
        if err:
            self.app.notify(err, severity="warning")
            self.query_one("#dl-target", Input).focus()
            return None
        parts_raw = self.query_one("#dl-parts", Input).value.strip()
        parts_err = validate_parts(parts_raw)
        if parts_err:
            self.app.notify(parts_err, severity="warning")
            self.query_one("#dl-parts", Input).focus()
            return None
        return target, (parts_raw or None)

    def _submit_download(self) -> None:
        parsed = self._validated_target_and_parts()
        if parsed is None:
            return
        target, parts = parsed
        mode = MediaMode(self.query_one("#dl-mode", PillGroup).value)
        conflict = ConflictPolicy(self.query_one("#dl-conflict", PillGroup).value)
        template_raw = self.query_one("#dl-template", Input).value.strip() or None

        if mode == MediaMode.SUBTITLE:
            strategy = self.query_one("#dl-sub-strategy", PillGroup).value
            all_tracks = strategy == "all"
            langs: tuple[str, ...] = ()
            if strategy == "lang":
                raw_langs = self.query_one("#dl-sub-langs", Input).value
                langs = tuple(item.strip() for item in raw_langs.split(",") if item.strip())
                if not langs:
                    self.app.notify("请输入至少一个字幕语言代码（如 zh-CN）。", severity="warning")
                    self.query_one("#dl-sub-langs", Input).focus()
                    return
            sub_req = SubtitleRequest(
                languages=langs,
                all_tracks=all_tracks,
                conflict=conflict,
                filename_template=template_raw or self._config.download.filename_template,
                parts=parts,
            )
            self.post_message(
                self.StartDownload(target=target, mode=mode, subtitle_request=sub_req)
            )
            return

        quality = QualityPreference(self.query_one("#dl-quality", PillGroup).value)
        vcodec = VideoCodecPreference(self.query_one("#dl-vcodec", PillGroup).value)
        acodec = AudioCodecPreference(self.query_one("#dl-acodec", PillGroup).value)
        embed_metadata = self.query_one("#dl-embed-meta", Switch).value
        media_req = MediaRequest(
            mode=mode,
            conflict=conflict,
            quality=quality,
            vcodec=vcodec,
            acodec=acodec,
            filename_template=template_raw or self._config.download.filename_template,
            parts=parts,
            embed_metadata=embed_metadata,
        )
        self.post_message(self.StartDownload(target=target, mode=mode, media_request=media_req))

    def _reset_form(self) -> None:
        self._preview_target = None
        self.query_one("#dl-target", Input).value = ""
        self.query_one("#dl-parts", Input).value = ""
        self.query_one("#dl-embed-meta", Switch).value = True
        self.apply_config(self._config, sync_controls=True)
        self.query_one("#dl-sub-strategy", PillGroup).set_value_silent(
            "lang" if self._config.subtitles.languages else "first"
        )
        self.query_one("#dl-sub-langs", Input).value = ",".join(self._config.subtitles.languages)
        self.query_one("#dl-feedback-sheet", Vertical).add_class("hidden")
        self._sync_mode_visibility()
        self.app.notify("已重置表单。")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "dl-target":
            self._submit_download()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-dl-start":
            self._submit_download()
        elif bid == "btn-dl-reset":
            self._reset_form()
        elif bid == "btn-dl-feedback-close":
            self.query_one("#dl-feedback-sheet", Vertical).add_class("hidden")
        elif bid == "btn-dl-save-cover":
            target = self._preview_target or self.query_one("#dl-target", Input).value.strip()
            if target:
                conflict = ConflictPolicy(self.query_one("#dl-conflict", PillGroup).value)
                template_raw = self.query_one("#dl-template", Input).value.strip() or None
                self.post_message(
                    self.SaveCover(
                        target=target,
                        request=CoverRequest(
                            conflict=conflict,
                            filename_template=template_raw
                            or self._config.download.filename_template,
                        ),
                    )
                )
        elif bid == "btn-dl-preview":
            parsed = self._validated_target_and_parts()
            if parsed is not None:
                target, parts = parsed
                self.post_message(self.InspectVideo(target=target, parts=parts))
        elif bid == "btn-dl-sub-probe":
            parsed = self._validated_target_and_parts()
            if parsed is not None:
                target, parts = parsed
                self.post_message(self.InspectSubtitles(target=target, parts=parts))
        else:
            return
        event.stop()
