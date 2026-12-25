"""Borderless tactile segmented pill selector replacing heavy dropdown walls."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Optional

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.widgets import Static


class _PillItem(Static):
    """Single focusable, clickable tonal pill inside a PillGroup."""

    can_focus = True

    def __init__(self, label: str, value: str, *, selected: bool = False) -> None:
        super().__init__(Text(label), classes="pill-item")
        self.pill_label = label
        self.pill_value = value
        self.set_class(selected, "selected")

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.focus()
        if isinstance(self.parent, PillGroup):
            self.parent._select_value(self.pill_value, emit=True)

    def on_key(self, event: events.Key) -> None:
        if not isinstance(self.parent, PillGroup):
            return
        if event.key in {"enter", "space"}:
            self.parent._select_value(self.pill_value, emit=True)
            event.stop()
        elif event.key == "left":
            self.parent._step_focus(self, -1)
            event.stop()
        elif event.key == "right":
            self.parent._step_focus(self, 1)
            event.stop()


class PillGroup(Horizontal):
    """Horizontal borderless segmented selector with mouse and keyboard support."""

    class Changed(Message):
        """Posted whenever the active pill value changes."""

        def __init__(self, group: PillGroup, value: str) -> None:
            super().__init__()
            self.pill_group = group
            self.value = value

        @property
        def control(self) -> PillGroup:
            return self.pill_group

    def __init__(
        self,
        options: Sequence[tuple[str, str]],
        *,
        value: Optional[str] = None,
        id: Optional[str] = None,
        classes: Optional[str] = None,
    ) -> None:
        base_classes = f"pill-group {classes}" if classes else "pill-group"
        super().__init__(id=id, classes=base_classes)
        self._options = list(options)
        default_val = options[0][1] if options else ""
        self._value = value if value is not None else default_val

    def compose(self) -> ComposeResult:
        for label, val in self._options:
            yield _PillItem(label, val, selected=(val == self._value))

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, new_value: str) -> None:
        self._select_value(new_value, emit=True)

    def set_value_silent(self, new_value: str) -> None:
        self._select_value(new_value, emit=False)

    def _select_value(self, new_value: str, *, emit: bool) -> None:
        valid = {val for _, val in self._options}
        if new_value not in valid:
            return
        changed = new_value != self._value
        self._value = new_value
        for item in self.query(_PillItem):
            item.set_class(item.pill_value == new_value, "selected")
        if changed and emit:
            self.post_message(self.Changed(self, new_value))

    def _step_focus(self, current: _PillItem, delta: int) -> None:
        items = list(self.query(_PillItem))
        if not items:
            return
        try:
            idx = items.index(current)
        except ValueError:
            return
        target = items[(idx + delta) % len(items)]
        target.focus()
        self._select_value(target.pill_value, emit=True)
