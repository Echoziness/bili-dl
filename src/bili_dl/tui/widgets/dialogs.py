"""Reusable lightweight modal dialogs: Confirm, ExportConfig, and Help."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Literal, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from ...core.paths import expand_path
from ..runner import compact_path, sanitize_text


class ConfirmModal(ModalScreen[bool]):
    """Simple yes/no confirmation modal."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "取消")]

    def __init__(
        self,
        title: str,
        message: str,
        *,
        confirm_label: str = "确认",
        cancel_label: str = "取消",
        confirm_variant: Literal["default", "primary", "success", "warning", "error"] = "primary",
    ) -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label
        self._confirm_variant = confirm_variant

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Static(Text(sanitize_text(self._title)), classes="modal-title")
            yield Static(Text(sanitize_text(self._message)))
            with Horizontal(classes="modal-actions"):
                yield Button(self._cancel_label, id="btn-modal-cancel", flat=True)
                yield Button(
                    self._confirm_label,
                    id="btn-modal-confirm",
                    variant=self._confirm_variant,
                    flat=True,
                )

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-modal-confirm":
            self.dismiss(True)
        elif event.button.id == "btn-modal-cancel":
            self.dismiss(False)
        event.stop()


class ExportConfigModal(ModalScreen[Optional[Path]]):
    """Prompt for a safe non-overwriting config.toml export destination."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "取消")]

    def __init__(self, default_dest: Path) -> None:
        super().__init__()
        self._default_dest = default_dest

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Static(Text("导出当前配置到 TOML 文件"), classes="modal-title")
            yield Static(
                Text(
                    "导出默认不覆盖已有文件，并自动剥离代理 URL 中的用户名与密码。",
                    style="dim",
                )
            )
            yield Static(Text("导出路径"), classes="field-label")
            yield Input(
                value=compact_path(self._default_dest),
                placeholder="输入新配置文件路径（如 ~/.config/bili-dl/config.toml）",
                id="export-path-input",
            )
            with Horizontal(classes="modal-actions"):
                yield Button("取消", id="btn-export-cancel", flat=True)
                yield Button("导出", id="btn-export-confirm", variant="primary", flat=True)

    def on_mount(self) -> None:
        self.query_one("#export-path-input", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self) -> None:
        raw = self.query_one("#export-path-input", Input).value.strip()
        if not raw:
            self.app.notify("导出路径不能为空。", severity="warning")
            return
        self.dismiss(expand_path(raw))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "export-path-input":
            self._submit()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-export-confirm":
            self._submit()
        elif event.button.id == "btn-export-cancel":
            self.dismiss(None)
        event.stop()


class HelpModal(ModalScreen[None]):
    """Keyboard shortcuts and CLI / SDK cheat sheet modal."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "close", "关闭"),
        ("question_mark", "close", "关闭"),
    ]

    def compose(self) -> ComposeResult:
        body = Text()
        body.append("主舞台快捷键\n", style="bold cyan")
        shortcuts = [
            ("Enter", "识别视频、打开合集/空间，或直接回车搜索全站视频与 UP 主"),
            ("/", "随时聚焦顶部输入框，直接粘贴下一条链接"),
            ("Ctrl+U", "一键清空当前输入框内容（输入框内 Ctrl+Shift+A 全选）"),
            ("v / m / c", "内容识别后单键直达：下载视频 MP4 / 视+音全套 / 保存封面"),
            ("a", "内容识别后单键直达：提取音频 M4A"),
            ("d / s / r", "内容识别后单键直达：导出视频文稿 / 下载字幕 / 导出评论"),
            ("Esc", "取消运行中任务、退出输入焦点、返回首屏或关闭弹窗"),
        ]
        for key, desc in shortcuts:
            body.append(f"  {key:<14s}", style="bold")
            body.append(f"{desc}\n")

        body.append("\n全局浮层与视图\n", style="bold cyan")
        globals_list = [
            ("Ctrl+B", "打开「批量与清单」浮层（支持合集/收藏夹/UP 空间一键提取与全能力批量）"),
            ("Ctrl+A", "打开「账号与扫码」浮层（只读状态、全屏二维码扫码登录、退出）"),
            ("Ctrl+S", "打开「偏好与设置」浮层（画质、编码、目录、代理、主题与导出 config.toml）"),
            ("Ctrl+T", "循环切换 4 套终端主题（暗色 / 灰调 / 亮色 / 透明）"),
            ("Ctrl+L", "展开或收起底部活动日志抽屉"),
            ("F1 / ?", "打开或关闭本帮助弹窗"),
            ("Ctrl+Q", "随时退出交互界面"),
        ]
        for key, desc in globals_list:
            body.append(f"  {key:<14s}", style="bold")
            body.append(f"{desc}\n")

        body.append("\n常用命令行快捷方式\n", style="bold cyan")
        cmds = [
            ("bili-dl <URL>", "默认下载视频 + 独立音频（自动写入容器元数据与封面）"),
            ("bili-dl -a/-v/-s <URL>", "仅音频 / 仅视频 / 仅字幕"),
            ("bili-dl digest <URL>", "导出单文件结构化视频文稿（Markdown / JSON）"),
            ("bili-dl search <词/链接>", "全站搜视频/UP 或提取合集 / 收藏夹 / UP 空间清单"),
            ("bili-dl web", "启动本地图形化 Web 界面"),
        ]
        for cmd, desc in cmds:
            body.append(f"  {cmd:<24s}", style="green")
            body.append(f"{desc}\n")

        body.append("\n说明\n", style="bold cyan")
        body.append("  • 默认冲突策略为 skip，不覆盖已有文件；失败或取消自动回滚临时文件。\n")
        body.append("  • 进入界面时不主动联网，保持零阻塞秒开；需要时再按需扫码登录。\n")
        body.append("  • 问题反馈：https://github.com/Echoziness/bili-dl/issues\n", style="dim")

        with Vertical(id="modal-box"):
            yield Static(Text("使用帮助与快捷键"), classes="modal-title")
            yield Static(body)
            with Horizontal(classes="modal-actions"):
                yield Button("关闭 (Esc)", id="btn-help-close", variant="primary", flat=True)

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-help-close":
            self.dismiss(None)
            event.stop()
