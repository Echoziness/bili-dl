"""Headless Textual tests for zero-network startup, Stage 0 focus, modals, themes, and 80-col shell."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from textual.widgets import Button, Input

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
