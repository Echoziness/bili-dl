"""Synchronous unit tests for TUI runner formatting/validation helpers and TERM=dumb guard."""

from __future__ import annotations

import pytest

from bili_dl.core import AppConfig
from bili_dl.targets import PageMeta, VideoMeta, VideoStats
from bili_dl.tui import run as run_tui
from bili_dl.tui.runner import (
    format_bytes,
    format_count,
    format_duration,
    format_speed,
    format_video_meta,
    parse_batch_lines,
    render_qr_matrix,
    sanitize_text,
    validate_non_negative_int,
    validate_parts,
    validate_positive_int,
    validate_target,
)

BV = "BV1Got26ZE5K"


def test_runner_formatting_helpers() -> None:
    assert sanitize_text("\x1b[31mhello\x1b[0m\x07") == "hello"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_speed(2 * 1024 * 1024) == "2.0 MB/s"
    assert format_speed(None) == ""
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "01:01:01"
    assert format_duration(None) == "--:--"
    assert format_count(999) == "999"
    assert format_count(12500) == "1.2万" or format_count(12500) == "1.3万"
    assert format_count(120_000_000) == "1.20亿"


def test_runner_validation_and_batch_parsing() -> None:
    assert validate_target(BV) is None
    assert validate_target("https://b23.tv/abc123") is None
    assert validate_target("") is not None
    assert validate_target("not-a-valid-video") is not None

    assert validate_parts("") is None
    assert validate_parts("1-3,5") is None
    assert validate_parts("all") is None
    assert validate_parts("3-1") is not None

    assert validate_positive_int("42") is None
    assert validate_positive_int("", allow_empty=True) is None
    assert validate_positive_int("0") is not None
    assert validate_positive_int("abc") is not None

    assert validate_non_negative_int("0") is None
    assert validate_non_negative_int("20") is None
    assert validate_non_negative_int("", allow_empty=True) is None
    assert validate_non_negative_int("-1") is not None
    assert validate_non_negative_int("abc") is not None

    assert parse_batch_lines(f"# comment\n\n  {BV}  \nav123\n") == [BV, "av123"]


def test_format_video_meta_and_qr_rendering() -> None:
    p1 = PageMeta(part=1, cid=11, title="第一集", duration_seconds=90)
    meta = VideoMeta(
        aid=100,
        bvid=BV,
        title="元数据测试",
        owner_name="作者",
        pages=(p1,),
        selected_parts=(p1,),
        tname="科技",
        pubdate=1700000000,
        duration_seconds=90,
        stats=VideoStats(view=12000, like=500, coin=100, favorite=200),
        description="第一行简介",
    )
    rendered = format_video_meta(meta)
    assert "元数据测试" in rendered
    assert BV in rendered
    assert "科技" in rendered
    assert "第一行简介" in rendered

    matrix = render_qr_matrix("https://passport.bilibili.com/scan?qrcode_key=test", border=1)
    assert matrix and set(matrix) <= {" ", "▀", "▄", "█", "\n"}


def test_tui_term_dumb_returns_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TERM", "dumb")
    assert run_tui(config=AppConfig()) == 2
    assert "TERM=dumb" in capsys.readouterr().err
