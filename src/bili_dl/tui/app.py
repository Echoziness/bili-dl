"""Product-first single-stage Textual application shell with progressive-disclosure modals."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Optional, TypeVar

from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Footer, Input, TextArea

from .. import __version__
from ..auth.service import AuthStatus, LoginResult, LogoutResult
from ..client import BiliClient
from ..content.search import SearchResult, requires_auth_for_query
from ..core.config import AppConfig, proxy_display_label, write_config
from ..core.errors import BiliError, ErrorCode
from ..core.events import STAGE_LABELS, CancelToken, Event, ProgressEvent, StageEvent
from ..core.models import BatchResult, SearchRequest, TaskResult
from ..core.paths import SESSION_FILENAME, default_config_file
from ..core.queue import QueueEvent, TaskQueue, TaskSnapshot, TaskSpec
from ..targets.query import parse_scope
from .modals import AccountModal, BatchModal, SettingsModal
from .runner import QueueEventMessage, SdkEventMessage, compact_path, sanitize_text
from .theme import CUSTOM_THEMES, THEME_CYCLE, THEME_LABELS
from .views import MainStage, TopBar
from .widgets import ConfirmModal, ExportConfigModal, HelpModal, PillGroup, QrLoginModal, TaskDock

_COMPACT_TOPBAR_BREAKPOINT = 86
_ScreenT = TypeVar("_ScreenT", bound=Screen[Any])
_T = TypeVar("_T")


@dataclass
class _BatchGroupTracker:
    """Tracks ordered completion of a multi-target submission sharing one TaskQueue group_id."""

    label: str
    task_ids: tuple[str, ...]
    finished: dict[str, TaskResult] = field(default_factory=dict)


class BiliTuiApp(App[int]):
    """Thin Textual TUI shell strictly consuming public BiliClient SDK APIs."""

    TITLE = "bili-dl"
    SUB_TITLE = f"v{__version__}"
    CSS_PATH = "styles.tcss"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+b", "open_batch", "批量", show=True, priority=True),
        Binding("ctrl+a", "open_account", "账号", show=True, priority=True),
        Binding("ctrl+s", "open_settings", "偏好", show=True, priority=True),
        Binding("ctrl+l", "toggle_logs", "日志", show=True, priority=True),
        Binding("ctrl+t", "cycle_theme", "主题", show=True, priority=True),
        Binding("f1", "show_help", "帮助", show=True, priority=True),
        Binding("ctrl+q", "request_quit", "退出", show=True, priority=True),
        Binding("escape", "handle_escape", "取消/返回", show=True),
        Binding("slash", "focus_input", "输入链接", show=False),
        Binding("question_mark", "show_help", "帮助", show=False),
        Binding("l", "toggle_logs", "日志", show=False),
        Binding("t", "cycle_theme", "主题", show=False),
        Binding("q", "request_quit", "退出", show=False),
        Binding("v", "stage_action('video')", "下载视频", show=False),
        Binding("m", "stage_action('all')", "视+音", show=False),
        Binding("c", "stage_action('cover')", "保存封面", show=False),
        Binding("a", "stage_action('audio')", "提取音频", show=False),
        Binding("d", "stage_action('digest')", "视频文稿", show=False),
        Binding("s", "stage_action('subtitle')", "下载字幕", show=False),
        Binding("r", "stage_action('comments')", "导出评论", show=False),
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
            from textual.filter import Monochrome

            self.no_color = True
            self._filters.append(Monochrome())

        self._op_busy = False
        self._embed_metadata = True
        self._active_cancel: Optional[CancelToken] = None
        self._auth_status: Optional[AuthStatus] = None
        self._theme_index = 0
        self._task_subjects: dict[str, str] = {}
        self._batch_groups: dict[str, _BatchGroupTracker] = {}
        self._queue = TaskQueue(self._build_client, max_workers=1)
        self._queue.subscribe(self._on_queue_event)
        for theme in CUSTOM_THEMES:
            self.register_theme(theme)

    @property
    def _busy(self) -> bool:
        if self._op_busy:
            return True
        snap = self._queue.snapshot()
        return snap.active_count > 0 or snap.queued_count > 0

    def _on_queue_event(self, event: QueueEvent) -> None:
        with contextlib.suppress(Exception):
            self.post_message(QueueEventMessage(event))

    def _build_client(self) -> BiliClient:
        if self._custom_client_factory is not None:
            return self._custom_client_factory()
        return BiliClient(
            config=self.config, proxy=self.proxy_override, session_dir=self.session_dir
        )

    def _session_file(self) -> Path:
        return self.config.resolved_session_dir(self.session_dir) / SESSION_FILENAME

    def _find_screen(self, cls: type[_ScreenT]) -> Optional[_ScreenT]:
        return next((s for s in reversed(self.screen_stack) if isinstance(s, cls)), None)

    def _is_typing_focused(self) -> bool:
        return isinstance(self.focused, (Input, TextArea))

    def _on_main_screen(self) -> bool:
        return len(self.screen_stack) == 1

    def compose(self) -> ComposeResult:
        yield TopBar(no_color=self._no_color, id="top-bar")
        yield MainStage(self.config, embed_metadata=self._embed_metadata, id="main-stage")
        yield TaskDock(id="task-dock")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = THEME_CYCLE[0]
        self.query_one("#top-bar", TopBar).set_compact(self.size.width < _COMPACT_TOPBAR_BREAKPOINT)
        self._refresh_account_indicators()
        self.query_one("#task-dock", TaskDock).log_line(
            f"bili-dl v{__version__} 就绪（零启动网络探测；按 Ctrl+L 打开日志，按 F1/? 查看快捷键）。",
            style="dim",
        )

    def on_resize(self, event: events.Resize) -> None:
        self.query_one("#top-bar", TopBar).set_compact(
            event.size.width < _COMPACT_TOPBAR_BREAKPOINT
        )

    def _refresh_account_indicators(self) -> None:
        session_file = self._session_file()
        has_local = session_file.is_file()
        if self._auth_status is not None and self._auth_status.logged_in:
            label, logged_in = (self._auth_status.uname or "已登录"), True
        elif self._auth_status is not None:
            label, logged_in = "未登录", False
        else:
            label, logged_in = ("本地会话", True) if has_local else ("未登录", False)
        self.query_one("#top-bar", TopBar).update_account(label, logged_in=logged_in)
        if acc := self._find_screen(AccountModal):
            acc.update_local_session(session_file, has_local)
            if self._auth_status is not None:
                acc.update_auth_status(self._auth_status)

    def on_unmount(self) -> None:
        self._queue.unsubscribe(self._on_queue_event)
        self._queue.shutdown()

    def _get_dock(self) -> Optional[TaskDock]:
        if not self.is_running:
            return None
        try:
            return self.query_one("#task-dock", TaskDock)
        except NoMatches:
            return None

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self._op_busy = busy
        self.query_one("#main-stage", MainStage).set_busy(busy)
        if batch := self._find_screen(BatchModal):
            batch.set_busy(busy or bool(self._batch_groups), status_text=status_text)
        if acc := self._find_screen(AccountModal):
            acc.set_busy(busy)

    # ── Navigation & Global Actions ───────────────────────────────────────

    def action_focus_input(self) -> None:
        if self._on_main_screen() and not self._is_typing_focused():
            self.query_one("#main-stage", MainStage).focus_input()

    def action_stage_action(self, action_name: str) -> None:
        if self._on_main_screen() and not self._is_typing_focused():
            stage = self.query_one("#main-stage", MainStage)
            if stage.has_content:
                stage.trigger_action(action_name)

    def action_handle_escape(self) -> None:
        if self._busy:
            self.action_cancel_active_task()
            return
        if not self._on_main_screen():
            return
        stage = self.query_one("#main-stage", MainStage)
        if self._is_typing_focused():
            if stage.has_content:
                stage.query_one("#btn-act-video").focus()
            else:
                self.set_focus(None)
        elif stage.has_content or stage.has_search:
            stage.reset_to_empty()

    def action_open_batch(self) -> None:
        if isinstance(self.screen, BatchModal):
            self.screen.action_close_or_cancel()
        elif self._on_main_screen():
            self.push_screen(
                BatchModal(
                    self.config,
                    embed_metadata=self._embed_metadata,
                    busy=self._op_busy or bool(self._batch_groups),
                )
            )

    def action_open_account(self) -> None:
        if isinstance(self.screen, AccountModal):
            self.screen.dismiss(None)
        elif self._on_main_screen():
            sf = self._session_file()
            self.push_screen(
                AccountModal(
                    session_file=sf,
                    has_local_session=sf.is_file(),
                    auth_status=self._auth_status,
                    busy=self._busy,
                )
            )

    def action_open_settings(self) -> None:
        if isinstance(self.screen, SettingsModal):
            self.screen.dismiss(None)
        elif self._on_main_screen():
            self.push_screen(
                SettingsModal(
                    self.config,
                    session_dir=self.session_dir,
                    proxy_override=self.proxy_override,
                    embed_metadata=self._embed_metadata,
                    current_theme=self.theme,
                )
            )

    def on_top_bar_open_modal(self, event: TopBar.OpenModal) -> None:
        {
            "batch": self.action_open_batch,
            "account": self.action_open_account,
            "settings": self.action_open_settings,
        }[event.name]()

    def action_toggle_logs(self) -> None:
        self.query_one("#task-dock", TaskDock).toggle_log_drawer()

    def _apply_theme(self, theme_name: str, *, notify: bool = True) -> None:
        if theme_name not in THEME_CYCLE:
            return
        self._theme_index = THEME_CYCLE.index(theme_name)
        self.theme = theme_name
        if cfg := self._find_screen(SettingsModal):
            cfg.query_one("#cfg-theme", PillGroup).set_value_silent(theme_name)
        if notify:
            self.notify(f"已切换主题：{THEME_LABELS.get(theme_name, theme_name)}")

    def action_cycle_theme(self) -> None:
        self._apply_theme(THEME_CYCLE[(self._theme_index + 1) % len(THEME_CYCLE)], notify=True)

    def action_show_help(self) -> None:
        if isinstance(self.screen, HelpModal):
            self.screen.dismiss(None)
        else:
            self.push_screen(HelpModal())

    def action_cancel_active_task(self) -> None:
        if (
            self._op_busy
            and self._active_cancel is not None
            and not self._active_cancel.is_cancelled
        ):
            self._active_cancel.cancel()
            self.query_one("#task-dock", TaskDock).mark_cancelling()
            if batch := self._find_screen(BatchModal):
                batch.update_live_status("◌ 正在安全取消当前任务...")
            self.notify("正在取消当前任务...", severity="warning")
            return

        if isinstance(self.screen, BatchModal) and self._batch_groups:
            for gid in list(self._batch_groups):
                self._queue.cancel_group(gid)
            self.query_one("#task-dock", TaskDock).mark_cancelling()
            self.screen.update_live_status("◌ 正在安全取消批量任务...")
            self.notify("正在取消批量任务...", severity="warning")
            return

        snap = self._queue.snapshot()
        if snap.running:
            for running_item in snap.running:
                self._queue.cancel(running_item.id)
            self.query_one("#task-dock", TaskDock).mark_cancelling()
            self.notify("正在取消当前任务...", severity="warning")

    def action_request_quit(self) -> None:
        if self._active_cancel is not None:
            self._active_cancel.cancel()
        self._queue.unsubscribe(self._on_queue_event)
        self._queue.shutdown()
        self.exit(0)

    def on_task_dock_cancel_requested(self, _event: TaskDock.CancelRequested) -> None:
        self.action_cancel_active_task()

    def on_batch_modal_cancel_requested(self, _event: BatchModal.CancelRequested) -> None:
        self.action_cancel_active_task()

    def on_sdk_event_message(self, message: SdkEventMessage) -> None:
        dock = self._get_dock()
        if dock is None:
            return
        dock.handle_event(message.event)
        if (batch := self._find_screen(BatchModal)) and self._op_busy:
            self._update_batch_modal_event(batch, message.event)

    def _update_batch_modal_event(self, batch: BatchModal, ev: Event) -> None:
        if isinstance(ev, StageEvent):
            batch.update_live_status(
                f"⟳ {STAGE_LABELS.get(ev.stage, ev.stage)}"
                + (f" · {ev.detail}" if ev.detail else "")
            )
        elif isinstance(ev, ProgressEvent) and ev.unit == "items":
            batch.update_live_status(f"⟳ {ev.label} · 已获取 {ev.completed} 条")

    def on_queue_event_message(self, message: QueueEventMessage) -> None:
        dock = self._get_dock()
        if dock is None:
            return
        ev = message.event
        snap = self._queue.snapshot()

        if ev.kind == "task_queued" and ev.task is not None:
            dock.update_queued_count(snap.queued_count)
            dock.log_line(f"已加入队列：{ev.task.label}", style="dim")
            return

        if ev.kind == "task_started" and ev.task is not None:
            dock.begin_task(ev.task.label, queued=snap.queued_count)
            if ev.task.group_id in self._batch_groups and (batch := self._find_screen(BatchModal)):
                tracker = self._batch_groups[ev.task.group_id]
                done_so_far = len(tracker.finished) + 1
                batch.set_busy(
                    True,
                    status_text=f"⟳ {tracker.label} ({done_so_far}/{len(tracker.task_ids)})",
                )
            return

        if ev.kind == "task_updated" and ev.sdk_event is not None:
            dock.handle_event(ev.sdk_event)
            if (
                ev.task is not None
                and ev.task.group_id in self._batch_groups
                and (batch := self._find_screen(BatchModal))
            ):
                self._update_batch_modal_event(batch, ev.sdk_event)
            return

        if ev.kind == "task_finished" and ev.task is not None:
            self._handle_queue_task_finished(ev.task, dock, snap.active_count, snap.queued_count)

    def _handle_queue_task_finished(
        self, task: TaskSnapshot, dock: TaskDock, active_count: int, queued_count: int
    ) -> None:
        result = task.to_result()
        idle = active_count == 0 and queued_count == 0

        if task.group_id is not None and task.group_id in self._batch_groups:
            tracker = self._batch_groups[task.group_id]
            tracker.finished[task.id] = result
            if len(tracker.finished) < len(tracker.task_ids):
                return
            del self._batch_groups[task.group_id]
            batch_res = BatchResult(items=tuple(tracker.finished[tid] for tid in tracker.task_ids))
            if batch := self._find_screen(BatchModal):
                batch.set_busy(self._op_busy or bool(self._batch_groups))
                batch.show_batch_result(batch_res)
            if idle:
                dock.finish_task(label=tracker.label, batch=batch_res)
            else:
                dock.update_queued_count(queued_count)
                dock.log_line(f"批量完成：{tracker.label}", style="green")
            return

        if subject := self._task_subjects.pop(task.id, ""):
            self.query_one("#main-stage", MainStage).show_task_result(result, subject=subject)
        if idle:
            dock.finish_task(label=task.label, result=result)
        else:
            dock.update_queued_count(queued_count)
            dock.log_line(
                f"任务结束（{task.state.value}）：{task.label}",
                style="green" if task.ok else "yellow",
            )

    # ── Shared Auth & Inline Background Execution ─────────────────────────

    def _check_auth_sync(self) -> AuthStatus:
        with self._build_client() as client:
            return client.auth_status()

    def _logout_sync(self) -> LogoutResult:
        with self._build_client() as client:
            return client.logout()

    async def _ensure_logged_in(self) -> bool:
        dock = self.query_one("#task-dock", TaskDock)
        try:
            status = await asyncio.to_thread(self._check_auth_sync)
        except BiliError as exc:
            dock.log_line(f"登录状态检查失败：{exc.message}", style="red")
            self.notify(exc.message, severity="error")
            return False

        self._auth_status = status
        self._refresh_account_indicators()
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
        self._queue.invalidate_executors()
        self._refresh_account_indicators()
        self.query_one("#task-dock", TaskDock).log_line(
            f"登录成功：{sanitize_text(result.uname)}", style="green"
        )
        self.notify(f"已登录：{sanitize_text(result.uname)}")

    def _guard_not_busy(self, message: str = "当前已有操作正在进行，请稍候或按 Esc 取消。") -> bool:
        if self._op_busy:
            self.notify(message, severity="warning")
            return False
        return True

    def _enqueue_or_login(
        self, *, label: str, auth_error: str, on_ready: Callable[[], None]
    ) -> None:
        if self._auth_status is not None and self._auth_status.logged_in:
            on_ready()
            return
        if self._guard_not_busy():
            self._enqueue_with_auth(auth_error=auth_error, label=label, on_ready=on_ready)

    @work(exclusive=True)
    async def _enqueue_with_auth(
        self, *, auth_error: str, label: str, on_ready: Callable[[], None]
    ) -> None:
        self._set_busy(True, status_text=f"⟳ {label}")
        ok = await self._ensure_logged_in()
        self._set_busy(False)
        if not ok:
            if dock := self._get_dock():
                dock.finish_task(label=label, error=auth_error)
            return
        on_ready()

    @staticmethod
    def _search_needs_login(request: SearchRequest) -> bool:
        if not request.scope or not request.scope.strip():
            return False
        try:
            scope = parse_scope(request.scope, allow_bare_uid=True)
        except BiliError:
            return False
        return requires_auth_for_query(scope, request.search_type or scope.default_type)

    @work(exclusive=True)
    async def _run_background(
        self,
        *,
        label: str,
        require_login: bool,
        auth_error: str,
        worker: Callable[[BiliClient, Callable[[Event], None], CancelToken], _T],
        on_success: Callable[[_T], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        dock = self.query_one("#task-dock", TaskDock)
        cancel = CancelToken()
        self._active_cancel = cancel
        self._set_busy(True, status_text=f"⟳ {label}")
        dock.begin_task(label)

        if require_login and not await self._ensure_logged_in():
            self._active_cancel = None
            self._set_busy(False)
            dock.finish_task(label=label, error=auth_error)
            return

        def _exec() -> _T:
            def _on_event(ev: Event) -> None:
                self.post_message(SdkEventMessage(ev))

            with self._build_client() as client:
                return worker(client, _on_event, cancel)

        try:
            outcome = await asyncio.to_thread(_exec)
        except BiliError as exc:
            self._active_cancel = None
            self._set_busy(False)
            dock.finish_task(label=label, error=exc.message)
            if on_error is not None:
                on_error(exc.message)
            else:
                self.notify(exc.message, severity="error")
            return
        except Exception as exc:
            err = str(exc)
            self._active_cancel = None
            self._set_busy(False)
            dock.finish_task(label=label, error=err)
            if on_error is not None:
                on_error(err)
            else:
                self.notify(err, severity="error")
            return

        self._active_cancel = None
        self._set_busy(False)
        on_success(outcome)

    def _run_logged_in(
        self,
        *,
        label: str,
        auth_error: str,
        worker: Callable[[BiliClient, Callable[[Event], None], CancelToken], _T],
        on_success: Callable[[_T], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._run_background(
            label=label,
            require_login=True,
            auth_error=auth_error,
            worker=worker,
            on_success=on_success,
            on_error=on_error,
        )

    # ── Stage, Batch, Account & Settings Handlers ─────────────────────────

    def on_main_stage_resolve_requested(self, event: MainStage.ResolveRequested) -> None:
        if not self._guard_not_busy("当前已有任务正在运行。"):
            return
        target = event.target

        def _done(info: Any) -> None:
            dock = self.query_one("#task-dock", TaskDock)
            dock.finish_task(label="识别视频", result=None)
            self.query_one("#main-stage", MainStage).show_resolved(target, info)
            dock.log_line(
                f"识别成功：{info.meta.bvid}《{sanitize_text(info.meta.title)}》", style="green"
            )

        self._run_logged_in(
            label=f"识别视频 · {target}",
            auth_error="需要登录后才能识别视频。",
            worker=lambda c, _ev, _cancel: c.inspect_video(target),
            on_success=_done,
        )

    def on_main_stage_scope_url_detected(self, event: MainStage.ScopeUrlDetected) -> None:
        if self._guard_not_busy("当前已有任务正在运行。"):
            self.push_screen(
                BatchModal(
                    self.config,
                    embed_metadata=self._embed_metadata,
                    initial_list_url=event.target,
                    auto_extract=True,
                    busy=self._busy,
                )
            )

    def on_main_stage_search_requested(self, event: MainStage.SearchRequested) -> None:
        if not self._guard_not_busy("当前已有任务正在运行。"):
            return

        def _done(result: SearchResult) -> None:
            dock = self.query_one("#task-dock", TaskDock)
            dock.finish_task(label=event.label, result=None)
            self.query_one("#main-stage", MainStage).show_search_result(result)
            dock.log_line(
                f"检索完成：{sanitize_text(result.title)}（{len(result.items)} 条）",
                style="green",
            )

        self._run_background(
            label=event.label,
            require_login=self._search_needs_login(event.request),
            auth_error="此范围需要登录后才能检索。",
            worker=lambda c, on_ev, cancel: c.search(event.request, on_event=on_ev, cancel=cancel),
            on_success=_done,
        )

    def on_main_stage_batch_text_detected(self, event: MainStage.BatchTextDetected) -> None:
        if self._guard_not_busy("当前已有任务正在运行。"):
            self.push_screen(
                BatchModal(
                    self.config,
                    embed_metadata=self._embed_metadata,
                    initial_targets_text=event.text,
                    busy=self._busy,
                )
            )

    def on_main_stage_action_requested(self, event: MainStage.ActionRequested) -> None:
        def _submit() -> None:
            snap = self._queue.submit(
                TaskSpec(target=event.target, request=event.request, label=event.label)
            )
            self._task_subjects[snap.id] = event.subject
            if queued := self._queue.snapshot().queued_count:
                self.notify(f"已加入队列（当前排队 {queued} 项）")

        self._enqueue_or_login(
            label=event.label, auth_error="需要登录后才能继续任务。", on_ready=_submit
        )

    def on_batch_modal_fetch_scope_requested(self, event: BatchModal.FetchScopeRequested) -> None:
        if not self._guard_not_busy():
            return

        def _done(result: SearchResult) -> None:
            dock = self.query_one("#task-dock", TaskDock)
            dock.finish_task(label="提取清单", result=None)
            if batch := self._find_screen(BatchModal):
                batch.apply_fetched_result(event.target, result)
            dock.log_line(
                f"已提取清单《{sanitize_text(result.title)}》共 {len(result.items)} 项",
                style="green",
            )

        self._run_background(
            label=f"提取清单 · {event.target}",
            require_login=self._search_needs_login(event.request),
            auth_error="此范围需要登录后才能提取清单。",
            worker=lambda c, on_ev, cancel: c.search(event.request, on_event=on_ev, cancel=cancel),
            on_success=_done,
        )

    def on_batch_modal_save_scope_requested(self, event: BatchModal.SaveScopeRequested) -> None:
        if not self._guard_not_busy():
            return
        cached = event.cached_result
        label = f"保存清单 · {event.target}"

        def _done(res: TaskResult) -> None:
            self.query_one("#task-dock", TaskDock).finish_task(label=label, result=res)
            if res.artifacts:
                self.notify(f"清单已保存：{compact_path(res.artifacts[0].path)}")
            elif res.error:
                self.notify(res.error.message, severity="error")

        self._run_background(
            label=label,
            require_login=(cached is None and self._search_needs_login(event.request)),
            auth_error="此范围需要登录后才能保存清单。",
            worker=(
                (
                    lambda c, on_ev, _cancel: c.save_search(
                        cached, event.request, target=event.target, on_event=on_ev
                    )
                )
                if cached is not None
                else (
                    lambda c, on_ev, cancel: c.export_search(
                        event.request, on_event=on_ev, cancel=cancel
                    )
                )
            ),
            on_success=_done,
        )

    def on_batch_modal_start_batch_requested(self, event: BatchModal.StartBatchRequested) -> None:
        label = f"批量{event.action_label}（{len(event.targets)} 项）"

        def _submit() -> None:
            gid = uuid.uuid4().hex[:10]
            specs = [
                TaskSpec(target=t, request=event.request, label=f"{event.action_label} · {t}")
                for t in event.targets
            ]
            snaps = self._queue.submit_many(specs, group_id=gid)
            self._batch_groups[gid] = _BatchGroupTracker(label, tuple(s.id for s in snaps))
            if batch := self._find_screen(BatchModal):
                batch.set_busy(True, status_text=f"⟳ {label}")

        self._enqueue_or_login(
            label=label, auth_error="需要登录后才能执行批量任务。", on_ready=_submit
        )

    def on_account_modal_login_requested(self, _event: AccountModal.LoginRequested) -> None:
        if self._guard_not_busy("请等待当前任务结束后再登录。"):
            self._run_manual_login()

    @work(exclusive=True)
    async def _run_manual_login(self) -> None:
        if res := await self.push_screen_wait(
            QrLoginModal(self._build_client, no_color=self._no_color)
        ):
            self._apply_login_result(res)

    def on_account_modal_status_check_requested(
        self, _event: AccountModal.StatusCheckRequested
    ) -> None:
        if self._guard_not_busy("当前已有任务正在运行。"):
            self._run_auth_check()

    @work(exclusive=True)
    async def _run_auth_check(self) -> None:
        self._set_busy(True)
        dock = self.query_one("#task-dock", TaskDock)
        dock.log_line("正在只读检查登录与续期状态...", style="dim")
        try:
            status = await asyncio.to_thread(self._check_auth_sync)
        except Exception as exc:
            err = exc.message if isinstance(exc, BiliError) else str(exc)
            self._set_busy(False)
            if acc := self._find_screen(AccountModal):
                acc.update_auth_status(None, error=err)
            dock.log_line(f"账号状态检查失败：{err}", style="red")
            self.notify(err, severity="error")
            return
        self._set_busy(False)
        self._auth_status = status
        self._refresh_account_indicators()
        if status.logged_in:
            dock.log_line(f"账号状态正常：{sanitize_text(status.uname or '')}", style="green")
        else:
            dock.log_line("当前未登录或会话已失效。", style="yellow")

    def on_account_modal_logout_requested(self, _event: AccountModal.LogoutRequested) -> None:
        if self._guard_not_busy("请等待当前任务结束后再退出登录。"):
            self._run_logout_flow()

    @work(exclusive=True)
    async def _run_logout_flow(self) -> None:
        confirmed = await self.push_screen_wait(
            ConfirmModal(
                "退出登录",
                "确认注销当前 B 站会话并清除本地 session.json？后续任务需重新扫码登录。",
                confirm_label="确认注销",
                confirm_variant="error",
            )
        )
        if not confirmed:
            return
        self._set_busy(True)
        try:
            result = await asyncio.to_thread(self._logout_sync)
        except BiliError as exc:
            self.notify(exc.message, severity="error")
            return
        finally:
            self._set_busy(False)
        self._auth_status = AuthStatus(logged_in=False, online_verified=False)
        self._queue.invalidate_executors()
        self._refresh_account_indicators()
        dock = self.query_one("#task-dock", TaskDock)
        for warn in result.warnings:
            dock.log_line(warn.message, style="yellow")
        if result.remote_revoked:
            dock.log_line("已注销远端会话并清除本地登录文件。", style="green")
        else:
            dock.log_line("已清除本地登录会话。", style="green")
        self.notify("已清除本地登录会话。")

    def on_settings_modal_theme_selected(self, event: SettingsModal.ThemeSelected) -> None:
        self._apply_theme(event.theme_name, notify=False)

    def on_settings_modal_config_submitted(self, event: SettingsModal.ConfigSubmitted) -> None:
        self.config, self.proxy_override, self._embed_metadata = (
            event.config,
            event.proxy_override,
            event.embed_metadata,
        )
        self._queue.invalidate_executors()
        self.query_one("#main-stage", MainStage).apply_config(
            event.config, embed_metadata=event.embed_metadata
        )
        if event.export:
            self._run_export_config(event.config)
        else:
            proxy_label = proxy_display_label(self.config.resolved_proxy(self.proxy_override))
            self.query_one("#task-dock", TaskDock).log_line(
                f"已更新本次会话偏好（网络：{proxy_label}）。", style="green"
            )
            self.notify("已应用到本次会话。")

    @work(exclusive=True)
    async def _run_export_config(self, cfg: AppConfig) -> None:
        dest_default = self.config_path
        if dest_default.exists():
            dest_default = dest_default.with_name(f"{dest_default.stem}.exported.toml")
        dest = await self.push_screen_wait(ExportConfigModal(dest_default))
        if dest is None:
            return
        try:
            written = write_config(dest, cfg, overwrite=False, strip_proxy_auth=True)
        except BiliError as exc:
            msg = (
                "目标文件已存在，未修改原配置。"
                if exc.code == ErrorCode.FILE_CONFLICT
                else f"导出失败：{exc.message}"
            )
            self.notify(msg, severity="warning" if exc.code == ErrorCode.FILE_CONFLICT else "error")
            return
        display = compact_path(written)
        self.query_one("#task-dock", TaskDock).log_line(f"已安全导出配置：{display}", style="green")
        self.notify(f"配置已导出到 {display}")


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
