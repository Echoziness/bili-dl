"""Account & QR login modal (Stage 2 progressive disclosure)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ...auth.service import AuthStatus
from ..runner import compact_path, sanitize_text


class AccountModal(ModalScreen[None]):
    """Read-only account status sheet with QR login trigger and logout confirmation."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "关闭", priority=True),
    ]

    class LoginRequested(Message):
        """User clicked QR login / switch account."""

    class StatusCheckRequested(Message):
        """User explicitly requested read-only online auth_status() verification."""

    class LogoutRequested(Message):
        """User clicked logout (app confirms via ConfirmModal before clearing)."""

    def __init__(
        self,
        *,
        session_file: Path,
        has_local_session: bool,
        auth_status: Optional[AuthStatus] = None,
        busy: bool = False,
    ) -> None:
        super().__init__()
        self._session_file = session_file
        self._has_local_session = has_local_session
        self._auth_status = auth_status
        self._busy = busy

    def compose(self) -> ComposeResult:
        storage_brief = (
            "Windows DPAPI 加密 session.json"
            if sys.platform == "win32"
            else "单一 0o600 session.json"
        )
        storage_note = (
            "· 登录凭证使用 Windows 当前用户 DPAPI 加密存入 session.json，磁盘绝不写明文 Cookie。\n"
            if sys.platform == "win32"
            else "· 登录凭证仅保存在 0o600 权限的 session.json，磁盘绝不写明文 Cookie。\n"
        )
        with Vertical(id="modal-box"):
            with Horizontal(classes="sheet-modal-header"):
                yield Static(Text("账号与扫码"), classes="modal-title")
                yield Button("×", id="btn-acc-close", compact=True, flat=True)
            yield Static(
                Text(f"独立扫码登录 · {storage_brief} · 每日自动续期事务"),
                classes="sheet-subtitle",
            )

            with Vertical(classes="surface-sheet"):
                yield Static(Text(""), id="acc-local-line", classes="kv-line")
                yield Static(Text(""), id="acc-online-line", classes="kv-line")
                yield Static(Text(""), id="acc-renewal-line", classes="kv-line")

            with Horizontal(classes="action-bar"):
                yield Button("扫码登录 / 切换", id="btn-acc-login", variant="primary", flat=True)
                yield Button("检查状态（只读）", id="btn-acc-check", flat=True)
                yield Button("退出登录", id="btn-acc-logout", variant="error", flat=True)

            yield Static(
                Text(
                    f"{storage_note}"
                    "·「检查状态」严格只读，不会改动或刷新本地会话。\n"
                    "· 执行任务若未登录，将自动弹出全屏高清二维码并在登录后继续。",
                    style="dim",
                ),
                classes="subtle-note",
            )

    def on_mount(self) -> None:
        self.update_local_session(self._session_file, self._has_local_session)
        self.update_auth_status(self._auth_status)
        self.set_busy(self._busy)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for bid in ("btn-acc-login", "btn-acc-check", "btn-acc-logout"):
            self.query_one(f"#{bid}", Button).disabled = busy

    def update_local_session(self, session_file: Path, exists: bool) -> None:
        self._session_file = session_file
        self._has_local_session = exists
        path_label = compact_path(session_file)
        if exists:
            line = Text.assemble(
                ("本地会话  ", "dim"),
                ("● 已保存 ", "green"),
                (path_label, "dim"),
            )
        else:
            line = Text.assemble(
                ("本地会话  ", "dim"),
                ("○ 未登录（尚无 ", "yellow"),
                (path_label, "dim"),
                ("）", "yellow"),
            )
        self.query_one("#acc-local-line", Static).update(line)

    def update_auth_status(
        self,
        status: Optional[AuthStatus],
        *,
        error: Optional[str] = None,
    ) -> None:
        self._auth_status = status
        online_w = self.query_one("#acc-online-line", Static)
        renewal_w = self.query_one("#acc-renewal-line", Static)

        if error is not None:
            online_w.update(
                Text.assemble(("在线状态  ", "dim"), (f"检查失败：{sanitize_text(error)}", "red"))
            )
            return

        if status is None:
            online_w.update(Text("在线状态  未检查（启动不主动联网，按需只读查询）", style="dim"))
            renewal_w.update(Text("自动续期  —", style="dim"))
            return

        if status.logged_in:
            uname = sanitize_text(status.uname or "已登录")
            online_w.update(
                Text.assemble(("在线状态  ", "dim"), ("● ", "green"), (f"已登录：{uname}", "bold"))
            )
        else:
            online_w.update(
                Text.assemble(("在线状态  ", "dim"), ("○ 未登录或会话已失效", "yellow"))
            )

        if status.pending_confirmation:
            renewal_text, renewal_style = "已启用（待完成上次续期确认）", "yellow"
        elif status.auto_renewal_enabled:
            renewal_text, renewal_style = "已启用", "green"
        else:
            renewal_text, renewal_style = "未启用", "dim"

        extra = ""
        if status.renewal_required is True:
            extra = " · 服务端建议续期（下次任务自动执行）"
        elif status.renewal_required is False:
            extra = " · 当前无需续期"
        renewal_w.update(
            Text.assemble(("自动续期  ", "dim"), (renewal_text + extra, renewal_style))
        )

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-acc-login":
            self.post_message(self.LoginRequested())
        elif bid == "btn-acc-check":
            self.post_message(self.StatusCheckRequested())
        elif bid == "btn-acc-logout":
            self.post_message(self.LogoutRequested())
        elif bid == "btn-acc-close":
            self.dismiss(None)
        else:
            return
        event.stop()
