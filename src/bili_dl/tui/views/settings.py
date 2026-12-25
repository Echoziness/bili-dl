"""Borderless editorial settings view with pill selectors and safe non-overwriting export."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Input, Static, Switch

from ...core.config import (
    AppConfig,
    DownloadDefaults,
    PathsConfig,
    validate_proxy,
)
from ...core.errors import BiliError
from ...core.models import (
    AudioCodecPreference,
    ConflictPolicy,
    MediaMode,
    QualityPreference,
    VideoCodecPreference,
)
from ...core.paths import expand_path
from ..runner import compact_path
from ..widgets.pills import PillGroup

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

_QUALITY_OPTIONS: list[tuple[str, str]] = [
    ("最高", QualityPreference.BEST.value),
    ("4K", QualityPreference.UHD_4K.value),
    ("1080P", QualityPreference.FHD_1080.value),
    ("720P", QualityPreference.HD_720.value),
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

_PROXY_MODE_OPTIONS: list[tuple[str, str]] = [
    ("跟随环境", "env"),
    ("显式直连", "direct"),
    ("自定义代理", "custom"),
]


class SettingsView(VerticalScroll):
    """Borderless session preferences editor with safe config.toml export."""

    class ConfigApplied(Message):
        def __init__(self, *, config: AppConfig, proxy_override: Optional[str]) -> None:
            super().__init__()
            self.config = config
            self.proxy_override = proxy_override

    class ExportRequested(Message):
        def __init__(self, *, config: AppConfig, proxy_override: Optional[str]) -> None:
            super().__init__()
            self.config = config
            self.proxy_override = proxy_override

    def __init__(
        self,
        config: AppConfig,
        *,
        session_dir: Optional[Path] = None,
        proxy_override: Optional[str] = None,
        id: Optional[str] = "settings-view",
    ) -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config
        self._session_dir = session_dir
        self._proxy_override = proxy_override

    def _initial_proxy_mode(self) -> tuple[str, str]:
        chosen = (
            self._proxy_override if self._proxy_override is not None else self._config.network.proxy
        )
        if chosen is None:
            return "env", ""
        if chosen == "":
            return "direct", ""
        return "custom", chosen

    def compose(self) -> ComposeResult:
        dl = self._config.download
        proxy_mode, proxy_val = self._initial_proxy_mode()

        with Vertical(classes="stage-column"):
            yield Static(Text("偏好设置"), classes="page-title")
            yield Static(
                Text("调整即刻作用于本次会话 · 显式导出才会写入新配置文件"),
                classes="page-subtitle",
            )

            with Vertical(classes="surface-sheet"):
                with Horizontal(classes="option-row"):
                    yield Static(Text("默认模式"), classes="option-key")
                    yield PillGroup(_MODE_OPTIONS, value=dl.mode.value, id="cfg-mode")
                with Horizontal(classes="option-row"):
                    yield Static(Text("冲突策略"), classes="option-key")
                    yield PillGroup(_CONFLICT_OPTIONS, value=dl.conflict.value, id="cfg-conflict")
                with Horizontal(classes="option-row"):
                    yield Static(Text("画质偏好"), classes="option-key")
                    yield PillGroup(_QUALITY_OPTIONS, value=dl.quality.value, id="cfg-quality")
                with Horizontal(classes="option-row"):
                    yield Static(Text("视频编码"), classes="option-key")
                    yield PillGroup(_VCODEC_OPTIONS, value=dl.vcodec.value, id="cfg-vcodec")
                with Horizontal(classes="option-row-last"):
                    yield Static(Text("音频编码"), classes="option-key")
                    yield PillGroup(_ACODEC_OPTIONS, value=dl.acodec.value, id="cfg-acodec")

            with Vertical(classes="surface-sheet"):
                yield Static(Text("主输出目录"), classes="sheet-label")
                yield Input(
                    value=compact_path(self._config.resolved_output_dir()),
                    id="cfg-output-dir",
                )
                yield Static(Text("独立音频目录"), classes="sheet-label field-gap")
                yield Input(
                    value=compact_path(self._config.resolved_audio_dir()),
                    id="cfg-audio-dir",
                )
                yield Static(
                    Text(
                        f"会话目录  {compact_path(self._config.resolved_session_dir(self._session_dir))}",
                        style="dim",
                    ),
                    id="cfg-session-dir-hint",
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
                    yield Switch(value=self._config.network.insecure, id="cfg-insecure")
                    yield Static(
                        Text("跳过 yt-dlp 的 TLS 证书校验（认证与内容 API 始终校验）"),
                        classes="switch-label",
                    )

            with Horizontal(classes="action-bar"):
                yield Button("✓ 应用到本次会话", id="btn-cfg-apply", variant="primary", flat=True)
                yield Button("导出 config.toml", id="btn-cfg-export", flat=True)

    def on_mount(self) -> None:
        self._sync_proxy_visibility()

    def _sync_proxy_visibility(self) -> None:
        p_mode = self.query_one("#cfg-proxy-mode", PillGroup).value
        self.query_one("#cfg-proxy-url-wrap", Vertical).set_class(p_mode != "custom", "hidden")

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id == "cfg-proxy-mode":
            self._sync_proxy_visibility()

    def build_updated_config(self) -> Optional[tuple[AppConfig, Optional[str]]]:
        mode = MediaMode(self.query_one("#cfg-mode", PillGroup).value)
        conflict = ConflictPolicy(self.query_one("#cfg-conflict", PillGroup).value)
        quality = QualityPreference(self.query_one("#cfg-quality", PillGroup).value)
        vcodec = VideoCodecPreference(self.query_one("#cfg-vcodec", PillGroup).value)
        acodec = AudioCodecPreference(self.query_one("#cfg-acodec", PillGroup).value)

        raw_out = self.query_one("#cfg-output-dir", Input).value.strip()
        raw_audio = self.query_one("#cfg-audio-dir", Input).value.strip()
        if not raw_out or not raw_audio:
            self.app.notify("输出目录与音频目录不能为空。", severity="warning")
            return None

        p_mode = self.query_one("#cfg-proxy-mode", PillGroup).value
        proxy_val: Optional[str]
        if p_mode == "direct":
            proxy_val = ""
        elif p_mode == "env":
            proxy_val = None
        else:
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

        insecure = self.query_one("#cfg-insecure", Switch).value
        updated = AppConfig(
            version=self._config.version,
            paths=PathsConfig(
                output_dir=expand_path(raw_out),
                audio_dir=expand_path(raw_audio),
                session_dir=self._session_dir or self._config.paths.session_dir,
            ),
            network=replace(
                self._config.network,
                proxy=proxy_val,
                insecure=insecure,
            ),
            download=DownloadDefaults(
                mode=mode,
                conflict=conflict,
                quality=quality,
                vcodec=vcodec,
                acodec=acodec,
                filename_template=self._config.download.filename_template,
            ),
            subtitles=self._config.subtitles,
            comments=self._config.comments,
        )
        self._config = updated
        self._proxy_override = proxy_val
        return updated, proxy_val

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cfg-apply":
            built = self.build_updated_config()
            if built is not None:
                cfg, proxy_override = built
                self.post_message(self.ConfigApplied(config=cfg, proxy_override=proxy_override))
        elif event.button.id == "btn-cfg-export":
            built = self.build_updated_config()
            if built is not None:
                cfg, proxy_override = built
                self.post_message(self.ExportRequested(config=cfg, proxy_override=proxy_override))
        else:
            return
        event.stop()
