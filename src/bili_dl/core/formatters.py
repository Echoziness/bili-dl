"""Pure, dependency-free display formatters shared across CLI, TUI, and SDK callers."""

from __future__ import annotations

from pathlib import Path
from typing import Optional


def compact_path(path: Path) -> str:
    """Display *path* relative to the user's home directory when possible."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def format_bytes(value: float | int) -> str:
    """Format a byte count as a compact binary-prefixed human string."""
    size = max(0.0, float(value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def format_speed(bps: Optional[float]) -> str:
    """Format a transfer speed in bytes/sec (empty string when unknown or zero)."""
    return "" if (bps is None or bps <= 0) else f"{format_bytes(bps)}/s"


def format_duration(seconds: Optional[float | int]) -> str:
    """Format a duration in seconds as ``HH:MM:SS`` or ``MM:SS``."""
    if seconds is None or seconds < 0:
        return "--:--"
    total = round(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours > 0 else f"{minutes:02d}:{secs:02d}"


def format_count(value: Optional[int]) -> str:
    """Format a public counter using compact Chinese units (万 / 亿)."""
    if value is None:
        return "-"
    if value >= 100_000_000:
        return f"{value / 100_000_000:.2f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)
