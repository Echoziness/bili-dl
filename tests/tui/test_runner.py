"""Unit tests for TUI helpers, shared target classification, unified BiliClient run/inspect, and TERM=dumb."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from bili_dl import (
    AppConfig,
    BiliClient,
    CommentRequest,
    CoverRequest,
    DigestRequest,
    MediaRequest,
    SubtitleRequest,
    TaskResult,
    TaskStatus,
    classify_input,
)
from bili_dl.core.errors import ErrorCode, NetworkError
from bili_dl.targets import PageMeta, VideoMeta, parse_batch_text
from bili_dl.tui import run as run_tui
from bili_dl.tui.runner import (
    format_bytes,
    format_count,
    format_duration,
    format_speed,
    render_qr_matrix,
    sanitize_text,
    validate_non_negative_int,
    validate_parts,
    validate_positive_int,
    validate_scope_target,
)

BV = "BV1ra411d7xU"


def test_runner_formatting_and_qr_helpers() -> None:
    assert sanitize_text("\x1b[31mhello\x1b[0m\x07") == "hello"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_speed(2 * 1024 * 1024) == "2.0 MB/s"
    assert format_speed(None) == ""
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "01:01:01"
    assert format_duration(None) == "--:--"
    assert format_count(999) == "999"
    assert format_count(12500) in {"1.2万", "1.3万"}
    assert format_count(120_000_000) == "1.20亿"

    matrix = render_qr_matrix("https://passport.bilibili.com/scan?qrcode_key=test", border=1)
    assert matrix and set(matrix) <= {" ", "▀", "▄", "█", "\n"}


def test_validation_and_shared_classify_input() -> None:
    assert validate_scope_target("ml123456") is None
    assert validate_scope_target("202224425") is None
    assert validate_scope_target("https://space.bilibili.com/202224425/lists?sid=8942017") is None
    assert validate_scope_target("https://b23.tv/abc123") is None
    assert validate_scope_target("") is not None
    assert validate_scope_target("not-a-scope") is not None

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

    assert parse_batch_text(f"# comment\n\n  {BV}  \nav123\n") == [BV, "av123"]

    assert classify_input(BV) == "video"
    assert classify_input("https://b23.tv/abc123") == "video"
    assert classify_input("ml123456") == "scope"
    assert classify_input("https://space.bilibili.com/14710405/video") == "scope"
    assert classify_input("https://space.bilibili.com/202224425/lists?sid=8942017") == "scope"
    assert classify_input("https://www.bilibili.com/watchlater") == "scope"
    assert classify_input(f"{BV}\nav123\n") == "batch"
    assert classify_input("生成式软件工程") == "query"
    assert classify_input("https://evil.example/bad") == "invalid"
    assert classify_input("   ") == "invalid"


def test_bili_client_unified_run_run_batch_and_inspect_video(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BiliClient(config=AppConfig())
    ok = TaskResult(BV, TaskStatus.SUCCEEDED)
    monkeypatch.setattr(client, "_ensure_http", lambda **_kw: (object(), object(), object()))

    for req, svc_attr in (
        (MediaRequest(), "media"),
        (SubtitleRequest(), "subtitles"),
        (CoverRequest(), "cover"),
        (DigestRequest(), "digest"),
        (CommentRequest(), "comments"),
    ):
        mock = MagicMock(return_value=ok)
        monkeypatch.setattr(getattr(client, svc_attr), "download", mock)
        assert client.run(BV, req) == ok
        mock.assert_called_once()

    cover_mock = MagicMock(return_value=ok)
    monkeypatch.setattr(client.cover, "download", cover_mock)
    batch = client.run_batch([BV], CoverRequest())
    assert batch.succeeded == 1
    cover_mock.assert_called_once()

    with pytest.raises(TypeError):
        client.run(BV, object())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        client.run_batch([BV], object())  # type: ignore[arg-type]

    p1 = PageMeta(part=1, cid=11, title="P1", duration_seconds=60)
    meta = VideoMeta(aid=1, bvid=BV, title="T", owner_name="U", pages=(p1,), selected_parts=(p1,))
    monkeypatch.setattr("bili_dl.client.resolve_video_meta", lambda _h, _t, **_kw: meta)
    monkeypatch.setattr(
        client.subtitles,
        "list_tracks",
        MagicMock(side_effect=NetworkError(ErrorCode.NETWORK_ERROR, "subtitle timeout")),
    )
    inspected: Any = client.inspect_video(BV)
    assert inspected.meta == meta
    assert inspected.subtitle_probed is False
    assert "subtitle timeout" in (inspected.subtitle_warning or "")


def test_tui_term_dumb_returns_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TERM", "dumb")
    assert run_tui(config=AppConfig()) == 2
    assert "TERM=dumb" in capsys.readouterr().err
