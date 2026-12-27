"""Full-screen QR code login overlay maximizing viewport space for scannable codes."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, Optional

from rich.text import Text
from textual import events, work
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ...auth.qr import QrSession
from ...auth.service import LoginResult
from ...client import BiliClient
from ...core.errors import BiliError, CancelledError
from ...core.events import CancelToken
from ..runner import render_qr_matrix, sanitize_text


class _QrSessionReady(Message):
    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url


class _QrScanned(Message):
    pass


class _QrFailed(Message):
    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message


class _QrSucceeded(Message):
    def __init__(self, result: LoginResult) -> None:
        super().__init__()
        self.result = result


class _QrCancelled(Message):
    pass


class QrLoginModal(ModalScreen[Optional[LoginResult]]):
    """Full-screen overlay driving BiliClient.login_qr with maximum QR display area."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel_login", "取消")]

    def __init__(
        self,
        client_factory: Callable[[], BiliClient],
        *,
        no_color: bool = False,
    ) -> None:
        super().__init__(id="qr-screen")
        self._client_factory = client_factory
        self._no_color = no_color
        self._cancel = CancelToken()
        self._done = False
        self._last_url: Optional[str] = None

    def compose(self) -> ComposeResult:
        with Vertical(id="qr-fullscreen"):
            with Horizontal(id="qr-topbar"):
                yield Static(
                    Text.assemble(
                        ("● ", "#E87EA1" if not self._no_color else "bold"),
                        ("B 站扫码登录", "bold"),
                    ),
                    id="qr-title",
                )
                yield Static(Text("正在申请登录二维码...", style="dim"), id="qr-status")
                yield Button("重新生成", id="btn-qr-retry", compact=True, flat=True, disabled=True)
                yield Button(
                    "取消 (Esc)", id="btn-qr-cancel", variant="error", compact=True, flat=True
                )
            with Vertical(id="qr-stage"):
                yield Static(Text(""), id="qr-matrix")
            yield Static(Text("", style="dim"), id="qr-url")

    def on_mount(self) -> None:
        self._start_qr_flow()

    def on_unmount(self) -> None:
        self._done = True
        self._cancel.cancel()

    def on_resize(self, _event: events.Resize) -> None:
        if self._last_url and not self._done:
            self._render_qr_for_viewport(self._last_url)

    def _start_qr_flow(self) -> None:
        self._cancel = CancelToken()
        self._done = False
        self._last_url = None
        self.query_one("#btn-qr-retry", Button).disabled = True
        self.query_one("#qr-status", Static).update(Text("正在申请登录二维码...", style="dim"))
        self.query_one("#qr-matrix", Static).update(Text(""))
        self.query_one("#qr-url", Static).update(Text("", style="dim"))
        self._run_login_worker()

    def _render_qr_for_viewport(self, url: str) -> None:
        try:
            matrix = render_qr_matrix(url, border=1)
        except Exception:
            self.query_one("#qr-matrix", Static).update(
                Text("二维码渲染不可用，请直接打开下方确认链接。", style="yellow")
            )
            return

        rows = matrix.splitlines()
        max_w = max((len(line) for line in rows), default=0)
        avail_h = max(0, self.size.height - 2)
        avail_w = max(0, self.size.width - 2)
        if rows and len(rows) <= avail_h and max_w <= avail_w:
            style = "" if self._no_color else "black on white"
            self.query_one("#qr-matrix", Static).update(Text(matrix, style=style))
        else:
            self.query_one("#qr-matrix", Static).update(
                Text(
                    f"终端空间不足（需要至少 {max_w + 2}×{len(rows) + 2}，当前 {self.size.width}×{self.size.height}），"
                    "请放大窗口或直接打开下方链接。",
                    style="yellow",
                )
            )

    def on__qr_session_ready(self, event: _QrSessionReady) -> None:
        if self._done:
            return
        self._last_url = event.url
        self.query_one("#qr-status", Static).update(
            Text("请使用 B 站 App 扫描二维码（约 180 秒有效）")
        )
        self.query_one("#qr-url", Static).update(
            Text(f"备用确认链接：{sanitize_text(event.url)}", style="dim")
        )
        self._render_qr_for_viewport(event.url)

    def on__qr_scanned(self, _event: _QrScanned) -> None:
        if self._done:
            return
        self.query_one("#qr-status", Static).update(
            Text("已扫码！请在 B 站 App 中点击确认登录（切换账号请取消重试）", style="bold green")
        )

    def on__qr_failed(self, event: _QrFailed) -> None:
        if self._done:
            return
        self.query_one("#qr-status", Static).update(
            Text(f"登录未完成：{sanitize_text(event.message)}", style="bold red")
        )
        self.query_one("#btn-qr-retry", Button).disabled = False

    def on__qr_succeeded(self, event: _QrSucceeded) -> None:
        if self._done:
            return
        self._done = True
        self.dismiss(event.result)

    def on__qr_cancelled(self, _event: _QrCancelled) -> None:
        if self._done:
            return
        self._done = True
        self.dismiss(None)

    @work(thread=True, exclusive=True)
    def _run_login_worker(self) -> None:
        def on_session(session: QrSession) -> None:
            self.post_message(_QrSessionReady(session.url))

        def on_scanned() -> None:
            self.post_message(_QrScanned())

        try:
            with self._client_factory() as client:
                result = client.login_qr(
                    on_session=on_session,
                    on_scanned=on_scanned,
                    cancel=self._cancel,
                )
        except CancelledError:
            self.post_message(_QrCancelled())
            return
        except BiliError as exc:
            self.post_message(_QrFailed(exc.message))
            return
        except Exception as exc:
            self.post_message(_QrFailed(str(exc)))
            return

        self.post_message(_QrSucceeded(result))

    def action_cancel_login(self) -> None:
        self._cancel.cancel()
        if not self._done:
            self._done = True
            self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-qr-cancel":
            self.action_cancel_login()
            event.stop()
        elif event.button.id == "btn-qr-retry":
            self._start_qr_flow()
            event.stop()
