"""Shared TUI helpers, validation, QR matrix rendering, and SDK worker messages."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

from rich.text import Text
from textual.message import Message

from ..auth.service import AuthStatus
from ..content.subtitles import SubtitleTrack
from ..core.errors import BiliError
from ..core.events import Event
from ..core.models import BatchResult, TaskResult
from ..targets.lists import parse_list_reference
from ..targets.resolver import PageMeta, PartSelector, VideoMeta, parse_reference

_ANSI_ESCAPE_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize_text(value: object) -> str:
    """Strip ANSI escape sequences and unsafe control chars from untrusted text."""
    text = _ANSI_ESCAPE_RE.sub("", str(value))
    return _CTRL_CHARS_RE.sub("", text)


def compact_path(path: Path) -> str:
    """Display *path* relative to the user's home directory when possible."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def format_bytes(value: float | int) -> str:
    """Format byte counts in concise binary units."""
    size = max(0.0, float(value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def format_speed(bps: Optional[float]) -> str:
    if bps is None or bps <= 0:
        return ""
    return f"{format_bytes(bps)}/s"


def format_duration(seconds: Optional[float | int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = round(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_count(value: Optional[int]) -> str:
    if value is None:
        return "-"
    if value >= 100_000_000:
        return f"{value / 100_000_000:.2f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def format_video_meta(meta: VideoMeta, *, show_multip_hint: bool = False) -> Text:
    """Format rich resolved VideoMeta into a display-safe Rich Text block."""
    body = Text()
    body.append(f"{sanitize_text(meta.title)}\n", style="bold")

    header_bits = [sanitize_text(meta.owner_name)] if meta.owner_name else []
    header_bits.append(f"{meta.bvid} / av{meta.aid}")
    header_bits.append(f"共 {len(meta.pages)} P")
    body.append("  ·  ".join(header_bits) + "\n", style="dim")

    detail_bits: list[str] = []
    if meta.tname:
        detail_bits.append(sanitize_text(meta.tname))
    if meta.pubdate is not None:
        detail_bits.append(datetime.fromtimestamp(meta.pubdate, tz=UTC).strftime("%Y-%m-%d"))
    if meta.duration_seconds is not None:
        detail_bits.append(format_duration(meta.duration_seconds))
    if detail_bits:
        body.append("  ·  ".join(detail_bits) + "\n", style="dim")

    if meta.stats is not None:
        s = meta.stats
        stat_bits = [
            f"播放 {format_count(s.view)}",
            f"点赞 {format_count(s.like)}",
            f"投币 {format_count(s.coin)}",
            f"收藏 {format_count(s.favorite)}",
            f"评论 {format_count(s.reply)}",
        ]
        body.append("  ·  ".join(stat_bits) + "\n", style="dim")

    if meta.description:
        snippet = sanitize_text(meta.description).replace("\r\n", "\n").replace("\n", " ").strip()
        if len(snippet) > 140:
            snippet = snippet[:140].rstrip() + "…"
        body.append(f"\n简介：{snippet}\n", style="dim")

    for page in meta.pages[:10]:
        dur = format_duration(page.duration_seconds)
        body.append(f"\n  {page.part:02d}  ", style="bold")
        body.append(f"{dur}  ", style="dim")
        body.append(sanitize_text(page.title))
    if len(meta.pages) > 10:
        body.append(f"\n  … 其余 {len(meta.pages) - 10} 个分 P 未展开", style="dim")
    if show_multip_hint and meta.is_multi_part:
        body.append("\n\n提示：展开上方「进阶选项」可填写分 P（如 1-3 或 all）。", style="dim")
    return body


def render_qr_matrix(url: str, *, border: int = 1) -> str:
    """Render *url* as a compact Unicode half-block QR matrix (L-level for crisp screen scanning)."""
    import qrcode

    code = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        border=border,
    )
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


def validate_target(value: str) -> Optional[str]:
    """Return a user-friendly error message if *value* is not a valid Bilibili target."""
    trimmed = value.strip()
    if not trimmed:
        return "请输入视频链接、分享文本或 BV / AV 号。"
    if "b23.tv" in trimmed:
        return None
    try:
        parse_reference(trimmed)
    except BiliError as exc:
        return exc.message
    return None


def validate_list_target(value: str) -> Optional[str]:
    """Return a user-friendly error message if *value* is not a valid Bilibili list target."""
    trimmed = value.strip()
    if not trimmed:
        return "请输入合集、系列、收藏夹或 UP 主空间链接。"
    if "b23.tv" in trimmed:
        return None
    try:
        parse_list_reference(trimmed)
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


def parse_batch_lines(text: str) -> list[str]:
    """Extract non-empty, non-comment target lines from pasted batch input."""
    items: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        items.append(line)
    return items


class SdkEventMessage(Message):
    """Carries a structured Core SDK Event from a worker thread to the Textual UI."""

    def __init__(self, event: Event) -> None:
        super().__init__()
        self.event = event


class TaskFinishedMessage(Message):
    """Notifies the app when a background download, comment, or batch task completes."""

    def __init__(
        self,
        *,
        task_kind: str,
        label: str,
        result: Optional[TaskResult] = None,
        batch: Optional[BatchResult] = None,
        error: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.task_kind = task_kind
        self.label = label
        self.result = result
        self.batch = batch
        self.error = error


class PreviewFinishedMessage(Message):
    """Delivers video metadata or subtitle tracks resolved in a background worker."""

    def __init__(
        self,
        *,
        source: str = "download",
        meta: Optional[VideoMeta] = None,
        subtitles: Optional[list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]] = None,
        error: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.source = source
        self.meta = meta
        self.subtitles = subtitles
        self.error = error


class AuthCheckedMessage(Message):
    """Delivers read-only auth_status() verification results from a background worker."""

    def __init__(
        self,
        *,
        status: Optional[AuthStatus] = None,
        error: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.status = status
        self.error = error
