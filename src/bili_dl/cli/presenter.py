"""CLI presentation layer: Rich human output (stderr), NDJSON (--json stdout), and exit codes."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.text import Text

from ..auth.service import AuthStatus, LoginResult
from ..core.errors import BiliError, ErrorCode
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    Event,
    ProgressEvent,
    StageEvent,
    WarningEvent,
)
from ..core.models import BatchResult, TaskResult, TaskStatus

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_CANCELLED = 130

_AUTH_EXIT_CODES = frozenset({ErrorCode.AUTH_NOT_LOGGED_IN, ErrorCode.AUTH_EXPIRED})
_USAGE_EXIT_CODES = frozenset(
    {
        ErrorCode.CONFIG_PARSE,
        ErrorCode.CONFIG_INVALID,
        ErrorCode.CONFIG_IO,
        ErrorCode.INVALID_REFERENCE,
    }
)


def exit_code_for_error_code(code: ErrorCode) -> int:
    if code == ErrorCode.CANCELLED:
        return EXIT_CANCELLED
    if code in _AUTH_EXIT_CODES:
        return EXIT_AUTH
    if code in _USAGE_EXIT_CODES:
        return EXIT_USAGE
    return EXIT_FAILED


def exit_code_for_error(exc: BiliError) -> int:
    return exit_code_for_error_code(exc.code)


def exit_code_for_result(result: TaskResult | BatchResult) -> int:
    if isinstance(result, TaskResult):
        if result.ok:
            return EXIT_OK
        if result.status == TaskStatus.CANCELLED:
            return EXIT_CANCELLED
        if result.error is not None:
            return exit_code_for_error_code(result.error.code)
        return EXIT_FAILED

    if result.ok:
        return EXIT_OK
    if result.cancelled and not result.failed and not result.partial:
        return EXIT_CANCELLED
    first_err = next((item.error for item in result.items if item.error is not None), None)
    if first_err is not None and first_err.code in _AUTH_EXIT_CODES:
        return EXIT_AUTH
    return EXIT_FAILED


def should_disable_color(no_color_flag: bool) -> bool:
    if no_color_flag or os.environ.get("NO_COLOR"):
        return True
    return os.environ.get("TERM") == "dumb"


def display_path(path: Path) -> str:
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def render_qr_matrix(url: str) -> str:
    """Render a compact half-block Unicode QR code (only used in terminal frontends)."""
    import qrcode

    code = qrcode.QRCode(border=4)
    code.add_data(url)
    code.make(fit=True)
    matrix = code.get_matrix()
    pixels = {(False, False): " ", (True, False): "▀", (False, True): "▄", (True, True): "█"}
    return "\n".join(
        "".join(
            pixels[(top, matrix[row + 1][col] if row + 1 < len(matrix) else False)]
            for col, top in enumerate(matrix[row])
        )
        for row in range(0, len(matrix), 2)
    )


@contextlib.contextmanager
def sigint_to_cancel(cancel: CancelToken) -> Iterator[None]:
    """Translate first SIGINT into cooperative cancellation on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous = signal.getsignal(signal.SIGINT)

    def handler(signum: int, frame: Any) -> None:
        if not cancel.is_cancelled:
            cancel.cancel()
        else:
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


@dataclass
class _ProgressState:
    progress: Optional[Progress] = None
    tasks: dict[tuple[str, str], TaskID] | None = None


class CliPresenter:
    """Render Core events & results to stderr (human) or stdout (NDJSON --json)."""

    def __init__(
        self,
        *,
        no_color: bool = False,
        quiet: bool = False,
        json_mode: bool = False,
    ) -> None:
        self.no_color = should_disable_color(no_color)
        self.quiet = quiet
        self.json_mode = json_mode
        self.console = Console(
            stderr=True,
            no_color=self.no_color,
            highlight=False,
            markup=False,
            emoji=False,
        )
        self._state = _ProgressState()

    def emit_json(self, payload: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def info(self, message: str) -> None:
        if not self.json_mode and not self.quiet:
            self.console.print(Text(message))

    def ok(self, message: str) -> None:
        if not self.json_mode and not self.quiet:
            self.console.print(Text(message, style="green"))

    def warn(self, message: str) -> None:
        if not self.json_mode:
            self.console.print(Text(message, style="yellow"))

    def error(self, message: str, *, code: str = "config_invalid") -> None:
        if self.json_mode:
            self.emit_json({"event": "error", "code": code, "message": message})
            return
        self.console.print(Text(message, style="red"))

    @contextlib.contextmanager
    def progress_scope(self) -> Iterator[None]:
        """Manage a Rich Progress bar for interactive human runs."""
        if (
            self.json_mode
            or self.quiet
            or not sys.stderr.isatty()
            or os.environ.get("TERM") == "dumb"
        ):
            yield
            return
        progress = Progress(
            SpinnerColumn(spinner_name="line"),
            TextColumn("{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=self.console,
            transient=True,
        )
        self._state.progress = progress
        self._state.tasks = {}
        with progress:
            try:
                yield
            finally:
                self._state.progress = None
                self._state.tasks = None

    def on_event(self, event: Event) -> None:
        if self.json_mode:
            self.emit_json(event.to_dict())
            return

        if isinstance(event, WarningEvent):
            self.warn(f"[警告] {event.message}")
            return

        if isinstance(event, ArtifactEvent):
            if not self.quiet:
                prefix = "[跳过]" if event.artifact.skipped else "[已保存]"
                style = "dim" if event.artifact.skipped else "green"
                self.console.print(
                    Text(
                        f"{prefix} ({event.artifact.kind.value}) {display_path(event.artifact.path)}",
                        style=style,
                    )
                )
            return

        if isinstance(event, StageEvent):
            if self._state.progress is not None:
                return
            if not self.quiet and event.stage in {"downloading", "postprocessing", "comments"}:
                detail = f" · {event.detail}" if event.detail else ""
                self.info(f"[{event.stage}]{detail}")
            return

        if isinstance(event, ProgressEvent):
            if self._state.progress is not None and self._state.tasks is not None:
                key = (event.task_id, event.label)
                if event.unit == "bytes":
                    if key not in self._state.tasks:
                        self._state.tasks[key] = self._state.progress.add_task(
                            event.label, total=event.total
                        )
                    self._state.progress.update(
                        self._state.tasks[key],
                        completed=event.completed,
                        total=event.total,
                    )
                else:
                    if key not in self._state.tasks:
                        self._state.tasks[key] = self._state.progress.add_task(
                            f"{event.label} · {event.completed} {event.unit}", total=None
                        )
                    self._state.progress.update(
                        self._state.tasks[key],
                        description=f"{event.label} · 已获取 {event.completed} 条",
                    )

    def present_task_result(self, result: TaskResult) -> None:
        if self.json_mode:
            self.emit_json({"event": "result", **result.to_dict()})
            return

        if result.status == TaskStatus.SUCCEEDED:
            self.ok(f"[完成] {result.target}（产出 {len(result.artifacts)} 个文件）")
        elif result.status == TaskStatus.SKIPPED:
            self.info(f"[跳过] {result.target}（目标文件已存在）")
        elif result.status == TaskStatus.PARTIAL:
            msg = result.error.message if result.error else "部分步骤未完成"
            self.warn(f"[部分完成] {result.target}：{msg}")
        elif result.status == TaskStatus.CANCELLED:
            self.warn(f"[取消] {result.target}")
        else:
            msg = result.error.message if result.error else "任务失败"
            self.error(f"[失败] {result.target}：{msg}")

    def present_batch_result(self, result: BatchResult) -> None:
        if self.json_mode:
            self.emit_json({"event": "batch_result", **result.to_dict()})
            return

        summary = (
            f"[批量汇总] 共 {len(result.items)} 项："
            f"{result.succeeded} 成功 / {result.skipped} 跳过 / "
            f"{result.partial} 部分完成 / {result.failed} 失败"
        )
        if result.ok:
            self.ok(summary)
        else:
            self.warn(summary)

    def present_qr(self, url: str, *, url_only: bool = False) -> None:
        if self.json_mode:
            self.emit_json({"event": "qr_session", "url": url})
            return
        self.info("B 站扫码确认网址（约 180 秒内有效；手机打开后在 B 站 App 确认）：")
        self.console.print(Text(url))
        if url_only:
            return
        try:
            image = render_qr_matrix(url)
        except Exception:
            self.warn("无法绘制终端二维码，请直接使用上方确认网址。")
            return
        rows = image.splitlines()
        width, height = self.console.size
        if sys.stderr.isatty() and rows and len(rows) + 4 < height and max(map(len, rows)) < width:
            self.info("也可直接使用 B 站 App 扫描下方二维码：")
            style = "black on white" if not self.no_color else ""
            self.console.print(Text(image, style=style))
        else:
            self.info("终端空间不足以完整显示二维码，已仅展示确认网址。")

    def present_login_result(self, result: LoginResult) -> None:
        if self.json_mode:
            self.emit_json({"event": "login_result", **result.to_dict()})
            return
        for warn in result.warnings:
            self.warn(f"[警告] {warn.message}")
        renewal = "已启用每日自动续期" if result.auto_renewal_enabled else "未启用自动续期"
        self.ok(f"[登录成功] 已登录: {result.uname}（{renewal}）")

    def present_auth_status(self, status: AuthStatus) -> None:
        if self.json_mode:
            self.emit_json({"event": "auth_status", **status.to_dict()})
            return
        for warn in status.warnings:
            self.warn(f"[警告] {warn.message}")
        if status.logged_in and status.uname is not None:
            self.ok(f"[状态] 已登录: {status.uname}")
        elif status.logged_in:
            self.warn("[状态] 本地会话可用，当前无法在线确认")
        else:
            self.error("[状态] 未登录或会话已失效（运行 bili-dl auth login 扫码登录）")
            return

        if status.renewal_required is True:
            hint = "下次下载将自动处理" if status.auto_renewal_enabled else "当前会话无法自动处理"
            self.warn(f"[状态] B 站当前要求续期: 是（{hint}）")
        elif status.renewal_required is False:
            self.ok("[状态] B 站当前要求续期: 否")
        elif status.renewal_check_error:
            self.warn(f"[状态] B 站续期状态暂时无法确认：{status.renewal_check_error}")

        if status.auto_renewal_enabled and status.pending_confirmation:
            self.warn("[状态] 自动续期: 已启用（下次任务将完成上次续期确认）")
        elif status.auto_renewal_enabled:
            self.ok("[状态] 自动续期: 已启用")
        else:
            self.warn("[状态] 自动续期: 未启用")

    def present_error(self, exc: BiliError) -> None:
        if self.json_mode:
            self.emit_json({"event": "error", **exc.to_info().to_dict()})
        else:
            self.error(f"[错误] {exc.message}")
