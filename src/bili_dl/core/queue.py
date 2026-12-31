"""Core typed FIFO / concurrent task queue shared by Web, TUI, and SDK callers.

Architectural properties:
- Dependency inversion: depends only on ``core/`` primitives and :class:`TaskExecutor`
  Protocol (satisfied structurally by :class:`bili_dl.BiliClient` without cyclic imports).
- Immutable public snapshots (``frozen=True``) eliminate ad-hoc dict state machines in
  frontends while keeping thread-safe mutable bookkeeping encapsulated inside the queue.
- Default ``max_workers=1`` enforces strict FIFO sequential execution to respect rate
  limits; ``max_workers > 1`` enables concurrent multi-task execution with per-job
  ``task_id`` event routing and cooperative cancellation without changing callers.
"""

from __future__ import annotations

import contextlib
import threading
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import TracebackType
from typing import Any, Literal, Optional, Protocol

from .errors import BiliError, CancelledError, ErrorCode, ErrorInfo, UsageError
from .events import (
    ArtifactEvent,
    CancelToken,
    Event,
    EventSink,
    ProgressEvent,
    StageEvent,
    WarningEvent,
)
from .models import (
    Artifact,
    CommentRequest,
    CoverRequest,
    DigestRequest,
    MediaRequest,
    SubtitleRequest,
    TaskRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)

_AUTH_SHORT_CIRCUIT_CODES = frozenset({ErrorCode.AUTH_NOT_LOGGED_IN, ErrorCode.AUTH_EXPIRED})
DEFAULT_MAX_QUEUED = 2000
_MAX_JOB_WARNINGS = 200


class JobState(StrEnum):
    """Lifecycle state of a queued or executed task."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    FAILED = "failed"


class TaskExecutor(Protocol):
    """Minimal synchronous execution contract structurally satisfied by ``BiliClient``."""

    def run(
        self,
        target: str,
        request: TaskRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult: ...

    def close(self) -> None: ...


ExecutorFactory = Callable[[], TaskExecutor]


def infer_task_action(request: TaskRequest) -> str:
    """Derive a concise canonical action identifier from any typed :data:`TaskRequest`."""
    if isinstance(request, MediaRequest):
        return request.mode.value
    if isinstance(request, SubtitleRequest):
        return "subtitle"
    if isinstance(request, CoverRequest):
        return "cover"
    if isinstance(request, DigestRequest):
        return "digest"
    if isinstance(request, CommentRequest):
        return "comments"
    return "task"


@dataclass(frozen=True)
class TaskSpec:
    """Immutable, serializable specification for one queued execution unit."""

    target: str
    request: TaskRequest
    action: str = ""
    label: str = ""

    @property
    def resolved_action(self) -> str:
        return self.action or infer_task_action(self.request)

    @property
    def resolved_label(self) -> str:
        return self.label or f"{self.resolved_action} · {self.target}"


@dataclass(frozen=True)
class ProgressSnapshot:
    """Immutable snapshot of the latest progress update for a running task."""

    label: str
    completed: int
    total: Optional[int] = None
    unit: str = "bytes"
    speed: Optional[float] = None
    eta_seconds: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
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
class TaskSnapshot:
    """Immutable point-in-time view of one task managed by :class:`TaskQueue`."""

    id: str
    group_id: Optional[str]
    target: str
    action: str
    label: str
    state: JobState
    stage: str = "queued"
    detail: str = ""
    progress: Optional[ProgressSnapshot] = None
    artifacts: tuple[Artifact, ...] = ()
    warnings: tuple[WarningInfo, ...] = ()
    error: Optional[ErrorInfo] = None

    @property
    def is_terminal(self) -> bool:
        return self.state not in {JobState.QUEUED, JobState.RUNNING}

    @property
    def ok(self) -> bool:
        return self.state in {JobState.SUCCEEDED, JobState.SKIPPED}

    def to_result(self) -> TaskResult:
        """Convert a terminal snapshot into its corresponding SDK :class:`TaskResult`."""
        status = TaskStatus(self.state.value) if self.is_terminal else TaskStatus.FAILED
        return TaskResult(
            target=self.target,
            status=status,
            artifacts=self.artifacts,
            warnings=self.warnings,
            error=self.error,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "group_id": self.group_id,
            "target": self.target,
            "action": self.action,
            "label": self.label,
            "status": self.state.value,
            "stage": self.stage,
            "detail": self.detail,
            "progress": self.progress.to_dict() if self.progress is not None else None,
            "artifacts": [item.to_dict() for item in self.artifacts],
            "warnings": [item.to_dict() for item in self.warnings],
            "error": self.error.to_dict() if self.error is not None else None,
        }


@dataclass(frozen=True)
class QueueSnapshot:
    """Immutable point-in-time snapshot of running, queued, and recent finished tasks."""

    max_workers: int
    running: tuple[TaskSnapshot, ...] = ()
    queued: tuple[TaskSnapshot, ...] = ()
    history: tuple[TaskSnapshot, ...] = ()

    @property
    def active_count(self) -> int:
        return len(self.running)

    @property
    def queued_count(self) -> int:
        return len(self.queued)

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_workers": self.max_workers,
            "running": [item.to_dict() for item in self.running],
            "queued": [item.to_dict() for item in self.queued],
            "history": [item.to_dict() for item in self.history],
        }


QueueEventKind = Literal[
    "task_queued",
    "task_started",
    "task_updated",
    "task_finished",
    "queue_changed",
]


@dataclass(frozen=True)
class QueueEvent:
    """Lifecycle or SDK progress event emitted by :class:`TaskQueue`."""

    kind: QueueEventKind
    task: Optional[TaskSnapshot] = None
    sdk_event: Optional[Event] = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"event": self.kind}
        if self.task is not None:
            payload["task"] = self.task.to_dict()
        if self.sdk_event is not None:
            payload["sdk_event"] = self.sdk_event.to_dict()
        return payload


QueueListener = Callable[[QueueEvent], None]


@dataclass
class _Job:
    id: str
    group_id: Optional[str]
    spec: TaskSpec
    action: str
    label: str
    cancel: CancelToken = field(default_factory=CancelToken)
    state: JobState = JobState.QUEUED
    stage: str = "queued"
    detail: str = ""
    progress: Optional[ProgressSnapshot] = None
    artifacts: list[Artifact] = field(default_factory=list)
    warnings: list[WarningInfo] = field(default_factory=list)
    error: Optional[ErrorInfo] = None

    def snapshot(self) -> TaskSnapshot:
        return TaskSnapshot(
            id=self.id,
            group_id=self.group_id,
            target=self.spec.target,
            action=self.action,
            label=self.label,
            state=self.state,
            stage=self.stage,
            detail=self.detail,
            progress=self.progress,
            artifacts=tuple(self.artifacts),
            warnings=tuple(self.warnings),
            error=self.error,
        )


@dataclass(frozen=True)
class _PopOutcome:
    """Structured result of popping the next unit of work on a worker thread."""

    job: Optional[_Job] = None
    pre_cancelled: bool = False
    generation: int = 0
    executor: Optional[TaskExecutor] = None


class TaskQueue:
    """Thread-safe FIFO / bounded-concurrency scheduler unifying single and batch execution."""

    def __init__(
        self,
        executor_factory: ExecutorFactory,
        *,
        max_workers: int = 1,
        max_history: int = 64,
        max_queued: int = DEFAULT_MAX_QUEUED,
    ) -> None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if type(max_history) is not int or max_history < 0:
            raise ValueError("max_history must be a non-negative integer")
        if type(max_queued) is not int or max_queued < 1:
            raise ValueError("max_queued must be a positive integer")

        self._executor_factory = executor_factory
        self._max_workers = max_workers
        self._max_history = max_history
        self._max_queued = max_queued

        self._cond = threading.Condition()
        self._pending: deque[_Job] = deque()
        self._running: dict[str, _Job] = {}
        self._history: deque[TaskSnapshot] = deque(maxlen=max_history)
        self._listeners: list[QueueListener] = []
        self._event_outbox: deque[QueueEvent] = deque()
        self._draining = False
        self._workers: list[threading.Thread] = []
        self._shutdown = False
        self._executor_generation = 0

    def __enter__(self) -> TaskQueue:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        self.shutdown(wait=True, timeout=5.0)

    @property
    def max_workers(self) -> int:
        return self._max_workers

    @property
    def max_queued(self) -> int:
        return self._max_queued

    def subscribe(self, listener: QueueListener) -> None:
        with self._cond:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: QueueListener) -> None:
        with self._cond:
            self._listeners = [item for item in self._listeners if item is not listener]

    def _enqueue_event_locked(self, event: QueueEvent) -> None:
        """Append *event* under ``self._cond`` to preserve strict causal state-transition order."""
        self._event_outbox.append(event)

    def _drain_events(self) -> None:
        """Serialize listener delivery outside ``self._cond`` (deadlock-free, re-entrant safe)."""
        with self._cond:
            if self._draining:
                return
            self._draining = True
        try:
            while True:
                with self._cond:
                    if not self._event_outbox:
                        self._draining = False
                        self._cond.notify_all()
                        return
                    event = self._event_outbox.popleft()
                    listeners = list(self._listeners)
                for listener in listeners:
                    with contextlib.suppress(Exception):
                        listener(event)
        except BaseException:
            with self._cond:
                self._draining = False
                self._cond.notify_all()
            raise

    def _ensure_workers_locked(self) -> None:
        self._workers = [w for w in self._workers if w.is_alive()]
        needed = min(self._max_workers, len(self._pending) + len(self._running))
        while len(self._workers) < needed:
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"bili-dl-queue-{len(self._workers) + 1}",
                daemon=True,
            )
            self._workers.append(worker)
            worker.start()

    def _finalize_job_locked(
        self,
        job: _Job,
        state: JobState,
        *,
        error: Optional[ErrorInfo] = None,
        artifacts: Optional[list[Artifact]] = None,
        warnings: Optional[list[WarningInfo]] = None,
    ) -> TaskSnapshot:
        job.state = state
        job.stage = "done"
        job.error = error
        if artifacts is not None:
            job.artifacts = artifacts
        if warnings is not None:
            job.warnings = warnings
        snap = job.snapshot()
        self._running.pop(job.id, None)
        if self._max_history > 0:
            self._history.appendleft(snap)
        self._enqueue_event_locked(QueueEvent(kind="task_finished", task=snap))
        self._cond.notify_all()
        return snap

    def submit(self, spec: TaskSpec, *, group_id: Optional[str] = None) -> TaskSnapshot:
        """Enqueue a single :class:`TaskSpec` and return its initial snapshot."""
        return self.submit_many((spec,), group_id=group_id)[0]

    def submit_many(
        self,
        specs: Sequence[TaskSpec],
        *,
        group_id: Optional[str] = None,
    ) -> tuple[TaskSnapshot, ...]:
        """Enqueue one or more :class:`TaskSpec` items in FIFO order."""
        if not specs:
            return ()

        effective_group = (
            group_id
            if group_id is not None
            else (uuid.uuid4().hex[:10] if len(specs) > 1 else None)
        )
        created: list[TaskSnapshot] = []
        with self._cond:
            if self._shutdown:
                raise RuntimeError("TaskQueue has been shut down")
            if len(self._pending) + len(specs) > self._max_queued:
                raise UsageError(
                    f"待执行队列已达上限（最多 {self._max_queued} 项），请等待完成或取消部分任务"
                )
            for spec in specs:
                job = _Job(
                    id=uuid.uuid4().hex[:10],
                    group_id=effective_group,
                    spec=spec,
                    action=spec.resolved_action,
                    label=spec.resolved_label,
                )
                self._pending.append(job)
                snap = job.snapshot()
                created.append(snap)
                self._enqueue_event_locked(QueueEvent(kind="task_queued", task=snap))
            self._ensure_workers_locked()
            self._cond.notify_all()

        self._drain_events()
        return tuple(created)

    def snapshot(self) -> QueueSnapshot:
        with self._cond:
            return QueueSnapshot(
                max_workers=self._max_workers,
                running=tuple(job.snapshot() for job in self._running.values()),
                queued=tuple(job.snapshot() for job in self._pending),
                history=tuple(self._history),
            )

    def invalidate_executors(self) -> None:
        """Signal workers to recreate executors before the next task (e.g. after auth/config edit)."""
        with self._cond:
            self._executor_generation += 1

    def cancel(self, task_id: str) -> bool:
        """Cancel a queued or running task by ``task_id``."""
        return self._cancel_matching(lambda job: job.id == task_id) > 0

    def cancel_group(self, group_id: str) -> int:
        """Cancel all queued and running tasks belonging to *group_id*."""
        return self._cancel_matching(lambda job: job.group_id == group_id)

    def cancel_all(self) -> int:
        """Cancel every running and queued task in the queue."""
        return self._cancel_matching(lambda _job: True)

    def _cancel_matching(self, predicate: Callable[[_Job], bool]) -> int:
        cancelled_tokens: list[CancelToken] = []
        finished_snaps: list[TaskSnapshot] = []
        cancelled_info = CancelledError().to_info()

        with self._cond:
            for job in self._running.values():
                if predicate(job):
                    cancelled_tokens.append(job.cancel)
            remaining: deque[_Job] = deque()
            for job in self._pending:
                if predicate(job):
                    job.cancel.cancel()
                    finished_snaps.append(
                        self._finalize_job_locked(job, JobState.CANCELLED, error=cancelled_info)
                    )
                else:
                    remaining.append(job)
            self._pending = remaining

        for token in cancelled_tokens:
            token.cancel()
        if finished_snaps:
            self._drain_events()
        return len(cancelled_tokens) + len(finished_snaps)

    def clear_history(self) -> None:
        with self._cond:
            self._history.clear()
            self._enqueue_event_locked(QueueEvent(kind="queue_changed"))
        self._drain_events()

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        """Block until no tasks are queued/running and all events have drained."""
        with self._cond:
            return self._cond.wait_for(
                lambda: (
                    not self._pending
                    and not self._running
                    and not self._event_outbox
                    and not self._draining
                ),
                timeout=timeout,
            )

    def shutdown(self, *, wait: bool = False, timeout: Optional[float] = None) -> None:
        """Cancel active/queued work and signal all worker threads to terminate."""
        self.cancel_all()
        with self._cond:
            self._shutdown = True
            workers = list(self._workers)
            self._cond.notify_all()
        if wait:
            current = threading.current_thread()
            for worker in workers:
                if worker is not current and worker.is_alive():
                    worker.join(timeout=timeout)

    def _apply_sdk_event(self, job: _Job, event: Event) -> tuple[Event, Optional[TaskSnapshot]]:
        bound = replace(event, task_id=job.id)
        with self._cond:
            if job.id not in self._running:
                return bound, None
            if isinstance(bound, StageEvent):
                job.stage, job.detail = bound.stage, bound.detail
            elif isinstance(bound, ProgressEvent):
                job.progress = ProgressSnapshot(
                    label=bound.label,
                    completed=bound.completed,
                    total=bound.total,
                    unit=bound.unit,
                    speed=bound.speed,
                    eta_seconds=bound.eta_seconds,
                )
            elif isinstance(bound, WarningEvent):
                if len(job.warnings) < _MAX_JOB_WARNINGS:
                    job.warnings.append(WarningInfo(code=bound.code, message=bound.message))
            elif isinstance(bound, ArtifactEvent):
                job.artifacts.append(bound.artifact)
            snap = job.snapshot()
            self._enqueue_event_locked(QueueEvent(kind="task_updated", task=snap, sdk_event=bound))
            return bound, snap

    def _short_circuit_group_auth_error(self, group_id: Optional[str], error: ErrorInfo) -> bool:
        if group_id is None or error.code not in _AUTH_SHORT_CIRCUIT_CODES:
            return False
        short_circuited = False
        with self._cond:
            remaining: deque[_Job] = deque()
            for pending in self._pending:
                if pending.group_id == group_id:
                    self._finalize_job_locked(pending, JobState.FAILED, error=error)
                    short_circuited = True
                else:
                    remaining.append(pending)
            self._pending = remaining
        return short_circuited

    def _execute_job(self, executor: TaskExecutor, job: _Job) -> TaskSnapshot:
        def on_event(event: Event) -> None:
            _, snap = self._apply_sdk_event(job, event)
            if snap is not None:
                self._drain_events()

        artifacts: Optional[list[Artifact]] = None
        warnings: Optional[list[WarningInfo]] = None
        try:
            res = executor.run(
                job.spec.target, job.spec.request, on_event=on_event, cancel=job.cancel
            )
            state, error = JobState(res.status.value), res.error
            artifacts, warnings = list(res.artifacts), list(res.warnings)
        except CancelledError as exc:
            state, error = JobState.CANCELLED, exc.to_info()
        except BiliError as exc:
            state, error = JobState.FAILED, exc.to_info()
        except Exception:
            state = JobState.FAILED
            error = ErrorInfo(code=ErrorCode.INTERNAL_ERROR, message="任务执行出现未预期异常")

        with self._cond:
            return self._finalize_job_locked(
                job, state, error=error, artifacts=artifacts, warnings=warnings
            )

    @staticmethod
    def _close_executor(executor: Optional[TaskExecutor]) -> None:
        if executor is not None:
            with contextlib.suppress(Exception):
                executor.close()

    def _pop_next_job(self, executor: Optional[TaskExecutor]) -> _PopOutcome:
        with self._cond:
            while not self._pending and not self._shutdown:
                if executor is not None:
                    to_close, executor = executor, None
                    self._cond.release()
                    try:
                        self._close_executor(to_close)
                    finally:
                        self._cond.acquire()
                    continue
                self._cond.wait()

            if self._shutdown and not self._pending:
                return _PopOutcome(executor=executor)

            job = self._pending.popleft()
            gen = self._executor_generation
            if self._shutdown or job.cancel.is_cancelled:
                self._finalize_job_locked(job, JobState.CANCELLED, error=CancelledError().to_info())
                return _PopOutcome(
                    pre_cancelled=True,
                    generation=gen,
                    executor=executor,
                )

            job.state, job.stage = JobState.RUNNING, "starting"
            self._running[job.id] = job
            self._enqueue_event_locked(QueueEvent(kind="task_started", task=job.snapshot()))
            return _PopOutcome(
                job=job,
                generation=gen,
                executor=executor,
            )

    def _worker_loop(self) -> None:
        executor: Optional[TaskExecutor] = None
        executor_gen = -1
        try:
            while True:
                popped = self._pop_next_job(executor)
                executor = popped.executor
                if popped.pre_cancelled:
                    self._drain_events()
                    continue
                if popped.job is None:
                    break
                job, gen = popped.job, popped.generation

                self._drain_events()

                if executor is None or executor_gen != gen:
                    self._close_executor(executor)
                    try:
                        executor, executor_gen = self._executor_factory(), gen
                    except Exception:
                        executor = None
                        with self._cond:
                            self._finalize_job_locked(
                                job,
                                JobState.FAILED,
                                error=ErrorInfo(
                                    code=ErrorCode.INTERNAL_ERROR, message="无法初始化任务执行器"
                                ),
                            )
                        self._drain_events()
                        continue

                finished = self._execute_job(executor, job)
                self._drain_events()
                if finished.error is not None and self._short_circuit_group_auth_error(
                    finished.group_id, finished.error
                ):
                    self._drain_events()
        finally:
            self._close_executor(executor)
