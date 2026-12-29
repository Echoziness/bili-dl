"""Headless Textual Pilot tests for single-stage Video/Audio/Text flow and Stage 2 modals."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from textual.widgets import Button, DataTable, Input, Switch, TextArea

from bili_dl.auth import AuthStatus, LoginResult, LogoutResult, QrSession
from bili_dl.client import VideoInspection
from bili_dl.content.search import SearchResult, VideoItem
from bili_dl.content.subtitles import SubtitleTrack
from bili_dl.core import (
    AppConfig,
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BiliHttpClient,
    CancelToken,
    CommentRequest,
    ConflictPolicy,
    CoverRequest,
    DigestRequest,
    ErrorCode,
    ErrorInfo,
    MediaRequest,
    ProgressEvent,
    QualityPreference,
    ScopeKind,
    SearchSort,
    SearchType,
    StageEvent,
    SubtitleRequest,
    TaskRequest,
    TaskResult,
    TaskStatus,
    WarningEvent,
)
from bili_dl.targets import PageMeta, QueryScope, VideoMeta, VideoStats
from bili_dl.tui import BiliTuiApp
from bili_dl.tui.modals import AccountModal, BatchModal, SettingsModal
from bili_dl.tui.widgets import ConfirmModal, ExportConfigModal, PillGroup

BV = "BV1ra411d7xU"


async def _wait_until(pilot: Any, predicate: Any, *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("Timed out waiting for Textual UI condition")
        await pilot.pause(0.02)


def test_stage_resolve_auto_qr_and_video_audio_text_shortcuts(tmp_path: Path) -> None:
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

        def inspect_video(self, target: str, **_kw: Any) -> VideoInspection:
            calls.append(f"inspect:{target}")
            pages = (
                PageMeta(part=1, cid=101, title="第一幕", duration_seconds=125),
                PageMeta(part=2, cid=102, title="第二幕", duration_seconds=240),
            )
            meta = VideoMeta(
                aid=123456,
                bvid=BV,
                title="测试多P视频",
                owner_name="测试UP",
                pages=pages,
                selected_parts=pages,
                duration_seconds=365,
                stats=VideoStats(view=70000, like=2892, favorite=3070),
            )
            tracks = (
                SubtitleTrack(
                    lan="ai-zh", lan_doc="中文（AI）", url="https://hdslb.com/1.json", is_ai=True
                ),
            )
            return VideoInspection(meta=meta, subtitles=((pages[0], tracks),), subtitle_probed=True)

        def run(
            self, target: str, req: TaskRequest, *, on_event: Any = None, **_kw: Any
        ) -> TaskResult:
            if isinstance(req, MediaRequest):
                calls.append(f"media:{target}:{req.mode.value}:{req.parts}:{req.embed_metadata}")
                art = Artifact(
                    ArtifactKind.AUDIO if req.mode.value == "audio" else ArtifactKind.VIDEO,
                    tmp_path / f"out.{req.mode.value}",
                )
                if on_event:
                    on_event(StageEvent("t1", "downloading", target))
                    on_event(ProgressEvent("t1", "media", 500, 1000, speed=100.0, eta_seconds=5.0))
                    on_event(ArtifactEvent("t1", art))
                return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))
            if isinstance(req, CoverRequest):
                calls.append(f"cover:{target}:{req.conflict.value}")
                return TaskResult(
                    target,
                    TaskStatus.SUCCEEDED,
                    artifacts=(Artifact(ArtifactKind.COVER, tmp_path / "cover.jpg"),),
                )
            if isinstance(req, SubtitleRequest):
                calls.append(f"sub:{target}:{req.all_tracks}:{req.parts}")
                art = Artifact(ArtifactKind.SUBTITLE, tmp_path / "a.srt")
                if on_event:
                    on_event(WarningEvent("t2", "w", "minor note"))
                    on_event(ArtifactEvent("t2", art))
                return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))
            if isinstance(req, DigestRequest):
                calls.append(f"digest:{target}:{req.output_format.value}:{req.comment_depth.value}")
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
            assert isinstance(req, CommentRequest)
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
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app.query_one("#stage-input", Input).value = BV
            await pilot.press("enter")

            await _wait_until(
                pilot,
                lambda: (
                    f"inspect:{BV}" in calls
                    and not app._busy
                    and app.query_one("#main-stage").has_content
                    and app.focused is app.query_one("#btn-act-video", Button)
                ),
            )
            assert "login_qr" in calls and state["logged_in"] is True
            assert not app.query_one("#content-stage").has_class("hidden")
            assert not app.query_one("#meta-pages").has_class("hidden")
            assert not app.query_one("#opt-parts-wrap").has_class("hidden")
            assert app.query_one("#btn-act-subtitle", Button).disabled is False

            await pilot.press("v")
            await _wait_until(
                pilot, lambda: f"media:{BV}:video:None:True" in calls and not app._busy
            )
            assert not app.query_one("#result-card").has_class("hidden")

            app.query_one("#opt-parts", Input).value = "1-2"
            await pilot.press("a")
            await _wait_until(
                pilot, lambda: f"media:{BV}:audio:1-2:True" in calls and not app._busy
            )

            await pilot.press("c")
            await _wait_until(pilot, lambda: f"cover:{BV}:skip" in calls and not app._busy)

            app.query_one("#opt-digest-depth", PillGroup).value = "brief"
            app.query_one("#opt-digest-format", PillGroup).value = "json"
            await pilot.pause()
            await pilot.press("d")
            await _wait_until(pilot, lambda: f"digest:{BV}:json:brief" in calls and not app._busy)

            app.query_one("#opt-sub-strategy", PillGroup).value = "all"
            await pilot.pause()
            await pilot.press("s")
            await _wait_until(pilot, lambda: f"sub:{BV}:True:1-2" in calls and not app._busy)

            app.query_one("#opt-cmt-scope", PillGroup).value = "tree"
            await pilot.pause()
            app.query_one("#opt-cmt-limit", Input).value = "50"
            app.query_one("#opt-cmt-reply-limit", Input).value = "15"
            app.query_one("#opt-cmt-fields", PillGroup).value = "full"
            await pilot.pause()
            await pilot.press("r")
            await _wait_until(
                pilot, lambda: f"cmt:{BV}:None:True:15:50:full" in calls and not app._busy
            )

            await pilot.press("slash")
            assert app.focused is app.query_one("#stage-input", Input)
            await pilot.press("escape")
            assert app.focused is app.query_one("#btn-act-video", Button)
            await pilot.press("escape")
            await pilot.pause()
            assert app.query_one("#content-stage").has_class("hidden")

    asyncio.run(scenario())


def test_stage_single_part_without_subtitles_disables_subtitle_action(tmp_path: Path) -> None:
    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="alice")

        def inspect_video(self, _target: str, **_kw: Any) -> VideoInspection:
            p1 = PageMeta(part=1, cid=11, title="P1", duration_seconds=60)
            meta = VideoMeta(
                aid=1,
                bvid=BV,
                title="单P无字幕",
                owner_name="UP",
                pages=(p1,),
                selected_parts=(p1,),
            )
            return VideoInspection(meta=meta, subtitles=((p1, ()),), subtitle_probed=True)

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.query_one("#stage-input", Input).value = BV
            await pilot.press("enter")
            await _wait_until(
                pilot,
                lambda: not app._busy and not app.query_one("#content-stage").has_class("hidden"),
            )
            assert app.query_one("#meta-pages").has_class("hidden")
            assert app.query_one("#opt-parts-wrap").has_class("hidden")
            sub_btn = app.query_one("#btn-act-subtitle", Button)
            assert sub_btn.disabled is True
            assert "无在线字幕" in str(sub_btn.label)

    asyncio.run(scenario())


def test_scope_url_routes_to_batch_modal_reuses_manifest_save_and_retry(tmp_path: Path) -> None:
    calls: list[str] = []
    run_calls: list[tuple[str, str, str | None]] = []
    failed_once = {"done": False}

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="bob")

        def search(self, req: Any, **_kw: Any) -> SearchResult:
            calls.append(f"search:{req.scope}:{req.max_items}")
            return SearchResult(
                scope=QueryScope(
                    ScopeKind.FAVORITE,
                    "https://www.bilibili.com/list/ml123456",
                    list_id=123456,
                ),
                result_kind=SearchType.VIDEO,
                keyword=req.keyword,
                sort=SearchSort.DEFAULT,
                title="默认收藏夹",
                items=(
                    VideoItem(bvid=BV, title="视频1", duration_seconds=120),
                    VideoItem(bvid="BV1xx411c7mD", title="视频2", duration_seconds=90),
                    VideoItem(bvid="", title="已失效", invalid=True, invalid_reason="已失效"),
                ),
            )

        def save_search(self, result: SearchResult, _req: Any, **_kw: Any) -> TaskResult:
            calls.append(f"save_search:{result.title}")
            return TaskResult(
                result.scope.canonical_url,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.MANIFEST, tmp_path / "fav.txt"),),
            )

        def run(self, target: str, req: TaskRequest, **_kw: Any) -> TaskResult:
            kind = "digest" if isinstance(req, DigestRequest) else "other"
            run_calls.append((kind, target, req.subdir))
            if target == "BV1xx411c7mD" and not failed_once["done"]:
                failed_once["done"] = True
                return TaskResult(
                    target,
                    TaskStatus.FAILED,
                    error=ErrorInfo(ErrorCode.DOWNLOAD_FAILED, "network error"),
                )
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.DIGEST, tmp_path / f"{target}.md"),),
            )

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.pause()
            app.query_one("#stage-input", Input).value = "ml123456"
            await pilot.press("enter")

            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, BatchModal)
                    and "search:https://www.bilibili.com/list/ml123456:100" in calls
                    and not app._busy
                ),
            )
            modal = app.screen
            assert isinstance(modal, BatchModal)
            manifest_text = modal.query_one("#batch-targets", TextArea).text
            assert BV in manifest_text
            assert "# @dir: 默认收藏夹" in manifest_text
            assert "[已失效]" in manifest_text

            modal.query_one("#btn-list-save", Button).press()
            await _wait_until(pilot, lambda: "save_search:默认收藏夹" in calls and not app._busy)

            modal.query_one("#batch-action", PillGroup).value = "digest"
            await pilot.pause()
            modal.query_one("#btn-batch-start", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    len(run_calls) == 2
                    and not app._busy
                    and modal.query_one("#batch-table", DataTable).row_count == 2
                ),
            )
            assert run_calls == [
                ("digest", BV, "默认收藏夹"),
                ("digest", "BV1xx411c7mD", "默认收藏夹"),
            ]
            retry_btn = modal.query_one("#btn-batch-retry-failed", Button)
            assert retry_btn.disabled is False and not retry_btn.has_class("hidden")

            retry_btn.press()
            await _wait_until(
                pilot,
                lambda: (
                    len(run_calls) == 3
                    and not app._busy
                    and modal.query_one("#btn-batch-retry-failed", Button).disabled is True
                ),
            )
            assert run_calls[2] == ("digest", "BV1xx411c7mD", "默认收藏夹")

    asyncio.run(scenario())


def test_account_and_settings_modals_logout_theme_and_safe_export(tmp_path: Path) -> None:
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

        def logout(self) -> LogoutResult:
            calls.append("logout")
            return LogoutResult(had_session=True, remote_revoked=True)

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            config_path=existing_cfg,
            session_dir=tmp_path,
            client_factory=FakeClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause()

            await pilot.press("ctrl+a")
            await pilot.pause()
            assert isinstance(app.screen, AccountModal)
            app.screen.query_one("#btn-acc-check", Button).press()
            await _wait_until(pilot, lambda: not app._busy and app._auth_status is not None)

            app.screen.query_one("#btn-acc-logout", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, ConfirmModal)
                    and bool(app.screen.query("#btn-modal-confirm"))
                ),
            )
            app.screen.query_one("#btn-modal-confirm", Button).press()
            await _wait_until(pilot, lambda: "logout" in calls)
            await pilot.press("escape")
            await pilot.pause()

            await pilot.press("ctrl+s")
            await pilot.pause()
            assert isinstance(app.screen, SettingsModal)
            app.screen.query_one("#cfg-theme", PillGroup).value = "bili-light"
            await pilot.pause()
            assert app.theme == "bili-light"

            app.screen.query_one("#cfg-quality", PillGroup).value = QualityPreference.FHD_1080.value
            app.screen.query_one("#cfg-conflict", PillGroup).value = ConflictPolicy.OVERWRITE.value
            app.screen.query_one("#cfg-proxy-mode", PillGroup).value = "custom"
            await pilot.pause()
            app.screen.query_one(
                "#cfg-proxy-url", Input
            ).value = "http://user:topsecret@127.0.0.1:7890"
            app.screen.query_one("#cfg-embed-meta", Switch).value = False

            app.screen.query_one("#btn-cfg-apply", Button).press()
            await _wait_until(
                pilot, lambda: app.config.download.quality == QualityPreference.FHD_1080
            )
            assert app.config.download.conflict == ConflictPolicy.OVERWRITE
            assert app._embed_metadata is False

            app.screen.query_one("#btn-cfg-export", Button).press()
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
    assert 'quality = "1080p"' in exported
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

        def inspect_video(self, _target: str, **_kw: Any) -> VideoInspection:
            p1 = PageMeta(1, 11, "P1", 100)
            meta = VideoMeta(
                aid=1, bvid=BV, title="T", owner_name="U", pages=(p1,), selected_parts=(p1,)
            )
            return VideoInspection(meta=meta, subtitles=(), subtitle_probed=True)

        def run(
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
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app.query_one("#stage-input", Input).value = BV
            await pilot.press("enter")
            await _wait_until(
                pilot,
                lambda: not app._busy and not app.query_one("#content-stage").has_class("hidden"),
            )

            await pilot.press("v")
            await _wait_until(pilot, started.is_set)

            app.query_one("#btn-cancel-task", Button).press()
            await _wait_until(pilot, lambda: cancelled_seen.is_set() and not app._busy)

    asyncio.run(scenario())
    assert cancelled_seen.is_set()


def test_tui_allows_queueing_multiple_actions_without_single_slot_lock(tmp_path: Path) -> None:
    first_started = threading.Event()
    release_first = threading.Event()
    completed: list[str] = []

    class QueueClient:
        def __enter__(self) -> QueueClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            return AuthStatus(logged_in=True, online_verified=True, uname="alice")

        def inspect_video(self, _target: str, **_kw: Any) -> VideoInspection:
            p1 = PageMeta(1, 11, "P1", 100)
            meta = VideoMeta(
                aid=1, bvid=BV, title="T", owner_name="U", pages=(p1,), selected_parts=(p1,)
            )
            return VideoInspection(meta=meta, subtitles=(), subtitle_probed=True)

        def run(self, target: str, req: TaskRequest, **_kw: Any) -> TaskResult:
            if isinstance(req, MediaRequest):
                first_started.set()
                release_first.wait(timeout=5.0)
                completed.append(f"media:{req.mode.value}")
            else:
                completed.append("cover")
            return TaskResult(target, TaskStatus.SUCCEEDED)

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=QueueClient,  # type: ignore[arg-type]
        )
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app.query_one("#stage-input", Input).value = BV
            await pilot.press("enter")
            await _wait_until(
                pilot,
                lambda: not app._busy and not app.query_one("#content-stage").has_class("hidden"),
            )

            # Submit video download; while it is blocked, immediately queue a cover download.
            await pilot.press("v")
            await _wait_until(pilot, first_started.is_set)
            await pilot.press("c")
            await _wait_until(pilot, lambda: app._queue.snapshot().queued_count == 1)

            release_first.set()
            await _wait_until(pilot, lambda: len(completed) == 2 and not app._busy)

    asyncio.run(scenario())
    assert completed == ["media:video", "cover"]
