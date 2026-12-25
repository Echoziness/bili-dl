"""Borderless editorial account view with zero-network startup and on-demand verification."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static

from ...auth.service import AuthStatus
from ..runner import compact_path, sanitize_text


class AccountView(VerticalScroll):
    """Account management stage backed strictly by public BiliClient auth APIs."""

    class LoginRequested(Message):
        """User clicked QR login / switch account."""

    class StatusCheckRequested(Message):
        """User explicitly requested read-only online auth_status() verification."""

    class LogoutRequested(Message):
        """User clicked logout (app shows ConfirmModal before clearing session)."""

    def __init__(self, *, id: Optional[str] = "account-view") -> None:
        super().__init__(id=id, classes="stage-scroll")

    def compose(self) -> ComposeResult:
        with Vertical(classes="stage-column"):
            yield Static(Text("账号与会话"), classes="page-title")
            yield Static(
                Text("独立扫码登录 · 单一 0o600 session.json · 每日自动续期事务"),
                classes="page-subtitle",
            )

            with Vertical(id="acc-status-sheet", classes="hero-sheet"):
                yield Static(Text("本地会话  检查中..."), id="acc-local-line", classes="kv-line")
                yield Static(
                    Text("在线状态  未检查（启动不主动联网，按需只读查询）", style="dim"),
                    id="acc-online-line",
                    classes="kv-line",
                )
                yield Static(
                    Text("自动续期  —", style="dim"), id="acc-renewal-line", classes="kv-line"
                )

            with Horizontal(classes="action-bar"):
                yield Button("扫码登录 / 切换", id="btn-acc-login", variant="primary", flat=True)
                yield Button("检查状态（只读）", id="btn-acc-check", flat=True)
                yield Button("退出登录", id="btn-acc-logout", variant="error", flat=True)

            yield Static(
                Text(
                    "说明\n"
                    "  · 登录凭证仅存于受限权限的 session.json，磁盘绝不写入明文 Cookie 文件。\n"
                    "  ·「检查状态」严格只读，不会修改或刷新本地会话。\n"
                    "  · 执行下载或评论任务时若尚未登录，将自动弹出扫码窗口并在完成后续跑。",
                    style="dim",
                ),
                classes="subtle-note",
            )

    def set_busy(self, busy: bool) -> None:
        self.query_one("#btn-acc-login", Button).disabled = busy
        self.query_one("#btn-acc-check", Button).disabled = busy
        self.query_one("#btn-acc-logout", Button).disabled = busy

    def update_local_session(self, session_file: Path, exists: bool) -> None:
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
        online_widget = self.query_one("#acc-online-line", Static)
        renewal_widget = self.query_one("#acc-renewal-line", Static)

        if error is not None:
            online_widget.update(
                Text.assemble(("在线状态  ", "dim"), (f"检查失败：{sanitize_text(error)}", "red"))
            )
            return

        if status is None:
            online_widget.update(
                Text("在线状态  未检查（点击「检查状态」按需只读查询）", style="dim")
            )
            renewal_widget.update(Text("自动续期  —", style="dim"))
            return

        if status.logged_in:
            uname = sanitize_text(status.uname or "未知账号")
            online_widget.update(
                Text.assemble(("在线状态  ", "dim"), ("● ", "green"), (f"已登录：{uname}", "bold"))
            )
        else:
            online_widget.update(
                Text.assemble(("在线状态  ", "dim"), ("○ 未登录或会话已失效", "yellow"))
            )

        if status.pending_confirmation:
            renewal_text = "已启用（待完成上次续期确认）"
            renewal_style = "yellow"
        elif status.auto_renewal_enabled:
            renewal_text = "已启用"
            renewal_style = "green"
        else:
            renewal_text = "未启用"
            renewal_style = "dim"

        extra = ""
        if status.renewal_required is True:
            extra = " · 服务端建议续期（下次任务自动执行）"
        elif status.renewal_required is False:
            extra = " · 当前无需续期"
        renewal_widget.update(
            Text.assemble(("自动续期  ", "dim"), (renewal_text + extra, renewal_style))
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-acc-login":
            self.post_message(self.LoginRequested())
        elif bid == "btn-acc-check":
            self.post_message(self.StatusCheckRequested())
        elif bid == "btn-acc-logout":
            self.post_message(self.LogoutRequested())
        else:
            return
        event.stop()
