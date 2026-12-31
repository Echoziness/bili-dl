"""Unit and concurrency tests for Core TaskQueue and BiliClient concurrent batch execution."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

import httpx
import pytest

from bili_dl import (
    AppConfig,
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BiliClient,
    CancelToken,
    CoverRequest,
    Credential,
    ErrorCode,
    ErrorInfo,
    Event,
    EventSink,
    JobState,
    ProgressEvent,
    QueueEvent,
    StageEvent,
    TaskQueue,
    TaskRequest,
    TaskResult,
    TaskSpec,
    TaskStatus,
    UsageError,
    WarningEvent,
)


def _cover_req(tmp_path: Path) -> CoverRequest:
    return CoverRequest(output_dir=tmp_path)


def test_task_queue_fifo_order_executor_reuse_idle_close_and_invalidation(tmp_path: Path) -> None:
    created = 0
    closed = 0
    executed: list[tuple[int, str]] = []

    class FakeExecutor:
        def __init__(self, instance_id: int) -> None:
            self.instance_id = instance_id

        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            executed.append((self.instance_id, target))
            art = Artifact(ArtifactKind.COVER, tmp_path / f"{target}.jpg")
            if on_event is not None:
                on_event(StageEvent("orig", "downloading", target))
                on_event(ProgressEvent("orig", "cover", 50, 100, speed=1024.0))
                on_event(WarningEvent("orig", "note", "minor"))
                on_event(ArtifactEvent("orig", art))
            return TaskResult(target, TaskStatus.SUCCEEDED, artifacts=(art,))

        def close(self) -> None:
            nonlocal closed
            closed += 1

    def factory() -> FakeExecutor:
        nonlocal created
        created += 1
        return FakeExecutor(created)

    events: list[QueueEvent] = []
    queue = TaskQueue(factory, max_workers=1)
    queue.subscribe(events.append)
    # Zero eager worker creation or client instantiation before first submit.
    assert created == 0

    try:
        req = _cover_req(tmp_path)
        snaps = queue.submit_many(
            [
                TaskSpec("BV1", req),
                TaskSpec("BV2", req),
                TaskSpec("BV3", req),
            ]
        )
        assert len(snaps) == 3
        assert snaps[0].group_id is not None
        assert snaps[0].group_id == snaps[1].group_id == snaps[2].group_id
        assert queue.wait_idle(timeout=3.0)

        # Single worker reuses one executor across the burst and closes it when idle.
        assert executed == [(1, "BV1"), (1, "BV2"), (1, "BV3")]
        assert created == 1
        deadline = time.monotonic() + 2.0
        while closed < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert closed == 1

        # Next burst after invalidation opens a fresh executor.
        queue.invalidate_executors()
        single = queue.submit(TaskSpec("BV4", req))
        assert single.group_id is None
        assert queue.wait_idle(timeout=3.0)
        assert executed[-1] == (2, "BV4")

        # Every forwarded SDK event carries the owning queue task_id rather than "orig".
        task_ids = {s.id for s in snaps} | {single.id}
        sdk_events = [e.sdk_event for e in events if e.sdk_event is not None]
        assert sdk_events and all(ev.task_id in task_ids for ev in sdk_events)

        history = queue.snapshot().history
        assert len(history) == 4
        assert history[0].target == "BV4" and history[0].ok
    finally:
        queue.shutdown(wait=True, timeout=2.0)


def test_task_queue_selective_cancel_group_cancel_and_clear_history(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    ran: list[str] = []

    class BlockingExecutor:
        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            ran.append(target)
            if target == "BV1":
                started.set()
                while not release.is_set():
                    if cancel is not None and cancel.is_cancelled:
                        return TaskResult(
                            target,
                            TaskStatus.CANCELLED,
                            error=ErrorInfo(ErrorCode.CANCELLED, "操作已取消"),
                        )
                    time.sleep(0.01)
            return TaskResult(target, TaskStatus.SUCCEEDED)

        def close(self) -> None:
            return None

    queue = TaskQueue(BlockingExecutor, max_workers=1)
    req = _cover_req(tmp_path)
    try:
        s1 = queue.submit(TaskSpec("BV1", req))
        assert started.wait(timeout=2.0)
        s2 = queue.submit(TaskSpec("BV2", req))
        grp = queue.submit_many([TaskSpec("BV3", req), TaskSpec("BV4", req)], group_id="g-1")

        # Cancel only queued s2 and group g-1 without interrupting running s1.
        assert queue.cancel(s2.id) is True
        assert queue.cancel_group("g-1") == 2
        assert len(grp) == 2

        snap = queue.snapshot()
        assert [item.id for item in snap.running] == [s1.id]
        assert snap.queued == ()

        # Now cancel running s1.
        assert queue.cancel(s1.id) is True
        assert queue.wait_idle(timeout=3.0)
        assert ran == ["BV1"]

        hist = {item.id: item.state for item in queue.snapshot().history}
        assert hist[s1.id] == JobState.CANCELLED
        assert hist[s2.id] == JobState.CANCELLED
        assert hist[grp[0].id] == JobState.CANCELLED
        assert hist[grp[1].id] == JobState.CANCELLED

        queue.clear_history()
        assert queue.snapshot().history == ()
    finally:
        release.set()
        queue.shutdown(wait=True, timeout=2.0)


def test_task_queue_auth_error_short_circuits_remaining_group_items(tmp_path: Path) -> None:
    calls: list[str] = []

    class AuthFailingExecutor:
        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            calls.append(target)
            return TaskResult(
                target,
                TaskStatus.FAILED,
                error=ErrorInfo(ErrorCode.AUTH_NOT_LOGGED_IN, "尚未登录"),
            )

        def close(self) -> None:
            return None

    queue = TaskQueue(AuthFailingExecutor, max_workers=1)
    req = _cover_req(tmp_path)
    try:
        snaps = queue.submit_many([TaskSpec(f"BV{i}", req) for i in range(5)])
        assert queue.wait_idle(timeout=3.0)
        # Only the first item hits the executor; the remaining 4 are short-circuited immediately.
        assert calls == ["BV0"]
        hist = {item.id: item for item in queue.snapshot().history}
        assert len(hist) == 5
        for item in snaps:
            assert hist[item.id].state == JobState.FAILED
            assert hist[item.id].error is not None
            assert hist[item.id].error.code == ErrorCode.AUTH_NOT_LOGGED_IN
    finally:
        queue.shutdown(wait=True, timeout=2.0)


def test_task_queue_concurrent_max_workers_and_event_task_id_isolation(tmp_path: Path) -> None:
    barrier = threading.Barrier(3, timeout=3.0)
    seen_events: dict[str, list[Event]] = {}
    events_lock = threading.Lock()

    class ConcurrentExecutor:
        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            if on_event is not None:
                on_event(StageEvent("raw", "downloading", target))
            # All 3 tasks must reach the barrier concurrently; a serial queue would time out.
            barrier.wait()
            if on_event is not None:
                on_event(ProgressEvent("raw", target, 100, 100))
            return TaskResult(target, TaskStatus.SUCCEEDED)

        def close(self) -> None:
            return None

    def capture(ev: QueueEvent) -> None:
        if ev.sdk_event is not None:
            with events_lock:
                seen_events.setdefault(ev.sdk_event.task_id, []).append(ev.sdk_event)

    with pytest.raises(ValueError):
        TaskQueue(ConcurrentExecutor, max_workers=0)

    queue = TaskQueue(ConcurrentExecutor, max_workers=3)
    queue.subscribe(capture)
    req = _cover_req(tmp_path)
    try:
        snaps = queue.submit_many(
            [TaskSpec("BV-A", req), TaskSpec("BV-B", req), TaskSpec("BV-C", req)]
        )
        assert queue.wait_idle(timeout=5.0)
        # Each task received its own isolated task_id events with zero cross-talk.
        for snap in snaps:
            evs = seen_events[snap.id]
            stages = [e for e in evs if isinstance(e, StageEvent)]
            progs = [e for e in evs if isinstance(e, ProgressEvent)]
            assert [e.detail for e in stages] == [snap.target]
            assert [e.label for e in progs] == [snap.target]
    finally:
        queue.shutdown(wait=True, timeout=2.0)


def test_bili_client_run_batch_concurrent_preserves_order_and_create_queue(tmp_path: Path) -> None:
    barrier = threading.Barrier(3, timeout=3.0)
    cover_bytes = b"\xff\xd8\xff\xe0" + b"JPEG" * 32
    bvids = ["BV1ra411d7xU", "BV1Got26ZE5K", "BV1xx411c7mD"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "uname": "u"}})
        if request.url.path == "/x/web-interface/view":
            bvid = request.url.params["bvid"]
            barrier.wait()
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": bvids.index(bvid) + 1,
                        "bvid": bvid,
                        "title": f"title_{bvid}",
                        "owner": {"name": "UP"},
                        "pic": f"https://i0.hdslb.com/{bvid}.jpg",
                        "pages": [{"page": 1, "cid": 100 + bvids.index(bvid), "part": "P1"}],
                    },
                },
            )
        if request.url.host == "i0.hdslb.com":
            return httpx.Response(200, content=cover_bytes, headers={"Content-Type": "image/jpeg"})
        return httpx.Response(404)

    cred = Credential(sessdata="s", bili_jct="c")
    with BiliClient(
        config=AppConfig(),
        credential=cred,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(ValueError):
            client.run_batch(bvids, client.defaults.cover(output_dir=tmp_path), max_workers=0)

        seen_task_ids: set[str] = set()
        batch = client.run_batch(
            bvids,
            client.defaults.cover(output_dir=tmp_path),
            max_workers=3,
            on_event=lambda ev: seen_task_ids.add(ev.task_id),
        )
        assert batch.ok and batch.succeeded == 3
        assert [item.target for item in batch.items] == bvids
        assert seen_task_ids == {"batch-1", "batch-2", "batch-3"}

        # create_queue() inherits config/session_store/transport cleanly and works as context manager.
        barrier.reset()
        with client.create_queue(max_workers=3, max_queued=3) as q:
            with pytest.raises(UsageError) as exc_info:
                q.submit_many(
                    [
                        TaskSpec(bvid, client.defaults.cover(output_dir=tmp_path / "q"))
                        for bvid in (*bvids, bvids[0])
                    ]
                )
            assert exc_info.value.code == ErrorCode.USAGE_ERROR

            q.submit_many(
                [TaskSpec(bvid, client.defaults.cover(output_dir=tmp_path / "q")) for bvid in bvids]
            )
            assert q.wait_idle(timeout=5.0)
            assert len(list((tmp_path / "q").glob("*.jpg"))) == 3
            # Calling shutdown twice is strictly idempotent.
            q.shutdown(wait=True, timeout=2.0)
            q.shutdown(wait=True, timeout=2.0)


def test_task_queue_fault_isolation_listener_safety_history_eviction_and_shutdown_reject(
    tmp_path: Path,
) -> None:
    from bili_dl import BiliError, CancelledError

    factory_attempts = 0

    class FaultyExecutor:
        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            del on_event, cancel
            if target == "BOOM":
                raise RuntimeError("secret_internal_traceback_token")
            if target == "BILI":
                raise BiliError(ErrorCode.NETWORK_ERROR, "网络抖动")
            if target == "CANCEL":
                raise CancelledError()
            return TaskResult(target, TaskStatus.SUCCEEDED)

        def close(self) -> None:
            return None

    def flaky_factory() -> FaultyExecutor:
        nonlocal factory_attempts
        factory_attempts += 1
        if factory_attempts == 1:
            raise RuntimeError("factory boom")
        return FaultyExecutor()

    good_events: list[QueueEvent] = []

    def exploding_listener(_ev: QueueEvent) -> None:
        raise RuntimeError("listener crash")

    queue = TaskQueue(flaky_factory, max_workers=1, max_history=2)
    queue.subscribe(exploding_listener)
    queue.subscribe(good_events.append)
    req = _cover_req(tmp_path)
    try:
        # 1) Factory failure fails task cleanly with INTERNAL_ERROR without killing worker.
        s_factory = queue.submit(TaskSpec("FIRST", req))
        assert queue.wait_idle(timeout=3.0)
        h1 = queue.snapshot().history
        assert len(h1) == 1 and h1[0].id == s_factory.id
        assert h1[0].state == JobState.FAILED
        assert h1[0].error is not None and h1[0].error.code == ErrorCode.INTERNAL_ERROR

        # 2) Uncaught RuntimeError, BiliError, CancelledError, and normal success all recover.
        s_boom = queue.submit(TaskSpec("BOOM", req))
        s_bili = queue.submit(TaskSpec("BILI", req))
        s_cancel = queue.submit(TaskSpec("CANCEL", req))
        s_ok = queue.submit(TaskSpec("OK", req))
        assert queue.wait_idle(timeout=3.0)

        # Good listener received all events despite exploding_listener raising on every emit.
        finished_by_id = {
            ev.task.id: ev.task
            for ev in good_events
            if ev.kind == "task_finished" and ev.task is not None
        }
        assert finished_by_id[s_boom.id].state == JobState.FAILED
        assert finished_by_id[s_boom.id].error is not None
        assert finished_by_id[s_boom.id].error.code == ErrorCode.INTERNAL_ERROR
        assert "secret_internal_traceback_token" not in finished_by_id[s_boom.id].error.message

        assert finished_by_id[s_bili.id].state == JobState.FAILED
        assert finished_by_id[s_bili.id].error is not None
        assert finished_by_id[s_bili.id].error.code == ErrorCode.NETWORK_ERROR

        assert finished_by_id[s_cancel.id].state == JobState.CANCELLED
        assert finished_by_id[s_ok.id].state == JobState.SUCCEEDED

        # 3) Bounded max_history=2 keeps only the two newest tasks (newest first).
        history = queue.snapshot().history
        assert [item.id for item in history] == [s_ok.id, s_cancel.id]
    finally:
        queue.shutdown(wait=True, timeout=2.0)

    # 4) Submitting after shutdown raises RuntimeError.
    with pytest.raises(RuntimeError):
        queue.submit(TaskSpec("AFTER_SHUTDOWN", req))


def test_task_queue_strict_causal_event_order_and_reentrant_listener(tmp_path: Path) -> None:
    """Lifecycle events must strictly follow queued -> started -> updated -> finished per task."""

    class FastExecutor:
        def run(
            self,
            target: str,
            _request: TaskRequest,
            *,
            on_event: Optional[EventSink] = None,
            cancel: Optional[CancelToken] = None,
        ) -> TaskResult:
            del cancel
            if on_event is not None:
                on_event(StageEvent("raw", "downloading", target))
            return TaskResult(target, TaskStatus.SUCCEEDED)

        def close(self) -> None:
            return None

    per_task: dict[str, list[str]] = {}
    queue_changed_count = 0
    queue = TaskQueue(FastExecutor, max_workers=2)

    def listener(ev: QueueEvent) -> None:
        nonlocal queue_changed_count
        # Re-entrant queue.snapshot() inside a listener must never deadlock.
        _ = queue.snapshot()
        if ev.kind == "queue_changed":
            queue_changed_count += 1
            return
        if ev.task is not None:
            per_task.setdefault(ev.task.id, []).append(ev.kind)
            # Re-entrant clear_history() on terminal event must queue cleanly without deadlock.
            if ev.kind == "task_finished" and ev.task.target == "BV-0":
                queue.clear_history()

    queue.subscribe(listener)
    req = _cover_req(tmp_path)
    try:
        # Both batch submit_many() and individual submit() bursts must emit strict causal order.
        snaps = list(queue.submit_many([TaskSpec(f"BV-{i}", req) for i in range(30)]))
        snaps.extend(queue.submit(TaskSpec(f"BV-single-{i}", req)) for i in range(30))
        assert queue.wait_idle(timeout=5.0)
        for snap in snaps:
            assert per_task.get(snap.id) == [
                "task_queued",
                "task_started",
                "task_updated",
                "task_finished",
            ], f"Out-of-order lifecycle for {snap.target}: {per_task.get(snap.id)}"
        assert queue_changed_count == 1
    finally:
        queue.shutdown(wait=True, timeout=2.0)
