"""Cooperative cancellation and structured lifecycle events.

Frontends (CLI Rich progress, CLI --json, TUI, GUI) subscribe via EventSink
without Core knowing anything about terminal formatting or UI widgets.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Optional, TypeAlias

from .errors import CancelledError
from .models import Artifact, WarningInfo


class CancelToken:
    """Thread-safe cooperative cancellation token."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self, message: str = "操作已取消") -> None:
        if self._event.is_set():
            raise CancelledError(message)

    def wait(self, timeout: float) -> bool:
        """Sleep up to *timeout* seconds; return True immediately if cancelled."""
        return self._event.wait(timeout)


@dataclass(frozen=True)
class StageEvent:
    """High-level lifecycle stage transition (e.g. resolving, downloading, publishing)."""

    task_id: str
    stage: str
    detail: str = ""

    @property
    def kind(self) -> str:
        return "stage"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event": self.kind,
            "task_id": self.task_id,
            "stage": self.stage,
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload


@dataclass(frozen=True)
class ProgressEvent:
    """Incremental progress update (bytes downloaded, comment pages/records fetched, etc.)."""

    task_id: str
    label: str
    completed: int
    total: Optional[int] = None
    unit: str = "bytes"
    speed: Optional[float] = None
    eta_seconds: Optional[float] = None

    @property
    def kind(self) -> str:
        return "progress"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event": self.kind,
            "task_id": self.task_id,
            "label": self.label,
            "completed": self.completed,
            "unit": self.unit,
        }
        if self.total is not None:
            payload["total"] = self.total
        if self.speed is not None:
            payload["speed"] = self.speed
        if self.eta_seconds is not None:
            payload["eta_seconds"] = self.eta_seconds
        return payload


@dataclass(frozen=True)
class WarningEvent:
    """Non-fatal warning emitted while a task is still running."""

    task_id: str
    code: str
    message: str

    @property
    def kind(self) -> str:
        return "warning"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.kind,
            "task_id": self.task_id,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class ArtifactEvent:
    """Emitted as soon as an output artifact is published or skipped."""

    task_id: str
    artifact: Artifact

    @property
    def kind(self) -> str:
        return "artifact"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.kind,
            "task_id": self.task_id,
            "artifact": self.artifact.to_dict(),
        }


Event: TypeAlias = StageEvent | ProgressEvent | WarningEvent | ArtifactEvent
EventSink: TypeAlias = Callable[[Event], None]

# Canonical human-readable stage labels shared across CLI, TUI, and Web frontends.
STAGE_LABELS: dict[str, str] = {
    "starting": "准备中",
    "resolving": "解析目标",
    "downloading": "下载中",
    "merging": "合并封装",
    "postprocessing": "整理容器",
    "subtitles": "拉取字幕",
    "comments": "抓取评论",
    "digest_subtitles": "拉取摘要字幕",
    "digest_comments": "采样热门评论",
    "digest_replies": "采样热门回复",
    "fetching_list": "提取列表",
    "writing": "写入文件",
    "publishing": "原子发布",
    "done": "已完成",
}


def emit_event(sink: Optional[EventSink], event: Event) -> None:
    """Safely deliver an event when a subscriber is attached."""
    if sink is not None:
        sink(event)


def sleep_or_cancel(
    delay: float,
    cancel: Optional[CancelToken] = None,
    *,
    message: str = "操作已取消",
) -> None:
    """Sleep up to *delay* seconds while honoring cooperative cancellation."""
    if delay <= 0:
        return
    if cancel is not None:
        if cancel.wait(delay):
            cancel.raise_if_cancelled(message)
        return
    time.sleep(delay)


class WarningCollector:
    """Collect non-fatal :class:`WarningInfo` items while streaming :class:`WarningEvent`."""

    def __init__(
        self,
        task_id: str,
        on_event: Optional[EventSink] = None,
        *,
        initial: Sequence[WarningInfo] = (),
    ) -> None:
        self._task_id = task_id
        self._on_event = on_event
        self._items: list[WarningInfo] = list(initial)

    def __call__(self, code: str, message: str) -> None:
        info = WarningInfo(code, message)
        self._items.append(info)
        emit_event(
            self._on_event,
            WarningEvent(task_id=self._task_id, code=code, message=message),
        )

    def as_tuple(self) -> tuple[WarningInfo, ...]:
        return tuple(self._items)

    def __bool__(self) -> bool:
        return bool(self._items)

    def __getitem__(self, index: int) -> WarningInfo:
        return self._items[index]
