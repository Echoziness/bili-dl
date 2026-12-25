"""Borderless slim matte left navigation rail with brand and ambient bottom status."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Container, Vertical
from textual.message import Message
from textual.widgets import Static

from ... import __version__

NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("download", "1", "下载"),
    ("comments", "2", "评论"),
    ("batch", "3", "批量"),
    ("tools", "4", "工具"),
    ("account", "5", "账号"),
    ("settings", "6", "设置"),
)


class _RailItem(Static):
    """Single borderless navigation item in the left rail."""

    can_focus = True

    def __init__(self, key: str, shortcut: str, label: str, *, active: bool = False) -> None:
        text = Text()
        text.append(f"{shortcut}  ", style="dim")
        text.append(label)
        super().__init__(text, id=f"nav-{key}", classes="rail-item")
        self.nav_key = key
        self.set_class(active, "active")

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if isinstance(self.parent, Container):
            self.post_message(LeftRail.Selected(self.nav_key))

    def on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            self.post_message(LeftRail.Selected(self.nav_key))
            event.stop()


class _RailAction(Static):
    """Quiet clickable footer item in the left rail (theme / help)."""

    can_focus = True

    def __init__(self, text: Text, action_name: str, *, id: Optional[str] = None) -> None:
        super().__init__(text, id=id, classes="rail-meta-action")
        self._action_name = action_name

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(LeftRail.ActionClicked(self._action_name))

    def on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            self.post_message(LeftRail.ActionClicked(self._action_name))
            event.stop()


class LeftRail(Vertical):
    """Slim borderless tonal navigation sidebar (collapses cleanly on narrow viewports)."""

    class Selected(Message):
        def __init__(self, view_key: str) -> None:
            super().__init__()
            self.view_key = view_key

    class ActionClicked(Message):
        def __init__(self, action_name: str) -> None:
            super().__init__()
            self.action_name = action_name

    def __init__(self, *, no_color: bool = False, id: Optional[str] = "left-rail") -> None:
        super().__init__(id=id)
        self._no_color = no_color
        self._active = "download"

    def compose(self) -> ComposeResult:
        brand = Text()
        brand.append("● ", style="#E87EA1" if not self._no_color else "bold")
        brand.append("bili-dl", style="bold")
        yield Static(brand, id="rail-brand")
        yield Static(Text(f"v{__version__}", style="dim"), id="rail-version")

        with Container(id="rail-nav"):
            for key, shortcut, label in NAV_ITEMS:
                yield _RailItem(key, shortcut, label, active=(key == self._active))

        yield Static("", id="rail-spacer")

        with Vertical(id="rail-footer"):
            yield Static(Text("○ 未登录", style="dim"), id="rail-session")
            yield Static(Text("直连", style="dim"), id="rail-proxy")
            yield _RailAction(Text("◐  暗色", style="dim"), "cycle_theme", id="rail-theme")
            yield _RailAction(Text("? 快捷键与帮助", style="dim"), "show_help", id="rail-help")

    def set_active(self, view_key: str) -> None:
        self._active = view_key
        for item in self.query(_RailItem):
            item.set_class(item.nav_key == view_key, "active")

    def update_status(
        self,
        *,
        session_text: Text,
        proxy_label: str,
        theme_label: str,
    ) -> None:
        self.query_one("#rail-session", Static).update(session_text)
        self.query_one("#rail-proxy", Static).update(Text(f"网络  {proxy_label}", style="dim"))
        self.query_one("#rail-theme", _RailAction).update(Text(f"◐  {theme_label}", style="dim"))
