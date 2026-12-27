"""Headless Textual tests for zero-network startup, Stage 0 focus, modals, themes, and 80-col shell."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from textual.widgets import Button, Footer, Input

from bili_dl.core import AppConfig
from bili_dl.tui import BiliTuiApp
from bili_dl.tui.modals import AccountModal, BatchModal, SettingsModal
from bili_dl.tui.widgets import HelpModal


def test_tui_zero_network_startup_modals_themes_logs_and_compact_topbar(tmp_path: Path) -> None:
    def forbidden_factory() -> Any:
        raise AssertionError("TUI startup must never instantiate BiliClient or probe network")

    async def scenario() -> None:
        app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            no_color=True,
            client_factory=forbidden_factory,
        )
        assert app.no_color is True
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            assert app.theme == "bili-dark"
            assert app.ENABLE_COMMAND_PALETTE is False
            assert app.focused is app.query_one("#stage-input", Input)
            assert app.query_one("#content-stage").has_class("hidden")
            assert app.query_one("#dock-bar").has_class("hidden")
            assert app.query_one("#log-drawer").has_class("hidden")
            assert "Ctrl+B" in str(app.query_one("#btn-top-batch", Button).label)

            for key, modal_cls in (
                ("ctrl+b", BatchModal),
                ("ctrl+a", AccountModal),
                ("ctrl+s", SettingsModal),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert isinstance(app.screen, modal_cls)
                await pilot.press("escape")
                await pilot.pause()
                assert not isinstance(app.screen, modal_cls)

            await pilot.press("ctrl+l")
            assert not app.query_one("#log-drawer").has_class("hidden")
            await pilot.press("ctrl+l")
            assert app.query_one("#log-drawer").has_class("hidden")

            for expected_theme in ("bili-gray", "bili-light", "bili-transparent", "bili-dark"):
                await pilot.press("ctrl+t")
                assert app.theme == expected_theme

            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, HelpModal)

        narrow_app = BiliTuiApp(
            config=AppConfig(),
            session_dir=tmp_path,
            client_factory=forbidden_factory,
        )
        async with narrow_app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert str(narrow_app.query_one("#btn-top-batch", Button).label) == "批量"
            assert str(narrow_app.query_one("#btn-top-settings", Button).label) == "偏好"

    asyncio.run(scenario())


def test_long_input_does_not_render_horizontal_scrollbar(tmp_path: Path) -> None:
    """Long URLs pasted into single-line Inputs must scroll text without a horizontal scrollbar."""
    from textual.events import Paste

    long_url = (
        "https://space.bilibili.com/14710405/lists/123456789"
        "?type=season&spm_id_from=333.999.0.0&extra=abcdefghijklm"
    )

    async def scenario() -> None:
        app = BiliTuiApp(config=AppConfig(), session_dir=tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            stage_input = app.query_one("#stage-input", Input)
            stage_input.post_message(Paste(long_url))
            await pilot.pause()
            assert stage_input.value == long_url
            assert stage_input.styles.scrollbar_size_horizontal == 0
            assert stage_input.scrollbar_gutter.bottom == 0
            assert stage_input.content_size.height == 1
            stage_svg = app.export_screenshot()
            assert "space.bilibili.com" in stage_svg or "extra=abcdefghijklm" in stage_svg

            footer = app.query_one(Footer)
            assert footer.styles.scrollbar_size_horizontal == 0
            assert footer.scrollbar_gutter.bottom == 0

            await pilot.press("ctrl+b")
            await pilot.pause()
            batch_input = app.screen.query_one("#batch-list-url", Input)
            batch_input.post_message(Paste(long_url))
            await pilot.pause()
            assert batch_input.value == long_url
            assert batch_input.styles.scrollbar_size_horizontal == 0
            assert batch_input.scrollbar_gutter.bottom == 0
            assert batch_input.content_size.height == 1
            batch_svg = app.export_screenshot()
            assert "space.bilibili.com" in batch_svg or "extra=abcdefghijklm" in batch_svg

    asyncio.run(scenario())


def test_qr_modal_unmount_cancels_polling_token(tmp_path: Path) -> None:
    """Quitting the TUI while QrLoginModal is open must cancel its background polling token."""
    import threading

    from bili_dl.tui.widgets.qr_modal import QrLoginModal

    started = threading.Event()
    cancelled = threading.Event()

    class BlockingQrClient:
        def __enter__(self) -> BlockingQrClient:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def login_qr(self, *, cancel: object = None, **_kw: object) -> object:
            from bili_dl.core.errors import CancelledError

            started.set()
            assert cancel is not None
            token = cancel
            while not getattr(token, "is_cancelled", False):
                threading.Event().wait(0.02)
            cancelled.set()
            raise CancelledError("cancelled")

    async def scenario() -> None:
        app = BiliTuiApp(config=AppConfig(), session_dir=tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            modal = QrLoginModal(lambda: BlockingQrClient())  # type: ignore[arg-type, return-value]
            app.push_screen(modal)
            await pilot.pause()
            assert started.wait(timeout=2.0)
            app.exit()
        assert cancelled.wait(timeout=2.0)

    asyncio.run(scenario())
