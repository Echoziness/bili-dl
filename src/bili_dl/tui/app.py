"""Borderless Textual application shell: slim left rail, open editorial stage, bottom task dock."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar, Optional

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Vertical
from textual.filter import Monochrome
from textual.widgets import ContentSwitcher, Footer

from .. import __version__
from ..auth.service import AuthStatus, LoginResult
from ..client import BiliClient
from ..core.config import AppConfig, proxy_display_label, write_config
from ..core.errors import BiliError, ErrorCode
from ..core.events import CancelToken, Event
from ..core.models import BatchResult, CoverRequest, TaskResult
from ..core.paths import SESSION_FILENAME, default_config_file
from .runner import (
    AuthCheckedMessage,
    PreviewFinishedMessage,
    SdkEventMessage,
    TaskFinishedMessage,
    compact_path,
    sanitize_text,
)
from .theme import CUSTOM_THEMES, THEME_CYCLE, THEME_LABELS
from .views import AccountView, BatchView, CommentsView, DownloadView, SettingsView, ToolsView
from .widgets import ConfirmModal, ExportConfigModal, HelpModal, LeftRail, QrLoginModal, TaskDock

_NARROW_BREAKPOINT = 96

_VIEW_KEY_TO_ID: dict[str, str] = {
    "download": "download-view",
    "comments": "comments-view",
    "batch": "batch-view",
    "tools": "tools-view",
    "account": "account-view",
    "settings": "settings-view",
}

_NUM_TO_VIEW_KEY: dict[str, str] = {
    "1": "download",
    "2": "comments",
    "3": "batch",
    "4": "tools",
    "5": "account",
    "6": "settings",
}


class BiliTuiApp(App[int]):
    """Borderless, surface-shaded Textual TUI strictly consuming public BiliClient APIs."""

    TITLE = "bili-dl"
    SUB_TITLE = f"v{__version__}"
    CSS_PATH = "styles.tcss"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("1", "switch_view('download')", "下载", show=False),
        Binding("2", "switch_view('comments')", "评论", show=False),
        Binding("3", "switch_view('batch')", "批量", show=False),
        Binding("4", "switch_view('tools')", "工具", show=False),
        Binding("5", "switch_view('account')", "账号", show=False),
        Binding("6", "switch_view('settings')", "设置", show=False),
        Binding("l", "toggle_logs", "日志", show=False),
        Binding("ctrl+l", "toggle_logs", "日志", show=True, priority=True),
        Binding("escape", "cancel_active_task", "取消", show=True),
        Binding("t", "cycle_theme", "主题", show=False),
        Binding("ctrl+t", "cycle_theme", "主题", show=True, priority=True),
        Binding("question_mark", "show_help", "帮助", show=False),
        Binding("f1", "show_help", "帮助", show=True, priority=True),
        Binding("q", "request_quit", "退出", show=False),
        Binding("ctrl+q", "request_quit", "退出", show=True, priority=True),
    ]

    def __init__(
        self,
        *,
        config: Optional[AppConfig] = None,
        config_path: Optional[Path] = None,
        session_dir: Optional[Path] = None,
        proxy: Optional[str] = None,
        no_color: bool = False,
        client_factory: Optional[Callable[[], BiliClient]] = None,
    ) -> None:
        super().__init__()
        self.config = config or AppConfig()
        self.config_path = config_path or default_config_file()
        self.session_dir = session_dir
        self.proxy_override = proxy
        self._no_color = no_color or self.no_color
        self._custom_client_factory = client_factory

        if self._no_color and not self.no_color:
            self.no_color = True
            self._filters.append(Monochrome())

        self._busy = False
        self._active_cancel: Optional[CancelToken] = None
        self._auth_status: Optional[AuthStatus] = None
        self._theme_index = 0
        self._active_view = "download"

        for theme in CUSTOM_THEMES:
            self.register_theme(theme)

    def _build_client(self) -> BiliClient:
        if self._custom_client_factory is not None:
            return self._custom_client_factory()
        return BiliClient(
            config=self.config,
            proxy=self.proxy_override,
            session_dir=self.session_dir,
        )

    def _effective_proxy(self) -> str:
        return self.config.resolved_proxy(self.proxy_override)

    def _session_file(self) -> Path:
        return self.config.resolved_session_dir(self.session_dir) / SESSION_FILENAME

    def compose(self) -> ComposeResult:
        with Container(id="shell"):
            yield LeftRail(no_color=self._no_color, id="left-rail")
            with Vertical(id="stage-shell"):
                with ContentSwitcher(initial="download-view", id="stage-switcher"):
                    yield DownloadView(self.config, id="download-view")
                    yield CommentsView(self.config, id="comments-view")
                    yield BatchView(self.config, id="batch-view")
                    yield ToolsView(self.config, id="tools-view")
                    yield AccountView(id="account-view")
                    yield SettingsView(
                        self.config,
                        session_dir=self.session_dir,
                        proxy_override=self.proxy_override,
                        id="settings-view",
                    )
                yield TaskDock(id="task-dock")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = THEME_CYCLE[0]
        self._apply_responsive_layout(self.size.width)
        self._refresh_status_indicators()
        self.query_one("#task-dock", TaskDock).log_line(
            f"bili-dl v{__version__} 就绪（零启动网络探测；按 l 打开日志，按 ? 查看快捷键）。",
            style="dim",
        )

    def on_resize(self, event: events.Resize) -> None:
        self._apply_responsive_layout(event.size.width)

    def _apply_responsive_layout(self, width: int) -> None:
        self.query_one("#shell", Container).set_class(width < _NARROW_BREAKPOINT, "narrow")

    def _refresh_status_indicators(self) -> None:
        session_file = self._session_file()
        has_local_session = session_file.is_file()
        self.query_one("#account-view", AccountView).update_local_session(
            session_file, has_local_session
        )

        session_text = Text()
        if self._auth_status is not None and self._auth_status.logged_in:
            uname = sanitize_text(self._auth_status.uname or "已登录")
            session_text.append("● ", style="green")
            session_text.append(uname, style="bold")
        elif self._auth_status is not None and not self._auth_status.logged_in:
            session_text.append("○ ", style="yellow")
            session_text.append("未登录", style="dim")
        elif has_local_session:
            session_text.append("● ", style="green")
            session_text.append("本地会话", style="dim")
        else:
            session_text.append("○ ", style="yellow")
            session_text.append("未登录", style="dim")

        self.query_one("#left-rail", LeftRail).update_status(
            session_text=session_text,
            proxy_label=proxy_display_label(self._effective_proxy()),
            theme_label=THEME_LABELS.get(self.theme, self.theme),
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.query_one("#download-view", DownloadView).set_busy(busy)
        self.query_one("#comments-view", CommentsView).set_busy(busy)
        self.query_one("#batch-view", BatchView).set_busy(busy)
        self.query_one("#tools-view", ToolsView).set_busy(busy)
        self.query_one("#account-view", AccountView).set_busy(busy)

    # ── Navigation & Global Actions ───────────────────────────────────────

    def action_switch_view(self, view_key: str) -> None:
        resolved = _NUM_TO_VIEW_KEY.get(view_key, view_key)
        view_id = _VIEW_KEY_TO_ID.get(resolved)
        if not view_id:
            return
        self._active_view = resolved
        self.query_one("#stage-switcher", ContentSwitcher).current = view_id
        self.query_one("#left-rail", LeftRail).set_active(resolved)

    def on_left_rail_selected(self, event: LeftRail.Selected) -> None:
        self.action_switch_view(event.view_key)

    def on_left_rail_action_clicked(self, event: LeftRail.ActionClicked) -> None:
        if event.action_name == "cycle_theme":
            self.action_cycle_theme()
        elif event.action_name == "show_help":
            self.action_show_help()

    def action_toggle_logs(self) -> None:
        self.query_one("#task-dock", TaskDock).toggle_log_drawer()

    def action_cycle_theme(self) -> None:
        self._theme_index = (self._theme_index + 1) % len(THEME_CYCLE)
        next_theme = THEME_CYCLE[self._theme_index]
        self.theme = next_theme
        self._refresh_status_indicators()
        self.notify(f"已切换主题：{THEME_LABELS.get(next_theme, next_theme)}")

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())

    def action_cancel_active_task(self) -> None:
        if self._busy and self._active_cancel is not None and not self._active_cancel.is_cancelled:
            self._active_cancel.cancel()
            self.query_one("#task-dock", TaskDock).mark_cancelling()
            self.notify("正在取消当前任务...", severity="warning")

    def action_request_quit(self) -> None:
        if self._busy and self._active_cancel is not None:
            self._active_cancel.cancel()
        self.exit(0)

    def on_task_dock_cancel_requested(self, _event: TaskDock.CancelRequested) -> None:
        self.action_cancel_active_task()

    # ── Shared Auth-On-Demand Helper ──────────────────────────────────────

    def _check_auth_sync(self) -> AuthStatus:
        with self._build_client() as client:
            return client.auth_status()

    async def _ensure_logged_in(self) -> bool:
        dock = self.query_one("#task-dock", TaskDock)
        try:
            status = await asyncio.to_thread(self._check_auth_sync)
        except BiliError as exc:
            dock.log_line(f"登录状态检查失败：{exc.message}", style="red")
            self.notify(exc.message, severity="error")
            return False

        self._auth_status = status
        self.query_one("#account-view", AccountView).update_auth_status(status)
        self._refresh_status_indicators()
        if status.logged_in:
            return True

        dock.log_line("当前尚未登录，正在打开扫码登录窗口...", style="yellow")
        login_res = await self.push_screen_wait(
            QrLoginModal(self._build_client, no_color=self._no_color)
        )
        if login_res is None:
            dock.log_line("已取消登录，未执行本次任务。", style="yellow")
            return False

        self._apply_login_result(login_res)
        return True

    def _apply_login_result(self, result: LoginResult) -> None:
        self._auth_status = AuthStatus(
            logged_in=True,
            online_verified=True,
            uname=result.uname,
            auto_renewal_enabled=result.auto_renewal_enabled,
        )
        self.query_one("#account-view", AccountView).update_auth_status(self._auth_status)
        self._refresh_status_indicators()
        self.query_one("#task-dock", TaskDock).log_line(
            f"登录成功：{sanitize_text(result.uname)}", style="green"
        )
        self.notify(f"已登录：{sanitize_text(result.uname)}")

    # ── Shared Logged-In Task Runner ──────────────────────────────────────

    def _guard_not_busy(
        self, message: str = "当前已有任务正在运行，请等待完成或按 Esc 取消。"
    ) -> bool:
        if self._busy:
            self.notify(message, severity="warning")
            return False
        return True

    @work(exclusive=True)
    async def _run_sdk_task(
        self,
        *,
        task_kind: str,
        label: str,
        auth_error: str,
        execute: Callable[
            [BiliClient, Callable[[Event], None], CancelToken], TaskResult | BatchResult
        ],
    ) -> None:
        dock = self.query_one("#task-dock", TaskDock)
        cancel = CancelToken()
        self._active_cancel = cancel
        self._set_busy(True)
        dock.begin_task(label)

        if not await self._ensure_logged_in():
            self._active_cancel = None
            self._set_busy(False)
            dock.finish_task(label=label, error=auth_error)
            return

        def _worker() -> TaskResult | BatchResult:
            def on_event(ev: Event) -> None:
                self.post_message(SdkEventMessage(ev))

            with self._build_client() as client:
                return execute(client, on_event, cancel)

        try:
            outcome = await asyncio.to_thread(_worker)
            if isinstance(outcome, BatchResult):
                self.post_message(
                    TaskFinishedMessage(task_kind=task_kind, label=label, batch=outcome)
                )
            else:
                self.post_message(
                    TaskFinishedMessage(task_kind=task_kind, label=label, result=outcome)
                )
        except BiliError as exc:
            self.post_message(
                TaskFinishedMessage(task_kind=task_kind, label=label, error=exc.message)
            )
        except Exception as exc:
            self.post_message(TaskFinishedMessage(task_kind=task_kind, label=label, error=str(exc)))

    # ── Download / Preview / Subtitle / Cover Handlers ────────────────────

    def on_download_view_start_download(self, event: DownloadView.StartDownload) -> None:
        if not self._guard_not_busy():
            return
        self._run_sdk_task(
            task_kind="download",
            label=f"下载 ({event.mode.value}) · {event.target}",
            auth_error="需要登录后才能继续任务。",
            execute=lambda client, on_event, cancel: (
                client.download_subtitles(
                    event.target, event.subtitle_request, on_event=on_event, cancel=cancel
                )
                if event.subtitle_request is not None
                else client.download_media(
                    event.target, event.media_request, on_event=on_event, cancel=cancel
                )
            ),
        )

    def on_download_view_inspect_video(self, event: DownloadView.InspectVideo) -> None:
        if not self._guard_not_busy("当前已有任务正在运行。"):
            return
        self._run_preview_task(
            target=event.target, parts=event.parts, probe_subtitles=False, source="download"
        )

    def on_download_view_inspect_subtitles(self, event: DownloadView.InspectSubtitles) -> None:
        if not self._guard_not_busy("当前已有任务正在运行。"):
            return
        self._run_preview_task(
            target=event.target, parts=event.parts, probe_subtitles=True, source="download"
        )

    def on_download_view_save_cover(self, event: DownloadView.SaveCover) -> None:
        self._start_cover_task(target=event.target, request=event.request, task_kind="download")

    def on_tools_view_inspect_video(self, event: ToolsView.InspectVideo) -> None:
        if not self._guard_not_busy("当前已有任务正在运行。"):
            return
        self._run_preview_task(
            target=event.target, parts=None, probe_subtitles=False, source="tools"
        )

    def on_tools_view_save_cover(self, event: ToolsView.SaveCover) -> None:
        self._start_cover_task(target=event.target, request=event.request, task_kind="tools")

    def on_tools_view_export_digest(self, event: ToolsView.ExportDigest) -> None:
        if not self._guard_not_busy():
            return
        self._run_sdk_task(
            task_kind="tools_digest",
            label=f"导出 AI 摘要 · {event.target}",
            auth_error="需要登录后才能导出 AI 摘要。",
            execute=lambda client, on_event, cancel: client.download_digest(
                event.target, event.request, on_event=on_event, cancel=cancel
            ),
        )

    def on_tools_view_export_list(self, event: ToolsView.ExportList) -> None:
        if not self._guard_not_busy():
            return
        self._run_sdk_task(
            task_kind="tools_list",
            label=f"提取批量清单 · {event.target}",
            auth_error="需要登录后才能提取批量清单。",
            execute=lambda client, on_event, cancel: client.export_list(
                event.target, event.request, on_event=on_event, cancel=cancel
            ),
        )

    def _start_cover_task(self, *, target: str, request: CoverRequest, task_kind: str) -> None:
        if not self._guard_not_busy():
            return
        self._run_sdk_task(
            task_kind=task_kind,
            label=f"保存封面 · {target}",
            auth_error="需要登录后才能获取视频封面。",
            execute=lambda client, on_event, cancel: client.download_cover(
                target, request, on_event=on_event, cancel=cancel
            ),
        )

    @work(exclusive=True)
    async def _run_preview_task(
        self,
        *,
        target: str,
        parts: Optional[str],
        probe_subtitles: bool,
        source: str = "download",
    ) -> None:
        dock = self.query_one("#task-dock", TaskDock)
        action_name = "探查字幕轨道" if probe_subtitles else "解析视频信息"
        self._active_cancel = CancelToken()
        self._set_busy(True)
        dock.begin_task(f"{action_name} · {target}")

        if not await self._ensure_logged_in():
            self._active_cancel = None
            self._set_busy(False)
            dock.finish_task(label=action_name, error="需要登录后才能解析目标。")
            return

        def _execute() -> PreviewFinishedMessage:
            with self._build_client() as client:
                if probe_subtitles:
                    tracks = client.list_subtitles(target, parts=parts)
                    return PreviewFinishedMessage(source=source, subtitles=tracks)
                meta = client.resolve_video(target, parts=parts)
                return PreviewFinishedMessage(source=source, meta=meta)

        try:
            msg = await asyncio.to_thread(_execute)
        except BiliError as exc:
            msg = PreviewFinishedMessage(source=source, error=exc.message)
        except Exception as exc:
            msg = PreviewFinishedMessage(source=source, error=str(exc))
        self.post_message(msg)

    # ── Comments Handler ──────────────────────────────────────────────────

    def on_comments_view_start_comments(self, event: CommentsView.StartComments) -> None:
        if not self._guard_not_busy():
            return
        scope = (
            "楼中楼"
            if event.request.root_id
            else ("完整回复树" if event.request.with_replies else "主评论")
        )
        self._run_sdk_task(
            task_kind="comments",
            label=f"导出{scope} · {event.target}",
            auth_error="需要登录后才能导出评论。",
            execute=lambda client, on_event, cancel: client.download_comments(
                event.target, event.request, on_event=on_event, cancel=cancel
            ),
        )

    # ── Batch Handler ─────────────────────────────────────────────────────

    def on_batch_view_start_batch(self, event: BatchView.StartBatch) -> None:
        if not self._guard_not_busy():
            return
        self._run_sdk_task(
            task_kind="batch",
            label=f"批量任务（{len(event.targets)} 项）",
            auth_error="需要登录后才能执行批量任务。",
            execute=lambda client, on_event, cancel: client.download_batch(
                event.targets,
                media_request=event.media_request,
                subtitle_request=event.subtitle_request,
                comment_request=event.comment_request,
                on_event=on_event,
                cancel=cancel,
            ),
        )

    # ── Account Handlers ──────────────────────────────────────────────────

    def on_account_view_login_requested(self, _event: AccountView.LoginRequested) -> None:
        if self._busy:
            self.notify("请等待当前任务结束后再登录。", severity="warning")
            return
        self._run_manual_login()

    @work(exclusive=True)
    async def _run_manual_login(self) -> None:
        result = await self.push_screen_wait(
            QrLoginModal(self._build_client, no_color=self._no_color)
        )
        if result is not None:
            self._apply_login_result(result)

    def on_account_view_status_check_requested(
        self, _event: AccountView.StatusCheckRequested
    ) -> None:
        if self._busy:
            self.notify("当前已有任务正在运行。", severity="warning")
            return
        self._run_auth_check()

    @work(exclusive=True)
    async def _run_auth_check(self) -> None:
        self._set_busy(True)
        self.query_one("#task-dock", TaskDock).log_line(
            "正在只读检查登录与续期状态...", style="dim"
        )
        try:
            status = await asyncio.to_thread(self._check_auth_sync)
            self.post_message(AuthCheckedMessage(status=status))
        except BiliError as exc:
            self.post_message(AuthCheckedMessage(error=exc.message))
        except Exception as exc:
            self.post_message(AuthCheckedMessage(error=str(exc)))

    def on_account_view_logout_requested(self, _event: AccountView.LogoutRequested) -> None:
        if self._busy:
            self.notify("请等待当前任务结束后再退出登录。", severity="warning")
            return
        self._run_logout_flow()

    @work(exclusive=True)
    async def _run_logout_flow(self) -> None:
        confirmed = await self.push_screen_wait(
            ConfirmModal(
                "退出登录",
                "确认清除本地保存的 session.json 登录会话？后续下载前需重新扫码登录。",
                confirm_label="确认清除",
                confirm_variant="error",
            )
        )
        if not confirmed:
            return
        try:
            await asyncio.to_thread(self._logout_sync)
        except BiliError as exc:
            self.notify(exc.message, severity="error")
            return
        self._auth_status = AuthStatus(logged_in=False, online_verified=False)
        self.query_one("#account-view", AccountView).update_auth_status(self._auth_status)
        self._refresh_status_indicators()
        self.query_one("#task-dock", TaskDock).log_line("已清除本地登录会话。", style="green")
        self.notify("已清除本地登录会话。")

    def _logout_sync(self) -> None:
        with self._build_client() as client:
            client.logout()

    # ── Settings Handlers ─────────────────────────────────────────────────

    def _apply_session_config(self, config: AppConfig, proxy_override: Optional[str]) -> None:
        self.config = config
        self.proxy_override = proxy_override
        self.query_one("#download-view", DownloadView).apply_config(config, sync_controls=True)
        self.query_one("#comments-view", CommentsView).apply_config(config)
        self.query_one("#batch-view", BatchView).apply_config(config)
        self.query_one("#tools-view", ToolsView).apply_config(config, sync_controls=True)
        self._refresh_status_indicators()

    def on_settings_view_config_applied(self, event: SettingsView.ConfigApplied) -> None:
        self._apply_session_config(event.config, event.proxy_override)
        self.query_one("#task-dock", TaskDock).log_line(
            f"已更新本次会话设置（网络：{proxy_display_label(self._effective_proxy())}）。",
            style="green",
        )
        self.notify("已应用到本次会话。")

    def on_settings_view_export_requested(self, event: SettingsView.ExportRequested) -> None:
        self._apply_session_config(event.config, event.proxy_override)
        self._run_export_config(event.config)

    @work(exclusive=True)
    async def _run_export_config(self, cfg: AppConfig) -> None:
        default_dest = self.config_path
        if default_dest.exists():
            default_dest = default_dest.with_name(f"{default_dest.stem}.exported.toml")
        dest = await self.push_screen_wait(ExportConfigModal(default_dest))
        if dest is None:
            return
        try:
            written = write_config(dest, cfg, overwrite=False, strip_proxy_auth=True)
        except BiliError as exc:
            if exc.code == ErrorCode.FILE_CONFLICT:
                self.notify("目标文件已存在，未修改原配置。", severity="warning")
            else:
                self.notify(f"导出失败：{exc.message}", severity="error")
            return
        display = compact_path(written)
        self.query_one("#task-dock", TaskDock).log_line(f"已安全导出配置：{display}", style="green")
        self.notify(f"配置已导出到 {display}")

    # ── Worker Completion Message Handlers ────────────────────────────────

    def on_sdk_event_message(self, message: SdkEventMessage) -> None:
        self.query_one("#task-dock", TaskDock).handle_event(message.event)

    def on_task_finished_message(self, message: TaskFinishedMessage) -> None:
        self._active_cancel = None
        self._set_busy(False)
        dock = self.query_one("#task-dock", TaskDock)
        dock.finish_task(
            label=message.label,
            result=message.result,
            batch=message.batch,
            error=message.error,
        )
        if message.task_kind == "download" and message.result is not None:
            self.query_one("#download-view", DownloadView).show_task_result(message.result)
        elif message.task_kind == "tools" and message.result is not None:
            self.query_one("#tools-view", ToolsView).show_task_result(
                message.result, subject="封面"
            )
        elif message.task_kind == "tools_digest" and message.result is not None:
            self.query_one("#tools-view", ToolsView).show_task_result(
                message.result, subject="摘要"
            )
        elif message.task_kind == "tools_list" and message.result is not None:
            self.query_one("#tools-view", ToolsView).show_task_result(
                message.result, subject="清单"
            )
        elif message.task_kind == "comments" and message.result is not None:
            self.query_one("#comments-view", CommentsView).show_result(message.result)
        elif message.batch is not None:
            self.query_one("#batch-view", BatchView).show_batch_result(message.batch)

    def on_preview_finished_message(self, message: PreviewFinishedMessage) -> None:
        self._active_cancel = None
        self._set_busy(False)
        dock = self.query_one("#task-dock", TaskDock)
        dl_view = self.query_one("#download-view", DownloadView)
        tools_view = self.query_one("#tools-view", ToolsView)
        if message.error is not None:
            dock.finish_task(label="解析预览", error=message.error)
            self.notify(message.error, severity="error")
        elif message.meta is not None:
            dock.finish_task(label="解析预览", result=None)
            if message.source == "tools":
                tools_view.show_video_meta(message.meta)
            else:
                dl_view.show_video_preview(message.meta)
            dock.log_line(
                f"解析成功：{message.meta.bvid}《{sanitize_text(message.meta.title)}》",
                style="green",
            )
        elif message.subtitles is not None:
            dock.finish_task(label="探查字幕", result=None)
            dl_view.show_subtitle_preview(message.subtitles)
            dock.log_line("字幕轨道探查完成。", style="green")

    def on_auth_checked_message(self, message: AuthCheckedMessage) -> None:
        self._set_busy(False)
        dock = self.query_one("#task-dock", TaskDock)
        account_view = self.query_one("#account-view", AccountView)
        if message.error is not None:
            account_view.update_auth_status(None, error=message.error)
            dock.log_line(f"账号状态检查失败：{message.error}", style="red")
            self.notify(message.error, severity="error")
            return
        self._auth_status = message.status
        account_view.update_auth_status(message.status)
        self._refresh_status_indicators()
        if message.status and message.status.logged_in:
            dock.log_line(
                f"账号状态正常：{sanitize_text(message.status.uname or '')}", style="green"
            )
        else:
            dock.log_line("当前未登录或会话已失效。", style="yellow")


def run(
    *,
    config: Optional[AppConfig] = None,
    config_path: Optional[Path] = None,
    session_dir: Optional[Path] = None,
    proxy: Optional[str] = None,
    no_color: bool = False,
) -> int:
    """Launch the full-screen Textual TUI."""
    if os.environ.get("TERM") == "dumb":
        sys.stderr.write(
            "[错误] 当前终端为 TERM=dumb，无法启动全屏交互界面；"
            "请改用命令行子命令（例如 bili-dl download <URL> 或 bili-dl --help）。\n"
        )
        return 2

    app = BiliTuiApp(
        config=config,
        config_path=config_path,
        session_dir=session_dir,
        proxy=proxy,
        no_color=no_color,
    )
    code = app.run()
    return code if isinstance(code, int) else 0
