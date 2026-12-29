"""Minimal TUI formatting, input validation, QR matrix rendering, and cross-thread event bridge."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from textual.message import Message

from ..core.errors import BiliError
from ..core.events import Event
from ..core.queue import QueueEvent
from ..targets.query import validate_scope_target as _validate_core_scope_target
from ..targets.resolver import PartSelector

_ANSI_ESCAPE_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize_text(value: object) -> str:
    """Strip ANSI escape sequences and unsafe control chars from untrusted text."""
    return _CTRL_CHARS_RE.sub("", _ANSI_ESCAPE_RE.sub("", str(value)))


def compact_path(path: Path) -> str:
    """Display *path* relative to the user's home directory when possible."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def format_bytes(value: float | int) -> str:
    size = max(0.0, float(value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def format_speed(bps: Optional[float]) -> str:
    return "" if (bps is None or bps <= 0) else f"{format_bytes(bps)}/s"


def format_duration(seconds: Optional[float | int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = round(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours > 0 else f"{minutes:02d}:{secs:02d}"


def format_count(value: Optional[int]) -> str:
    if value is None:
        return "-"
    if value >= 100_000_000:
        return f"{value / 100_000_000:.2f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def render_qr_matrix(url: str, *, border: int = 1) -> str:
    """Render *url* as a compact Unicode half-block QR matrix (L-level for crisp screen scanning)."""
    import qrcode

    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=border)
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


def validate_scope_target(value: str) -> Optional[str]:
    trimmed = value.strip()
    if not trimmed:
        return "请输入合集、系列、收藏夹、稍后再看、UP 空间链接或 UID。"
    try:
        _validate_core_scope_target(trimmed, allow_bare_uid=True)
    except BiliError as exc:
        return exc.message
    return None


def validate_parts(value: str) -> Optional[str]:
    trimmed = value.strip()
    if not trimmed:
        return None
    try:
        PartSelector.parse(trimmed)
    except BiliError as exc:
        return exc.message
    return None


def validate_positive_int(
    value: str, *, label: str = "数值", allow_empty: bool = False
) -> Optional[str]:
    trimmed = value.strip()
    if not trimmed:
        return None if allow_empty else f"请输入{label}。"
    if trimmed.isascii() and trimmed.isdigit() and int(trimmed) > 0:
        return None
    return f"{label}必须是正整数。"


def validate_non_negative_int(
    value: str, *, label: str = "数值", allow_empty: bool = True
) -> Optional[str]:
    trimmed = value.strip()
    if not trimmed:
        return None if allow_empty else f"请输入{label}。"
    if trimmed.isascii() and trimmed.isdigit():
        return None
    return f"{label}必须是非负整数（0 表示不限）。"


class SdkEventMessage(Message):
    """Bridges a Core SDK Event emitted on a worker thread back to the Textual event loop."""

    def __init__(self, event: Event) -> None:
        super().__init__()
        self.event = event


class QueueEventMessage(Message):
    """Bridges a Core TaskQueue QueueEvent emitted on a worker thread to the Textual loop."""

    def __init__(self, event: QueueEvent) -> None:
        super().__init__()
        self.event = event
