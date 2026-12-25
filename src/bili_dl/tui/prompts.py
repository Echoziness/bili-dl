"""Lightweight Rich + standard questionary prompt layer (zero full-screen monkey-patching).

Falls back cleanly to plain numbered menus when stdin/stderr is not a TTY or
``TERM=dumb``. Never imports Core private internals or CLI modules.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, cast

from rich import box
from rich.console import Console
from rich.panel import Panel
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
from rich.table import Table
from rich.text import Text

from ..core.events import (
    ArtifactEvent,
    CancelToken,
    Event,
    ProgressEvent,
    StageEvent,
    WarningEvent,
)
from ..core.models import BatchResult, TaskResult, TaskStatus


class Back(Exception):
    """Raised when the user cancels a step (Ctrl+C or 'q') to return home."""


def sanitize_text(value: object) -> str:
    """Strip ANSI control sequences and unsafe control chars from untrusted text."""
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]", "", str(value))
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)


def compact_path(path: Path) -> str:
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def render_qr_matrix(url: str) -> str:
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


class WizardTerminal:
    """Linear, maintainable interactive terminal helper over Rich + standard questionary."""

    def __init__(self, *, no_color: bool = False) -> None:
        color_off = (
            no_color
            or bool(os.environ.get("NO_COLOR"))
            or os.environ.get("TERM") == "dumb"
            or not sys.stderr.isatty()
        )
        self.color = not color_off
        self.enhanced = (
            sys.stdin.isatty() and sys.stderr.isatty() and os.environ.get("TERM") != "dumb"
        )
        self.console = Console(
            stderr=True,
            no_color=not self.color,
            highlight=False,
            markup=False,
            emoji=False,
        )
        self._progress: Optional[Progress] = None
        self._tasks: dict[tuple[str, str], TaskID] = {}

    def header(self, title: str) -> None:
        self.console.print()
        self.console.rule(
            Text.assemble(("bili-dl", "bold cyan"), (f"  /  {sanitize_text(title)}", "dim")),
            align="left",
        )

    def note(self, text: str, style: str = "dim") -> None:
        cleaned = sanitize_text(text).replace(str(Path.home()), "~")
        self.console.print(Text(cleaned, style=style))

    def card(self, title: str, rows: Sequence[tuple[str, str]], *, subtitle: str = "") -> None:
        table = Table.grid(padding=(0, 2), expand=True)
        table.add_column(style="dim", no_wrap=False)
        table.add_column(ratio=1, overflow="fold")
        for key, value in rows:
            table.add_row(Text(sanitize_text(key)), Text(sanitize_text(value)))
        self.console.print(
            Panel(
                table,
                title=Text(sanitize_text(title), style="bold cyan"),
                title_align="left",
                subtitle=Text(sanitize_text(subtitle), style="dim") if subtitle else None,
                subtitle_align="left",
                border_style="cyan" if self.color else "dim",
                box=box.ROUNDED if self.enhanced else box.SIMPLE,
                padding=(0, 1),
            )
        )

    def _plain_prompt(self, prompt_text: str) -> str:
        sys.stderr.write(prompt_text)
        sys.stderr.flush()
        return input("")

    def select(
        self,
        title: str,
        choices: Sequence[tuple[str, str]],
        *,
        default: Optional[str] = None,
    ) -> str:
        if not self.enhanced:
            self.console.print(Text(sanitize_text(title), style="bold"))
            for idx, (_, label) in enumerate(choices, 1):
                self.console.print(Text(f"  {idx}. {sanitize_text(label)}"))
            selected = next((i for i, (k, _) in enumerate(choices, 1) if k == default), 1)
            while True:
                raw = self._plain_prompt(f"选择 [{selected}]（q 返回）: ").strip()
                if raw.lower() == "q":
                    raise Back
                if not raw:
                    return choices[selected - 1][0]
                if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= len(choices):
                    return choices[int(raw) - 1][0]
                self.note("请输入菜单中的有效数字。", "yellow")

        import questionary
        from prompt_toolkit.output.defaults import create_output

        try:
            answer = questionary.select(
                sanitize_text(title),
                choices=[
                    questionary.Choice(sanitize_text(label), value=key) for key, label in choices
                ],
                default=default,
                qmark="",
                pointer=">",
                use_jk_keys=False,
                instruction=" ↑↓ / Enter",
                output=create_output(stdout=sys.stderr),
            ).unsafe_ask()
        except KeyboardInterrupt as exc:
            raise Back from exc
        if answer is None:
            raise Back
        return cast(str, answer)

    def text(
        self,
        title: str,
        *,
        default: str = "",
        validate: Optional[Callable[[str], bool | str]] = None,
        path: bool = False,
    ) -> str:
        while True:
            if self.enhanced:
                import questionary
                from prompt_toolkit.output.defaults import create_output

                factory = questionary.path if path else questionary.text
                try:
                    raw = factory(
                        sanitize_text(title),
                        default=default,
                        qmark="",
                        output=create_output(stdout=sys.stderr),
                    ).unsafe_ask()
                except KeyboardInterrupt as exc:
                    raise Back from exc
                if raw is None:
                    raise Back
                value = cast(str, raw).strip()
            else:
                suffix = f" [{default}]" if default else ""
                raw = self._plain_prompt(f"{sanitize_text(title)}{suffix}（q 返回）: ").strip()
                value = raw or default

            if value.lower() == "q":
                raise Back
            verdict = validate(value) if validate is not None else True
            if verdict is True:
                return value
            self.note(verdict if isinstance(verdict, str) else "输入格式无效，请重试。", "yellow")
            default = value

    def confirm(self, title: str, *, default: bool = False) -> bool:
        return (
            self.select(title, [("yes", "是"), ("no", "否")], default="yes" if default else "no")
            == "yes"
        )

    def pause(self, label: str = "返回首页") -> None:
        self.select("下一步", [("back", label)])

    def show_qr(self, url: str) -> None:
        self.note("使用 B 站 App 扫码或在手机打开下方确认网址（约 180 秒有效）：")
        self.console.print(Text(url))
        try:
            image = render_qr_matrix(url)
        except Exception:
            self.note("无法绘制二维码，请直接打开上方网址。", "yellow")
            return
        rows = image.splitlines()
        width, height = self.console.size
        if sys.stderr.isatty() and rows and len(rows) + 4 < height and max(map(len, rows)) < width:
            self.console.print(Text(image, style="black on white" if self.color else ""))
        else:
            self.note("终端空间不足以完整显示二维码，已仅展示确认网址。")

    @contextlib.contextmanager
    def progress_scope(self) -> Iterator[None]:
        if not self.enhanced:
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
        self._progress = progress
        self._tasks = {}
        with progress:
            try:
                yield
            finally:
                self._progress = None
                self._tasks = {}

    def on_event(self, event: Event) -> None:
        if isinstance(event, WarningEvent):
            self.note(f"[警告] {event.message}", "yellow")
            return
        if isinstance(event, ArtifactEvent):
            tag = "[跳过]" if event.artifact.skipped else "[已保存]"
            style = "dim" if event.artifact.skipped else "green"
            self.note(
                f"{tag} ({event.artifact.kind.value}) {compact_path(event.artifact.path)}", style
            )
            return
        if isinstance(event, StageEvent):
            if self._progress is None and event.stage in {
                "downloading",
                "postprocessing",
                "comments",
            }:
                self.note(f"[{event.stage}] {event.detail}")
            return
        if isinstance(event, ProgressEvent) and self._progress is not None:
            key = (event.task_id, event.label)
            if event.unit == "bytes":
                if key not in self._tasks:
                    self._tasks[key] = self._progress.add_task(event.label, total=event.total)
                self._progress.update(
                    self._tasks[key], completed=event.completed, total=event.total
                )
            else:
                if key not in self._tasks:
                    self._tasks[key] = self._progress.add_task(
                        f"{event.label} · 已获取 {event.completed} 条", total=None
                    )
                self._progress.update(
                    self._tasks[key],
                    description=f"{event.label} · 已获取 {event.completed} 条",
                )

    def show_result(self, result: TaskResult) -> None:
        rows: list[tuple[str, str]] = [
            (
                "已跳过" if art.skipped else art.kind.value,
                compact_path(art.path),
            )
            for art in result.artifacts
        ]
        if result.status == TaskStatus.SUCCEEDED:
            self.card("任务完成", rows or [("结果", "已完成")])
        elif result.status == TaskStatus.SKIPPED:
            self.card("已跳过（文件已存在）", rows or [("目标", result.target)])
        elif result.status == TaskStatus.PARTIAL:
            if result.error:
                rows.append(("提示", result.error.message))
            self.card("部分完成", rows)
        elif result.status == TaskStatus.CANCELLED:
            self.note("任务已取消。", "yellow")
        else:
            msg = result.error.message if result.error else "任务失败"
            self.card("任务失败", [("目标", result.target), ("原因", msg)])

    def show_batch_summary(self, batch: BatchResult) -> None:
        self.card(
            "批量任务汇总",
            [
                ("成功", str(batch.succeeded)),
                ("跳过", str(batch.skipped)),
                ("部分完成", str(batch.partial)),
                ("失败", str(batch.failed)),
            ],
        )
