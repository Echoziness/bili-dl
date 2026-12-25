"""Tests for the independent lightweight TUI wizard frontend."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bili_dl.auth import AuthStatus, LoginResult, QrSession
from bili_dl.core import (
    AppConfig,
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    BiliHttpClient,
    ErrorCode,
    ErrorInfo,
    ProgressEvent,
    StageEvent,
    TaskResult,
    TaskStatus,
    WarningEvent,
)
from bili_dl.tui import Back, InteractiveApp, WizardTerminal

BV = "BV1Got26ZE5K"


class ScriptedWizard(WizardTerminal):
    def __init__(self, choices: list[Any], texts: list[str] | None = None) -> None:
        super().__init__(no_color=True)
        self.enhanced = False
        self._choices = iter(choices)
        self._texts = iter(texts or [])
        self.pauses = 0

    def pause(self, label: str = "返回首页") -> None:
        self.pauses += 1

    def select(self, title: str, choices: Any, **kwargs: Any) -> str:
        val = next(self._choices)
        if isinstance(val, BaseException):
            raise val
        assert val in dict(choices), (title, val)
        return val

    def text(self, title: str, **kwargs: Any) -> str:
        val = next(self._texts)
        if kwargs.get("validate"):
            assert kwargs["validate"](val) is True
        return val


def test_plain_wizard_terminal_menus_events_and_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    term = WizardTerminal(no_color=True)
    term.enhanced = False
    inputs = iter(["bad", "9", "", "2", "q"])
    monkeypatch.setattr(term, "_plain_prompt", lambda _p: next(inputs))
    assert term.select("模式", [("a", "音频"), ("v", "视频")], default="v") == "v"
    assert term.select("模式", [("a", "音频"), ("v", "视频")]) == "v"
    with pytest.raises(Back):
        term.select("模式", [("a", "音频")])

    t_inputs = iter(["abc", "42", "q"])
    monkeypatch.setattr(term, "_plain_prompt", lambda _p: next(t_inputs))
    assert term.text("数字", validate=lambda s: s.isdigit()) == "42"
    with pytest.raises(Back):
        term.text("取消")

    term.on_event(WarningEvent("t", "w", "warn"))
    term.on_event(StageEvent("t", "downloading", BV))
    term.on_event(ProgressEvent("t", "video", 10, 100))
    term.on_event(ArtifactEvent("t", Artifact(ArtifactKind.VIDEO, tmp_path / "v.mp4")))
    term.show_result(TaskResult(BV, TaskStatus.SUCCEEDED))
    term.show_result(TaskResult(BV, TaskStatus.SKIPPED))
    term.show_result(
        TaskResult(BV, TaskStatus.PARTIAL, error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "err"))
    )
    term.show_result(TaskResult(BV, TaskStatus.CANCELLED))
    term.show_result(
        TaskResult(BV, TaskStatus.FAILED, error=ErrorInfo(ErrorCode.DOWNLOAD_FAILED, "x"))
    )
    term.show_qr("https://passport.bilibili.com/scan?qrcode_key=k1")


def test_tui_download_comments_and_account_journeys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    class FakeClient:
        logged_in = False

        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(
                logged_in=FakeClient.logged_in,
                online_verified=True,
                uname="alice" if FakeClient.logged_in else None,
                renewal_required=False,
                auto_renewal_enabled=True,
            )

        def login_qr(self, *, on_session: Any, on_scanned: Any, **_kw: Any) -> LoginResult:
            with BiliHttpClient() as http:
                on_session(
                    QrSession(
                        url="https://passport.bilibili.com/scan?qrcode_key=x", key="x", http=http
                    )
                )
            on_scanned()
            FakeClient.logged_in = True
            calls.append("login")
            return LoginResult(uname="alice", auto_renewal_enabled=True)

        def logout(self) -> None:
            FakeClient.logged_in = False
            calls.append("logout")

        def download_subtitles(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"sub:{target}:{req.all_tracks}")
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.SUBTITLE, tmp_path / "a.srt"),),
            )

        def download_comments(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"cmt:{target}:{req.root_id}:{req.limit}")
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.COMMENTS, tmp_path / "c.json"),),
            )

    monkeypatch.setattr("bili_dl.tui.app.BiliClient", FakeClient)

    term = ScriptedWizard(
        [
            # Download subtitle with advanced options + login recovery
            "download",
            "subtitle",
            "advanced",
            "subs",
            "all",
            "start",
            "login",
            # Comments replies with limit
            "comments",
            "replies",
            "limit",
            "lean",
            # Account status + logout
            "account",
            "status",
            "account",
            "logout",
            "yes",
            # Help + cancel + exit
            "help",
            Back(),
            "exit",
        ],
        [BV, BV, "12345", "50"],
    )
    app = InteractiveApp(config=AppConfig(), terminal=term)
    assert app.run() == 0
    assert calls == ["login", f"sub:{BV}:True", f"cmt:{BV}:12345:50", "logout"]


def test_tui_batch_retry_only_repeats_failed_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    batch_file = tmp_path / "urls.txt"
    batch_file.write_text(f"{BV}\nav123\n", encoding="utf-8")
    runs: list[list[str]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="alice")

        def download_batch(self, targets: list[str], **_kw: Any) -> BatchResult:
            runs.append(list(targets))
            if len(runs) == 1:
                return BatchResult(
                    (
                        TaskResult(
                            BV,
                            TaskStatus.SUCCEEDED,
                            artifacts=(Artifact(ArtifactKind.AUDIO, tmp_path / "1.m4a"),),
                        ),
                        TaskResult("av123", TaskStatus.FAILED),
                    )
                )
            return BatchResult((TaskResult("av123", TaskStatus.SUCCEEDED),))

    monkeypatch.setattr("bili_dl.tui.app.BiliClient", FakeClient)

    term = ScriptedWizard(
        ["batch", "media", "audio", "yes", "yes", "yes", "exit"],
        [str(batch_file)],
    )
    app = InteractiveApp(config=AppConfig(), terminal=term)
    assert app.run() == 0
    assert runs == [[BV, "av123"], ["av123"]]


def test_tui_settings_flow_and_safe_export(tmp_path: Path) -> None:
    existing = tmp_path / "config.toml"
    existing.write_text("# user comment\n", encoding="utf-8")
    new_cfg = tmp_path / "safe.toml"

    term = ScriptedWizard(
        [
            "settings",
            "mode",
            "audio",
            "conflict",
            "overwrite",
            "insecure",
            "yes",
            "proxy",
            "custom",
            "export",
            "back",
            "exit",
        ],
        ["http://user:topsecret@127.0.0.1:7890", str(new_cfg)],
    )
    app = InteractiveApp(config=AppConfig(), config_path=existing, terminal=term)
    assert app.run() == 0
    assert existing.read_text(encoding="utf-8") == "# user comment\n"
    exported = new_cfg.read_text(encoding="utf-8")
    assert "topsecret" not in exported
    assert "version = 1" in exported
    assert 'mode = "audio"' in exported
    assert 'conflict = "overwrite"' in exported
