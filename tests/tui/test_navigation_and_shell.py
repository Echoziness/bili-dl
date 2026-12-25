"""Headless Textual tests for zero-network startup, navigation, themes, logs, and layout."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from textual.widgets import ContentSwitcher

from bili_dl.core import AppConfig
from bili_dl.tui import BiliTuiApp
from bili_dl.tui.widgets import HelpModal


def test_tui_zero_network_startup_navigation_themes_logs_and_help(tmp_path: Path) -> None:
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
        async with app.run_test(size=(130, 38)) as pilot:
            await pilot.pause()
            assert not app.query_one("#shell").has_class("narrow")
            assert app.theme == "bili-dark"
            assert app.ENABLE_COMMAND_PALETTE is False
            assert app.query_one("#dock-bar").has_class("hidden")
            assert app.query_one("#log-drawer").has_class("hidden")

            for key, view_id in (
                ("2", "comments-view"),
                ("3", "batch-view"),
                ("4", "tools-view"),
                ("5", "account-view"),
                ("6", "settings-view"),
                ("1", "download-view"),
            ):
                await pilot.press(key)
                assert app.query_one("#stage-switcher", ContentSwitcher).current == view_id

            await pilot.press("l")
            assert not app.query_one("#log-drawer").has_class("hidden")
            await pilot.press("l")
            assert app.query_one("#log-drawer").has_class("hidden")

            for expected_theme in ("bili-gray", "bili-light", "bili-transparent", "bili-dark"):
                await pilot.press("t")
                assert app.theme == expected_theme

            await pilot.press("question_mark")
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
        async with narrow_app.run_test(size=(84, 28)) as pilot:
            await pilot.pause()
            assert narrow_app.query_one("#shell").has_class("narrow")

    asyncio.run(scenario())
