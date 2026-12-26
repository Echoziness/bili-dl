"""Headless Textual Pilot tests split by view: download, comments, batch, tools, account/settings, cancel."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from textual.widgets import Button, DataTable, Input, Switch, TextArea

from bili_dl.auth import AuthStatus, LoginResult, QrSession
from bili_dl.content.subtitles import SubtitleTrack
from bili_dl.core import (
    AppConfig,
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    BiliHttpClient,
    CancelToken,
    ErrorCode,
    ErrorInfo,
    MediaMode,
    ProgressEvent,
    StageEvent,
    TaskResult,
    TaskStatus,
    WarningEvent,
)
from bili_dl.targets import PageMeta, VideoMeta
from bili_dl.tui import BiliTuiApp
from bili_dl.tui.widgets import ConfirmModal, ExportConfigModal, PillGroup

BV = "BV1Got26ZE5K"


async def _wait_until(pilot: Any, predicate: Any, *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("Timed out waiting for Textual UI condition")
        await pilot.pause(0.02)


def test_download_view_preview_auto_qr_subtitles_and_audio(tmp_path: Path) -> None:
    calls: list[str] = []
    state = {"logged_in": False}

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(
                logged_in=state["logged_in"],
                online_verified=True,
                uname="alice" if state["logged_in"] else None,
                renewal_required=False,
                auto_renewal_enabled=True,
            )

        def login_qr(self, *, on_session: Any, on_scanned: Any, **_kw: Any) -> LoginResult:
            with BiliHttpClient() as http:
                on_session(
                    QrSession(
                        url="https://passport.bilibili.com/scan?qrcode_key=k1",
                        key="k1",
                        http=http,
                    )
                )
            on_scanned()
            state["logged_in"] = True
            calls.append("login_qr")
            return LoginResult(uname="alice", auto_renewal_enabled=True)

        def resolve_video(self, target: str, *, parts: str | None = None) -> VideoMeta:
            calls.append(f"resolve:{target}:{parts}")
            pages = (
                PageMeta(part=1, cid=101, title="第一幕", duration_seconds=125),
                PageMeta(part=2, cid=102, title="第二幕", duration_seconds=240),
            )
            return VideoMeta(
                aid=123456,
                bvid=BV,
                title="测试多P视频",
                owner_name="测试UP",
                pages=pages,
                selected_parts=pages,
            )

        def list_subtitles(
            self, target: str, *, parts: str | None = None
        ) -> list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]:
            calls.append(f"list_subs:{target}:{parts}")
            page = PageMeta(part=1, cid=101, title="第一幕", duration_seconds=125)
            tracks = (
                SubtitleTrack(lan="zh-CN", lan_doc="中文（简体）", url="https://hdslb.com/1.json"),
                SubtitleTrack(
                    lan="ai-zh", lan_doc="中文（AI）", url="https://hdslb.com/2.json", is_ai=True
                ),
            )
            return [(page, tracks)]

        def download_subtitles(
            self, target: str, req: Any, *, on_event: Any = None, **_kw: Any
        ) -> TaskResult:
            calls.append(f"sub:{target}:{req.all_tracks}:{req.parts}")
            art = Artifact(ArtifactKind.SUBTITLE, tmp_path / "a.srt")
            if on_event:
                on_event(StageEvent("t1", "subtitles", target))
                on_event(WarningEvent("t1", "w", "minor note"))
                on_event(ArtifactEvent("t1", art))
            return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))

        def download_media(
            self, target: str, req: Any, *, on_event: Any = None, **_kw: Any
        ) -> TaskResult:
            calls.append(
                f"media:{target}:{req.mode.value}:{req.vcodec.value}:{req.acodec.value}:{req.parts}"
            )
            art = Artifact(ArtifactKind.AUDIO, tmp_path / "a.m4a")
            if on_event:
                on_event(StageEvent("t2", "downloading", target))
                on_event(ProgressEvent("t2", "audio", 500, 1000, speed=100.0, eta_seconds=5.0))
                on_event(ArtifactEvent("t2", art))
            return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause()
            app.query_one("#dl-target", Input).value = BV

            app.query_one("#btn-dl-preview", Button).press()
            await _wait_until(pilot, lambda: f"resolve:{BV}:None" in calls and not app._busy)
            assert "login_qr" in calls and state["logged_in"] is True
            assert not app.query_one("#dl-feedback-sheet").has_class("hidden")

            app.query_one("#dl-mode", PillGroup).value = MediaMode.SUBTITLE.value
            app.query_one("#dl-sub-strategy", PillGroup).value = "all"
            await pilot.pause()
            app.query_one("#btn-dl-sub-probe", Button).press()
            await _wait_until(pilot, lambda: f"list_subs:{BV}:None" in calls and not app._busy)

            app.query_one("#btn-dl-start", Button).press()
            await _wait_until(pilot, lambda: f"sub:{BV}:True:None" in calls and not app._busy)

            app.query_one("#dl-mode", PillGroup).value = MediaMode.AUDIO.value
            app.query_one("#dl-parts", Input).value = "1-2"
            app.query_one("#dl-vcodec", PillGroup).value = "av1"
            app.query_one("#dl-acodec", PillGroup).value = "flac"
            await pilot.pause()
            app.query_one("#btn-dl-start", Button).press()
            await _wait_until(
                pilot, lambda: f"media:{BV}:audio:av1:flac:1-2" in calls and not app._busy
            )

    asyncio.run(scenario())


def test_comments_view_replies_and_complete_reply_tree(tmp_path: Path) -> None:
    calls: list[str] = []

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="bob")

        def download_comments(
            self, target: str, req: Any, *, on_event: Any = None, **_kw: Any
        ) -> TaskResult:
            calls.append(
                f"cmt:{target}:{req.root_id}:{req.with_replies}:{req.reply_limit}:{req.limit}:{req.fields.value}"
            )
            art = Artifact(ArtifactKind.COMMENTS, tmp_path / "c.json")
            if on_event:
                on_event(ProgressEvent("c1", "comments", 50, unit="items"))
                on_event(ArtifactEvent("c1", art))
            return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause()
            app.action_switch_view("comments")
            await pilot.pause()
            app.query_one("#cmt-target", Input).value = BV

            app.query_one("#cmt-scope", PillGroup).value = "replies"
            await pilot.pause()
            app.query_one("#cmt-root-id", Input).value = "987654"
            app.query_one("#cmt-limit", Input).value = "50"
            app.query_one("#cmt-fields", PillGroup).value = "full"
            app.query_one("#btn-cmt-start", Button).press()
            await _wait_until(
                pilot, lambda: f"cmt:{BV}:987654:False:20:50:full" in calls and not app._busy
            )

            app.query_one("#cmt-scope", PillGroup).value = "tree"
            await pilot.pause()
            assert not app.query_one("#cmt-reply-limit-wrap").has_class("hidden")
            app.query_one("#cmt-reply-limit", Input).value = "15"
            app.query_one("#btn-cmt-start", Button).press()
            await _wait_until(
                pilot, lambda: f"cmt:{BV}:None:True:15:50:full" in calls and not app._busy
            )

    asyncio.run(scenario())


def test_batch_view_load_run_and_retry_failed(tmp_path: Path) -> None:
    batch_file = tmp_path / "urls.txt"
    batch_file.write_text(f"# header\n{BV}\nav123\n", encoding="utf-8")
    batch_runs: list[list[str]] = []

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="bob")

        def download_batch(self, targets: list[str], **_kw: Any) -> BatchResult:
            batch_runs.append(list(targets))
            if len(batch_runs) == 1:
                return BatchResult(
                    (
                        TaskResult(
                            BV,
                            TaskStatus.SUCCEEDED,
                            artifacts=(Artifact(ArtifactKind.AUDIO, tmp_path / "1.m4a"),),
                        ),
                        TaskResult(
                            "av123",
                            TaskStatus.FAILED,
                            error=ErrorInfo(ErrorCode.DOWNLOAD_FAILED, "network error"),
                        ),
                    )
                )
            return BatchResult((TaskResult("av123", TaskStatus.SUCCEEDED),))

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 42)) as pilot:
            await pilot.pause()
            app.action_switch_view("batch")
            await pilot.pause()
            app.query_one("#batch-file", Input).value = str(batch_file)
            app.query_one("#btn-batch-load", Button).press()
            await _wait_until(pilot, lambda: BV in app.query_one("#batch-targets", TextArea).text)

            app.query_one("#btn-batch-start", Button).press()
            await _wait_until(pilot, lambda: len(batch_runs) == 1 and not app._busy)
            assert app.query_one("#batch-table", DataTable).row_count == 2
            retry_btn = app.query_one("#btn-batch-retry-failed", Button)
            assert retry_btn.disabled is False and not retry_btn.has_class("hidden")

            retry_btn.press()
            await _wait_until(pilot, lambda: len(batch_runs) == 2 and not app._busy)
            assert batch_runs == [[BV, "av123"], ["av123"]]
            assert app.query_one("#btn-batch-retry-failed", Button).disabled is True

    asyncio.run(scenario())


def test_tools_view_info_and_cover(tmp_path: Path) -> None:
    calls: list[str] = []

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="alice")

        def resolve_video(self, target: str, **_kw: Any) -> VideoMeta:
            calls.append(f"resolve:{target}")
            p1 = PageMeta(1, 11, "P1", 100)
            return VideoMeta(
                aid=100,
                bvid=BV,
                title="工具箱测试视频",
                owner_name="作者",
                pages=(p1,),
                selected_parts=(p1,),
                cover_url="https://i0.hdslb.com/cover.jpg",
                tname="科技",
                pubdate=1700000000,
                description="简介文案",
            )

        def download_cover(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"cover:{target}:{req.conflict.value}")
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.COVER, tmp_path / "cover.jpg"),),
            )

        def download_digest(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"digest:{target}:{req.comment_depth.value}:{req.conflict.value}")
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(
                    Artifact(
                        ArtifactKind.DIGEST,
                        tmp_path / "demo.md",
                        metadata={"subtitle_tracks": 1, "comments_fetched": 20},
                    ),
                ),
            )

        def export_list(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"list:{target}:{req.max_items}:{req.conflict.value}")
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(
                    Artifact(
                        ArtifactKind.LIST,
                        tmp_path / "fav.txt",
                        metadata={"valid_count": 12, "invalid_count": 1},
                    ),
                ),
            )

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause()
            app.action_switch_view("tools")
            await pilot.pause()
            app.query_one("#tools-target", Input).value = BV

            app.query_one("#btn-tools-info", Button).press()
            await _wait_until(pilot, lambda: f"resolve:{BV}" in calls and not app._busy)
            assert not app.query_one("#tools-result-sheet").has_class("hidden")

            app.query_one("#btn-tools-cover", Button).press()
            await _wait_until(pilot, lambda: f"cover:{BV}:skip" in calls and not app._busy)

            app.query_one("#tools-digest-depth", PillGroup).value = "brief"
            await pilot.pause()
            app.query_one("#btn-tools-digest", Button).press()
            await _wait_until(pilot, lambda: f"digest:{BV}:brief:skip" in calls and not app._busy)

            app.query_one("#tools-target", Input).value = "ml123456"
            app.query_one("#tools-list-limit", PillGroup).value = "30"
            await pilot.pause()
            app.query_one("#btn-tools-list", Button).press()
            await _wait_until(pilot, lambda: "list:ml123456:30:skip" in calls and not app._busy)

    asyncio.run(scenario())


def test_account_and_settings_views_logout_and_safe_export(tmp_path: Path) -> None:
    existing_cfg = tmp_path / "config.toml"
    existing_cfg.write_text("# user comment\n", encoding="utf-8")
    exported_cfg = tmp_path / "safe.toml"
    calls: list[str] = []

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            calls.append("auth_status")
            return AuthStatus(
                logged_in=True,
                online_verified=True,
                uname="bob",
                renewal_required=False,
                auto_renewal_enabled=True,
            )

        def logout(self) -> None:
            calls.append("logout")

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            config_path=existing_cfg,
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 42)) as pilot:
            await pilot.pause()

            app.action_switch_view("account")
            await pilot.pause()
            app.query_one("#btn-acc-check", Button).press()
            await _wait_until(pilot, lambda: not app._busy and app._auth_status is not None)

            app.query_one("#btn-acc-logout", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, ConfirmModal)
                    and bool(app.screen.query("#btn-modal-confirm"))
                ),
            )
            app.screen.query_one("#btn-modal-confirm", Button).press()
            await _wait_until(pilot, lambda: "logout" in calls)

            app.action_switch_view("settings")
            await pilot.pause()
            app.query_one("#cfg-mode", PillGroup).value = "audio"
            app.query_one("#cfg-conflict", PillGroup).value = "overwrite"
            app.query_one("#cfg-proxy-mode", PillGroup).value = "custom"
            await pilot.pause()
            app.query_one("#cfg-proxy-url", Input).value = "http://user:topsecret@127.0.0.1:7890"
            app.query_one("#cfg-insecure", Switch).value = True

            app.query_one("#btn-cfg-apply", Button).press()
            await _wait_until(pilot, lambda: app.config.download.mode == MediaMode.AUDIO)
            assert app.config.network.insecure is True

            app.query_one("#btn-cfg-export", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, ExportConfigModal)
                    and bool(app.screen.query("#export-path-input"))
                    and bool(app.screen.query("#btn-export-confirm"))
                ),
            )
            app.screen.query_one("#export-path-input", Input).value = str(exported_cfg)
            app.screen.query_one("#btn-export-confirm", Button).press()
            await _wait_until(pilot, lambda: exported_cfg.is_file())

    asyncio.run(scenario())

    assert existing_cfg.read_text(encoding="utf-8") == "# user comment\n"
    exported = exported_cfg.read_text(encoding="utf-8")
    assert "topsecret" not in exported
    assert "version = 1" in exported
    assert 'mode = "audio"' in exported
    assert 'conflict = "overwrite"' in exported


def test_active_task_cancellation_triggers_cancel_token(tmp_path: Path) -> None:
    started = threading.Event()
    cancelled_seen = threading.Event()

    class BlockingClient:
        def __enter__(self) -> BlockingClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="alice")

        def download_media(
            self,
            target: str,
            _req: Any,
            *,
            cancel: CancelToken | None = None,
            **_kw: Any,
        ) -> TaskResult:
            started.set()
            if cancel is not None and cancel.wait(5.0):
                cancelled_seen.set()
                return TaskResult(target, TaskStatus.CANCELLED)
            return TaskResult(target, TaskStatus.SUCCEEDED)

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=BlockingClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(130, 38)) as pilot:
            await pilot.pause()
            app.query_one("#dl-target", Input).value = BV
            app.query_one("#btn-dl-start", Button).press()
            await _wait_until(pilot, started.is_set)

            app.query_one("#btn-cancel-task", Button).press()
            await _wait_until(pilot, lambda: cancelled_seen.is_set() and not app._busy)

    asyncio.run(scenario())
    assert cancelled_seen.is_set()
