"""Tests for the Click + Rich CLI (command tree, DefaultDownloadGroup, presenter, --json, exit codes)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest
from click.testing import CliRunner

from bili_dl import __version__
from bili_dl.auth import AuthStatus, LoginResult, QrSession
from bili_dl.cli import cli, main
from bili_dl.cli.presenter import CliPresenter, render_qr_matrix
from bili_dl.core import (
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    BiliHttpClient,
    ConflictPolicy,
    ErrorCode,
    ErrorInfo,
    ProgressEvent,
    StageEvent,
    TaskResult,
    TaskStatus,
    WarningEvent,
    WarningInfo,
)

BV = "BV1Got26ZE5K"
BV2 = "BV1cSec6tEux"


def test_every_cli_command_formats_help_and_version_cleanly() -> None:
    runner = CliRunner()
    for args in (
        ["--help"],
        ["-V"],
        ["download", "--help"],
        ["comments", "--help"],
        ["info", "--help"],
        ["cover", "--help"],
        ["auth", "--help"],
        ["auth", "login", "--help"],
        ["auth", "status", "--help"],
        ["auth", "logout", "--help"],
        ["config", "--help"],
        ["config", "init", "--help"],
        ["config", "show", "--help"],
        ["config", "path", "--help"],
        ["tui", "--help"],
    ):
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, (args, result.output)
    assert f"bili-dl {__version__}" in runner.invoke(cli, ["-V"]).output


def test_non_tty_no_args_and_tui_exit_usage() -> None:
    runner = CliRunner()
    assert runner.invoke(cli, []).exit_code == 2
    assert runner.invoke(cli, ["tui"]).exit_code == 2


def test_config_init_show_path_and_no_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    cfg_file = tmp_path / "my.toml"

    r_init = runner.invoke(cli, ["config", "init", "--path", str(cfg_file)])
    assert r_init.exit_code == 0 and cfg_file.is_file()

    # Second init without --force refuses to overwrite
    assert runner.invoke(cli, ["config", "init", "--path", str(cfg_file)]).exit_code == 1
    assert runner.invoke(cli, ["config", "init", "--path", str(cfg_file), "--force"]).exit_code == 0

    r_show = runner.invoke(cli, ["--config", str(cfg_file), "config", "show", "--json"])
    assert r_show.exit_code == 0
    payload = json.loads(r_show.stdout)
    assert payload["version"] == 1
    assert payload["download"]["conflict"] == "skip"

    r_show_text = runner.invoke(cli, ["config", "show", "--config", str(cfg_file)])
    assert r_show_text.exit_code == 0 and "version = 1" in r_show_text.stdout

    r_path = runner.invoke(cli, ["config", "path", "--config", str(cfg_file), "--json"])
    assert r_path.exit_code == 0
    assert json.loads(r_path.stdout)["config_exists"] is True

    r_path_text = runner.invoke(cli, ["config", "path", "--config", str(cfg_file)])
    assert r_path_text.exit_code == 0 and "config_file:" in r_path_text.stdout


def test_default_download_shortcut_batch_subtitles_and_comments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def download_media(self, target: str, req: Any, **kw: Any) -> TaskResult:
            captured.append(
                {"proxy": self.kwargs["proxy"], "target": target, "mode": req.mode.value}
            )
            kw["on_event"](StageEvent("t1", "downloading", target))
            kw["on_event"](ProgressEvent("t1", "音频", 100, 100))
            art = Artifact(ArtifactKind.AUDIO, tmp_path / "a.m4a")
            kw["on_event"](ArtifactEvent("t1", art))
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED, artifacts=(art,))

        def download_subtitles(self, target: str, req: Any, **kw: Any) -> TaskResult:
            captured.append({"op": "sub", "target": target, "all_tracks": req.all_tracks})
            art = Artifact(ArtifactKind.SUBTITLE, tmp_path / "s.srt")
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED, artifacts=(art,))

        def download_comments(self, target: str, req: Any, **kw: Any) -> TaskResult:
            captured.append(
                {"op": "comments", "target": target, "root_id": req.root_id, "limit": req.limit}
            )
            art = Artifact(ArtifactKind.COMMENTS, tmp_path / "c.json")
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED, artifacts=(art,))

        def download_batch(self, targets: list[str], **kw: Any) -> BatchResult:
            captured.append({"op": "batch", "targets": list(targets)})
            return BatchResult(
                tuple(TaskResult(target=t, status=TaskStatus.SUCCEEDED) for t in targets)
            )

        def auth_status(self) -> AuthStatus:
            captured.append({"proxy": self.kwargs["proxy"], "op": "status"})
            return AuthStatus(
                logged_in=True,
                online_verified=True,
                uname="bob",
                renewal_required=False,
                auto_renewal_enabled=True,
            )

        def login_qr(self, *, on_session: Any, on_scanned: Any, **_kw: Any) -> LoginResult:
            with BiliHttpClient() as http:
                on_session(
                    QrSession(
                        url="https://passport.bilibili.com/scan?qrcode_key=abc",
                        key="abc",
                        http=http,
                    )
                )
            on_scanned()
            return LoginResult(uname="bob", auto_renewal_enabled=True)

        def logout(self) -> None:
            captured.append({"op": "logout"})

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)

    runner = CliRunner()
    # Shortcut: `bili-dl --proxy ... --json -a BV1...`
    r1 = runner.invoke(cli, ["--proxy", "socks5://127.0.0.1:1080", "--json", "-a", BV])
    assert r1.exit_code == 0, r1.output
    data = json.loads(r1.stdout.strip().splitlines()[-1])
    assert data["status"] == "succeeded"
    assert captured[-1] == {"proxy": "socks5://127.0.0.1:1080", "target": BV, "mode": "audio"}

    # Subtitle shortcut with --all-subs
    r_sub = runner.invoke(cli, ["-s", "--all-subs", BV])
    assert r_sub.exit_code == 0
    assert captured[-1] == {"op": "sub", "target": BV, "all_tracks": True}

    # Batch download + empty batch file
    batch_file = tmp_path / "batch.txt"
    batch_file.write_text(f"{BV}\n{BV2}\n", encoding="utf-8")
    r_batch = runner.invoke(cli, ["download", "--batch", str(batch_file)])
    assert r_batch.exit_code == 0
    assert captured[-1] == {"op": "batch", "targets": [BV, BV2]}

    empty_batch = tmp_path / "empty.txt"
    empty_batch.write_text("# comment only\n", encoding="utf-8")
    assert runner.invoke(cli, ["download", "--batch", str(empty_batch)]).exit_code == 0
    assert runner.invoke(cli, ["download"]).exit_code == 2

    # Comments single + replies + batch + invalid multi-target --root
    r_cmt = runner.invoke(cli, ["comments", BV, "--root", "12345", "--limit", "50"])
    assert r_cmt.exit_code == 0
    assert captured[-1] == {"op": "comments", "target": BV, "root_id": "12345", "limit": 50}
    assert runner.invoke(cli, ["comments", BV, BV2, "--root", "123"]).exit_code == 2
    assert runner.invoke(cli, ["comments", "--batch", str(batch_file)]).exit_code == 0

    # Auth status (global flags before AND after subcommand), login (--json), logout
    r2 = runner.invoke(cli, ["--proxy", "", "auth", "status", "--json"])
    assert r2.exit_code == 0 and json.loads(r2.stdout)["uname"] == "bob"
    r3 = runner.invoke(cli, ["auth", "status", "--proxy", "http://127.0.0.1:7890"])
    assert r3.exit_code == 0
    r_login = runner.invoke(cli, ["auth", "login", "--url-only", "--json"])
    assert r_login.exit_code == 0
    assert json.loads(r_login.stdout.strip().splitlines()[-1])["uname"] == "bob"
    r_logout = runner.invoke(cli, ["auth", "logout"])
    assert r_logout.exit_code == 0 and captured[-1] == {"op": "logout"}


def test_presenter_human_and_qr_rendering(tmp_path: Path) -> None:
    qr_text = render_qr_matrix("https://passport.bilibili.com/scan?qrcode_key=test")
    assert "█" in qr_text or "▀" in qr_text or "▄" in qr_text

    p = CliPresenter(no_color=True)
    p.on_event(WarningEvent("t1", "w", "warn msg"))
    p.on_event(StageEvent("t1", "downloading", "BV1"))
    p.on_event(ArtifactEvent("t1", Artifact(ArtifactKind.VIDEO, tmp_path / "v.mp4", skipped=True)))
    p.present_task_result(TaskResult(BV, TaskStatus.SKIPPED))
    p.present_task_result(
        TaskResult(BV, TaskStatus.PARTIAL, error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "err"))
    )
    p.present_task_result(TaskResult(BV, TaskStatus.CANCELLED))
    p.present_batch_result(BatchResult((TaskResult(BV, TaskStatus.SUCCEEDED),)))
    p.present_auth_status(
        AuthStatus(
            logged_in=True,
            online_verified=True,
            uname="alice",
            renewal_required=True,
            auto_renewal_enabled=True,
            pending_confirmation=True,
            warnings=(WarningInfo("w", "note"),),
        )
    )
    p.present_auth_status(AuthStatus(logged_in=False, online_verified=True))
    p.present_qr("https://passport.bilibili.com/scan?qrcode_key=test", url_only=True)


def test_auth_exit_code_is_3_and_partial_exit_code_is_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class AuthFailClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> AuthFailClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def download_comments(self, target: str, *_a: Any, **_kw: Any) -> TaskResult:
            return TaskResult(
                target=target,
                status=TaskStatus.FAILED,
                error=ErrorInfo(ErrorCode.AUTH_NOT_LOGGED_IN, "not logged in"),
            )

        def download_media(self, target: str, *_a: Any, **_kw: Any) -> TaskResult:
            return TaskResult(
                target=target,
                status=TaskStatus.PARTIAL,
                error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "audio extract failed"),
            )

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", AuthFailClient)
    assert main(["comments", BV]) == 3
    assert main(["download", BV]) == 1


def test_cli_info_cover_no_metadata_and_comment_reply_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from bili_dl.targets import PageMeta, VideoMeta, VideoStats

    recorded: list[tuple[str, Any]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def resolve_video(self, target: str, *, parts: Optional[str] = None) -> VideoMeta:
            recorded.append(("info", (target, parts)))
            p1 = PageMeta(part=1, cid=11, title="第一集", duration_seconds=90)
            return VideoMeta(
                aid=1001,
                bvid=BV,
                title="元数据演示",
                owner_name="作者",
                owner_mid=42,
                pages=(p1,),
                selected_parts=(p1,),
                cover_url="https://i0.hdslb.com/cover.jpg",
                description="简介内容",
                pubdate=1700000000,
                tname="科技",
                duration_seconds=90,
                stats=VideoStats(view=12000, like=500),
            )

        def download_cover(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(("cover", (target, req.conflict)))
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.COVER, tmp_path / "cover.jpg"),),
            )

        def download_media(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(("media", (target, req.embed_metadata)))
            return TaskResult(target, TaskStatus.SUCCEEDED)

        def download_comments(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(("comments", (target, req.with_replies, req.reply_limit)))
            return TaskResult(target, TaskStatus.SUCCEEDED)

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)

    # 1) bili-dl --json info BV
    assert main(["--json", "info", BV]) == 0
    info_json = json.loads(capsys.readouterr().out)
    assert info_json["bvid"] == BV
    assert info_json["stats"]["view"] == 12000

    # 2) bili-dl info BV (human output)
    assert main(["info", BV]) == 0
    assert "元数据演示" in capsys.readouterr().out

    # 3) bili-dl cover BV --overwrite
    assert main(["cover", BV, "--overwrite"]) == 0
    capsys.readouterr()

    # 4) bili-dl download BV --no-metadata
    assert main(["download", BV, "--no-metadata"]) == 0
    capsys.readouterr()

    # 5) bili-dl comments BV --with-replies --reply-limit 0 (0 -> None unlimited)
    assert main(["comments", BV, "--with-replies", "--reply-limit", "0"]) == 0
    capsys.readouterr()

    # 6) Mutual exclusion: --with-replies + --root -> exit 2
    assert main(["comments", BV, "--with-replies", "--root", "123"]) == 2

    assert ("cover", (BV, ConflictPolicy.OVERWRITE)) in recorded
    assert ("media", (BV, False)) in recorded
    assert ("comments", (BV, True, None)) in recorded
