"""CLI dispatch, help/version formatting, NDJSON stream, and exit-code contract tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from bili_dl import __version__
from bili_dl.cli import cli, main
from bili_dl.core import (
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    ErrorCode,
    ErrorInfo,
    ProgressEvent,
    StageEvent,
    TaskResult,
    TaskStatus,
)

BV = "BV1Got26ZE5K"


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["-V"],
        ["download", "--help"],
        ["comments", "--help"],
        ["info", "--help"],
        ["cover", "--help"],
        ["digest", "--help"],
        ["search", "--help"],
        ["web", "--help"],
        ["auth", "--help"],
        ["auth", "login", "--help"],
        ["auth", "qr-init", "--help"],
        ["auth", "qr-complete", "--help"],
        ["auth", "status", "--help"],
        ["auth", "logout", "--help"],
        ["config", "--help"],
        ["config", "init", "--help"],
        ["config", "show", "--help"],
        ["config", "path", "--help"],
        ["tui", "--help"],
    ],
)
def test_every_cli_command_formats_help_and_version_cleanly(args: list[str]) -> None:
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, (args, result.output)
    if args == ["-V"]:
        assert f"bili-dl {__version__}" in result.output


def test_non_tty_no_args_and_tui_exit_usage() -> None:
    runner = CliRunner()
    assert runner.invoke(cli, []).exit_code == 2
    assert runner.invoke(cli, ["tui"]).exit_code == 2


@pytest.mark.parametrize("typo", ["comment", "inf", "downlaod", "unknowncmd"])
def test_typoed_subcommand_is_not_routed_to_download(
    monkeypatch: pytest.MonkeyPatch, typo: str
) -> None:
    class ForbiddenClient:
        def __init__(self, **_kw: Any) -> None:
            raise AssertionError("Typoed subcommand must never instantiate BiliClient or download")

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", ForbiddenClient)
    runner = CliRunner()
    result = runner.invoke(cli, [typo, BV])
    assert result.exit_code == 2
    assert f"No such command '{typo}'" in result.output


@pytest.mark.parametrize(
    ("status", "error_code", "expected_exit"),
    [
        (TaskStatus.SUCCEEDED, None, 0),
        (TaskStatus.SKIPPED, None, 0),
        (TaskStatus.PARTIAL, ErrorCode.POSTPROCESS_FAILED, 1),
        (TaskStatus.FAILED, ErrorCode.DOWNLOAD_FAILED, 1),
        (TaskStatus.FAILED, ErrorCode.AUTH_NOT_LOGGED_IN, 3),
        (TaskStatus.FAILED, ErrorCode.AUTH_EXPIRED, 3),
        (TaskStatus.CANCELLED, ErrorCode.CANCELLED, 130),
    ],
)
def test_cli_exit_code_contract(
    monkeypatch: pytest.MonkeyPatch,
    status: TaskStatus,
    error_code: ErrorCode | None,
    expected_exit: int,
) -> None:
    class StubClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> StubClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def run(self, target: str, *_a: Any, **_kw: Any) -> TaskResult:
            err = ErrorInfo(error_code, "stub") if error_code is not None else None
            return TaskResult(target=target, status=status, error=err)

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", StubClient)
    assert main(["download", BV]) == expected_exit


def test_cli_json_mode_emits_valid_ndjson_per_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class StubClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> StubClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def run(self, target: str, _req: Any, **kw: Any) -> TaskResult:
            kw["on_event"](StageEvent("t1", "downloading", target))
            kw["on_event"](ProgressEvent("t1", "音频", 100, 100))
            art = Artifact(ArtifactKind.AUDIO, tmp_path / "a.m4a")
            kw["on_event"](ArtifactEvent("t1", art))
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED, artifacts=(art,))

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", StubClient)
    runner = CliRunner()
    res = runner.invoke(cli, ["--json", "-a", BV])
    assert res.exit_code == 0, res.output
    lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
    assert [line.get("event") for line in lines[:-1]] == ["stage", "progress", "artifact"]
    assert lines[-1]["status"] == "succeeded"


def test_default_download_group_routes_b23_short_link(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class StubClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> StubClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def run(self, target: str, *_a: Any, **_kw: Any) -> TaskResult:
            seen.append(target)
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED)

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", StubClient)
    runner = CliRunner()
    res = runner.invoke(cli, ["https://b23.tv/abc123"])
    assert res.exit_code == 0, res.output
    assert seen == ["https://b23.tv/abc123"]

    bad = runner.invoke(cli, ["comment"])
    assert bad.exit_code == 2
    assert "No such command" in bad.output


def test_cli_json_mode_emits_structured_error_on_usage_failure(tmp_path: Path) -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["--json", "download"])
    assert res.exit_code == 2
    payload = json.loads(res.stdout.strip())
    assert payload["event"] == "error"
    assert payload["code"] == "usage_error"
    assert payload["message"]

    res2 = runner.invoke(cli, ["--json", "web", "--app", "--no-open"])
    assert res2.exit_code == 2
    payload2 = json.loads(res2.stdout.strip())
    assert payload2["event"] == "error"
    assert payload2["code"] == "usage_error"

    res_web_json = runner.invoke(cli, ["--json", "web"])
    assert res_web_json.exit_code == 2
    payload_web = json.loads(res_web_json.stdout.strip())
    assert payload_web["event"] == "error"
    assert payload_web["code"] == "usage_error"

    res_tui_json = runner.invoke(cli, ["--json", "tui"])
    assert res_tui_json.exit_code == 2
    payload_tui = json.loads(res_tui_json.stdout.strip())
    assert payload_tui["event"] == "error"
    assert payload_tui["code"] == "usage_error"

    # Domain-layer UsageError surfaces the exact same "usage_error" code as CLI checks.
    res_domain = runner.invoke(cli, ["--json", "search", "--max", "9999", "test"])
    assert res_domain.exit_code == 2
    payload_domain = json.loads(res_domain.stdout.strip())
    assert payload_domain["event"] == "error"
    assert payload_domain["code"] == "usage_error"

    # Empty --batch manifest emits a clean batch_result JSON event instead of empty stdout.
    empty_batch = tmp_path / "empty.txt"
    empty_batch.write_text("# comment only\n\n", encoding="utf-8")
    res_empty = runner.invoke(cli, ["--json", "download", "--batch", str(empty_batch)])
    assert res_empty.exit_code == 0
    payload_empty = json.loads(res_empty.stdout.strip())
    assert payload_empty["event"] == "batch_result"
    assert payload_empty["ok"] is True
    assert payload_empty["counts"]["total"] == 0


def test_term_dumb_blocks_interactive_tui_and_auth_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from bili_dl.cli import context as cli_ctx

    monkeypatch.setattr(cli_ctx.sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "dumb")
    assert cli_ctx.is_interactive_tty() is False

    runner = CliRunner()
    assert runner.invoke(cli, []).exit_code == 2
    assert runner.invoke(cli, ["tui"]).exit_code == 2
    assert runner.invoke(cli, ["auth", "login"]).exit_code == 2
