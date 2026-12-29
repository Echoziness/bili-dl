"""Preferences & environment settings modal (Stage 2 progressive disclosure)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch

from ...core.config import AppConfig, DownloadDefaults, PathsConfig, validate_proxy
from ...core.errors import BiliError
from ...core.models import (
    AudioCodecPreference,
    ConflictPolicy,
    QualityPreference,
    VideoCodecPreference,
)
from ...core.paths import expand_path
from ..runner import compact_path
from ..theme import THEME_CYCLE, THEME_LABELS
from ..widgets.pills import PillGroup

_QUALITY_OPTIONS = [
    ("最高", QualityPreference.BEST.value),
    ("4K", QualityPreference.UHD_4K.value),
    ("1080P", QualityPreference.FHD_1080.value),
    ("720P", QualityPreference.HD_720.value),
]
_CONFLICT_OPTIONS = [
    ("跳过已有", ConflictPolicy.SKIP.value),
    ("覆盖", ConflictPolicy.OVERWRITE.value),
    ("重命名", ConflictPolicy.RENAME.value),
]
_VCODEC_OPTIONS = [
    ("自动", VideoCodecPreference.ANY.value),
    ("AV1", VideoCodecPreference.AV1.value),
    ("HEVC", VideoCodecPreference.HEVC.value),
    ("AVC", VideoCodecPreference.AVC.value),
]
_ACODEC_OPTIONS = [
    ("自动", AudioCodecPreference.ANY.value),
    ("FLAC", AudioCodecPreference.FLAC.value),
    ("AAC", AudioCodecPreference.AAC.value),
]
_THEME_OPTIONS = [(THEME_LABELS[t], t) for t in THEME_CYCLE]
_PROXY_MODE_OPTIONS = [("跟随环境", "env"), ("显式直连", "direct"), ("自定义代理", "custom")]


class SettingsModal(ModalScreen[None]):
    """Session preferences, 4-theme switcher, paths/proxy editor, and safe config export."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "close", "关闭", priority=True)]

    class ConfigSubmitted(Message):
        def __init__(
            self,
            *,
            config: AppConfig,
            proxy_override: Optional[str],
            embed_metadata: bool,
            export: bool = False,
        ) -> None:
            super().__init__()
            self.config = config
            self.proxy_override = proxy_override
            self.embed_metadata = embed_metadata
            self.export = export

    class ThemeSelected(Message):
        def __init__(self, theme_name: str) -> None:
            super().__init__()
            self.theme_name = theme_name

    def __init__(
        self,
        config: AppConfig,
        *,
        session_dir: Optional[Path] = None,
        proxy_override: Optional[str] = None,
        embed_metadata: bool = True,
        current_theme: str = THEME_CYCLE[0],
    ) -> None:
        super().__init__()
        self._config = config
        self._session_dir = session_dir
        self._proxy_override = proxy_override
        self._embed_metadata = embed_metadata
        self._current_theme = current_theme

    def _initial_proxy_mode(self) -> tuple[str, str]:
        chosen = (
            self._proxy_override if self._proxy_override is not None else self._config.network.proxy
        )
        if chosen is None:
            return "env", ""
        return ("direct", "") if chosen == "" else ("custom", chosen)

    def compose(self) -> ComposeResult:
        dl = self._config.download
        proxy_mode, proxy_val = self._initial_proxy_mode()

        with VerticalScroll(id="sheet-modal"):
            with Horizontal(classes="sheet-modal-header"):
                yield Static(Text("偏好与设置"), classes="modal-title")
                yield Button("×", id="btn-cfg-close", compact=True, flat=True)
            yield Static(
                Text("调整即刻作用于本次会话 · 显式导出才会写入新配置文件"),
                classes="sheet-subtitle",
            )

            with Vertical(classes="surface-sheet"):
                for label, opts, val, pid, cls in (
                    ("画质偏好", _QUALITY_OPTIONS, dl.quality.value, "cfg-quality", "option-row"),
                    (
                        "冲突策略",
                        _CONFLICT_OPTIONS,
                        dl.conflict.value,
                        "cfg-conflict",
                        "option-row",
                    ),
                    ("视频编码", _VCODEC_OPTIONS, dl.vcodec.value, "cfg-vcodec", "option-row"),
                    ("音频编码", _ACODEC_OPTIONS, dl.acodec.value, "cfg-acodec", "option-row"),
                    (
                        "界面主题",
                        _THEME_OPTIONS,
                        self._current_theme,
                        "cfg-theme",
                        "option-row-last",
                    ),
                ):
                    with Horizontal(classes=cls):
                        yield Static(Text(label), classes="option-key")
                        yield PillGroup(opts, value=val, id=pid)

            with Vertical(classes="surface-sheet"):
                yield Static(
                    Text("视频目录（视频 / 字幕 / 封面，留空使用默认）"), classes="sheet-label"
                )
                yield Input(
                    value=(
                        compact_path(self._config.paths.output_dir)
                        if self._config.paths.output_dir is not None
                        else ""
                    ),
                    placeholder=f"默认：{compact_path(self._config.resolved_output_dir())}",
                    id="cfg-output-dir",
                )
                yield Static(
                    Text("音频目录（独立音频 M4A，留空使用默认）"),
                    classes="sheet-label field-gap",
                )
                yield Input(
                    value=(
                        compact_path(self._config.paths.audio_dir)
                        if self._config.paths.audio_dir is not None
                        else ""
                    ),
                    placeholder=f"默认：{compact_path(self._config.resolved_audio_dir())}",
                    id="cfg-audio-dir",
                )
                yield Static(
                    Text("文稿目录（视频文稿 / 评论 / 清单，留空使用默认）"),
                    classes="sheet-label field-gap",
                )
                yield Input(
                    value=(
                        compact_path(self._config.paths.doc_dir)
                        if self._config.paths.doc_dir is not None
                        else ""
                    ),
                    placeholder=f"默认：{compact_path(self._config.resolved_doc_dir())}",
                    id="cfg-doc-dir",
                )
                yield Static(
                    Text(
                        f"会话目录  {compact_path(self._config.resolved_session_dir(self._session_dir))}",
                        style="dim",
                    ),
                    classes="subtle-note",
                )

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row-last"):
                    yield Static(Text("网络代理"), classes="option-key")
                    yield PillGroup(_PROXY_MODE_OPTIONS, value=proxy_mode, id="cfg-proxy-mode")
                with Vertical(id="cfg-proxy-url-wrap", classes="hidden"):
                    yield Static(
                        Text("代理地址（支持 http/https/socks4/socks5）"),
                        classes="sheet-label field-gap",
                    )
                    yield Input(
                        value=proxy_val,
                        placeholder="例如 socks5://127.0.0.1:1080",
                        id="cfg-proxy-url",
                    )
                with Horizontal(classes="switch-row"):
                    yield Switch(value=self._embed_metadata, id="cfg-embed-meta")
                    yield Static(
                        Text("下载 MP4 / M4A 时自动写入封面与容器元数据"), classes="switch-label"
                    )

            with Horizontal(classes="action-bar"):
                yield Button("✓ 应用到本次会话", id="btn-cfg-apply", variant="primary", flat=True)
                yield Button("导出 config.toml", id="btn-cfg-export", flat=True)
                yield Button("关闭 (Esc)", id="btn-cfg-done", flat=True, classes="ghost")

    def on_mount(self) -> None:
        self._sync_proxy_visibility()

    def _sync_proxy_visibility(self) -> None:
        self.query_one("#cfg-proxy-url-wrap", Vertical).set_class(
            self.query_one("#cfg-proxy-mode", PillGroup).value != "custom", "hidden"
        )

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id == "cfg-proxy-mode":
            self._sync_proxy_visibility()
        elif event.control.id == "cfg-theme":
            self._current_theme = event.value
            self.post_message(self.ThemeSelected(event.value))

    def _build_updated(self) -> Optional[tuple[AppConfig, Optional[str], bool]]:
        raw_out = self.query_one("#cfg-output-dir", Input).value.strip()
        raw_audio = self.query_one("#cfg-audio-dir", Input).value.strip()
        raw_doc = self.query_one("#cfg-doc-dir", Input).value.strip()

        p_mode = self.query_one("#cfg-proxy-mode", PillGroup).value
        proxy_val: Optional[str] = "" if p_mode == "direct" else None
        if p_mode == "custom":
            raw_proxy = self.query_one("#cfg-proxy-url", Input).value.strip()
            if not raw_proxy:
                self.app.notify("请输入自定义代理地址，或切换为直连/跟随环境。", severity="warning")
                self.query_one("#cfg-proxy-url", Input).focus()
                return None
            try:
                proxy_val = validate_proxy(raw_proxy)
            except BiliError as exc:
                self.app.notify(exc.message, severity="warning")
                self.query_one("#cfg-proxy-url", Input).focus()
                return None

        embed_metadata = self.query_one("#cfg-embed-meta", Switch).value
        updated = AppConfig(
            version=self._config.version,
            paths=PathsConfig(
                output_dir=expand_path(raw_out) if raw_out else None,
                audio_dir=expand_path(raw_audio) if raw_audio else None,
                doc_dir=expand_path(raw_doc) if raw_doc else None,
                session_dir=self._session_dir or self._config.paths.session_dir,
            ),
            network=replace(
                self._config.network,
                proxy=proxy_val,
            ),
            download=DownloadDefaults(
                mode=self._config.download.mode,
                conflict=ConflictPolicy(self.query_one("#cfg-conflict", PillGroup).value),
                quality=QualityPreference(self.query_one("#cfg-quality", PillGroup).value),
                vcodec=VideoCodecPreference(self.query_one("#cfg-vcodec", PillGroup).value),
                acodec=AudioCodecPreference(self.query_one("#cfg-acodec", PillGroup).value),
                filename_template=self._config.download.filename_template,
            ),
            subtitles=self._config.subtitles,
            comments=self._config.comments,
        )
        self._config, self._proxy_override, self._embed_metadata = (
            updated,
            proxy_val,
            embed_metadata,
        )
        return updated, proxy_val, embed_metadata

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid in {"btn-cfg-apply", "btn-cfg-export"}:
            if built := self._build_updated():
                cfg, proxy_override, embed_meta = built
                self.post_message(
                    self.ConfigSubmitted(
                        config=cfg,
                        proxy_override=proxy_override,
                        embed_metadata=embed_meta,
                        export=(bid == "btn-cfg-export"),
                    )
                )
        elif bid in {"btn-cfg-close", "btn-cfg-done"}:
            self.dismiss(None)
        else:
            return
        event.stop()
