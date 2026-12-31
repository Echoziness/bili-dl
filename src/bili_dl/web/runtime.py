"""Thin Web runtime adapter over Core TaskQueue, QR login slot, and SSE event bus."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import threading
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..auth.qr import QrSession
from ..client import BiliClient
from ..content.digest import VideoDigest
from ..content.search import SearchResult
from ..core.errors import BiliError, CancelledError, QrExpiredError
from ..core.events import ArtifactEvent, CancelToken
from ..core.models import DigestRequest, SearchType
from ..core.queue import QueueEvent, TaskQueue, TaskSpec

ClientFactory = Callable[[], BiliClient]
_SSE_QUEUE_SIZE = 128


def render_qr_svg_data_uri(url: str) -> str:
    """Render *url* into a crisp vector SVG data URI using the bundled ``qrcode`` package."""
    import qrcode
    import qrcode.image.svg

    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=8, border=2)
    code.add_data(url)
    code.make(fit=True)
    buf = io.BytesIO()
    code.make_image(image_factory=qrcode.image.svg.SvgPathImage).save(buf)
    return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


@dataclass(frozen=True)
class CachedDigest:
    cache_id: str
    target: str
    digest: VideoDigest
    request: DigestRequest


@dataclass(frozen=True)
class CachedSearch:
    cache_id: str
    result: SearchResult


class EventBus:
    """Thread-safe fan-out bus bridging sync worker threads to async Starlette SSE streams."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[Optional[tuple[str, dict[str, Any]]]]]
        ] = set()

    def subscribe(self) -> asyncio.Queue[Optional[tuple[str, dict[str, Any]]]]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]] = asyncio.Queue(
            maxsize=_SSE_QUEUE_SIZE
        )
        with self._lock:
            self._subs.add((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]]) -> None:
        with self._lock:
            self._subs = {(loop, sub) for loop, sub in self._subs if sub is not q}

    @staticmethod
    def _push(
        q: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]],
        item: Optional[tuple[str, dict[str, Any]]],
    ) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(item)

    def _deliver(
        self,
        targets: Sequence[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[Optional[tuple[str, dict[str, Any]]]]]
        ],
        item: Optional[tuple[str, dict[str, Any]]],
    ) -> None:
        dead: list[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[Optional[tuple[str, dict[str, Any]]]]]
        ] = []
        for entry in targets:
            loop, q = entry
            if loop.is_closed():
                dead.append(entry)
                continue
            try:
                loop.call_soon_threadsafe(self._push, q, item)
            except RuntimeError:
                dead.append(entry)
        if dead:
            with self._lock:
                self._subs.difference_update(dead)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs)
        self._deliver(targets, (event_type, data))

    def close_all(self) -> None:
        with self._lock:
            targets = list(self._subs)
            self._subs.clear()
        self._deliver(targets, None)


class WebRuntime:
    """Thin Web facade wiring Core ``TaskQueue``, preview caches, QR login slot, and SSE bus."""

    def __init__(self, client_factory: ClientFactory, *, max_workers: int = 1) -> None:
        self._client_factory = client_factory
        self.bus = EventBus()
        self._lock = threading.Lock()
        self._qr_state: dict[str, Any] = {"status": "idle"}
        self._qr_cancel: Optional[CancelToken] = None
        self._digest_cache: Optional[CachedDigest] = None
        self._search_cache: deque[CachedSearch] = deque(maxlen=4)
        self._recorded_artifacts: deque[Path] = deque(maxlen=512)
        self.queue = TaskQueue(client_factory, max_workers=max_workers)
        self.queue.subscribe(self._on_queue_event)

    def _on_queue_event(self, event: QueueEvent) -> None:
        if event.kind == "task_queued" and event.task is not None:
            self.bus.publish("task_queued", event.task.to_dict())
            return
        if event.kind == "task_started" and event.task is not None:
            self.bus.publish("task_started", event.task.to_dict())
            return
        if event.kind == "task_updated" and event.sdk_event is not None:
            if isinstance(event.sdk_event, ArtifactEvent):
                self.record_artifact_paths((event.sdk_event.artifact.path,))
            self.bus.publish("sdk_event", event.sdk_event.to_dict())
            return
        if event.kind == "task_finished" and event.task is not None:
            self.record_artifact_paths(art.path for art in event.task.artifacts)
            self.bus.publish("task_finished", event.task.to_dict())
            return
        if event.kind == "queue_changed":
            self.bus.publish("queue_changed", self.queue.snapshot().to_dict())

    def record_artifact_paths(self, paths: Iterable[str | Path]) -> None:
        resolved: list[Path] = []
        for raw in paths:
            try:
                resolved.append(Path(raw).resolve())
            except OSError:
                continue
        if not resolved:
            return
        with self._lock:
            for item in resolved:
                self._recorded_artifacts.append(item)

    def is_recorded_artifact(self, path: Path) -> bool:
        try:
            target = path.resolve()
        except OSError:
            return False
        with self._lock:
            return any(recorded == target for recorded in self._recorded_artifacts)

    def open_client(self) -> BiliClient:
        return self._client_factory()

    def invalidate_sessions(self) -> None:
        self.queue.invalidate_executors()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            qr = dict(self._qr_state)
        return {
            "queue": self.queue.snapshot().to_dict(),
            "qr": qr,
        }

    def get_cached_digest(self, cache_id: str) -> Optional[CachedDigest]:
        with self._lock:
            return (
                self._digest_cache
                if self._digest_cache and self._digest_cache.cache_id == cache_id
                else None
            )

    def get_cached_search(self, cache_id: str) -> Optional[CachedSearch]:
        with self._lock:
            for item in reversed(self._search_cache):
                if item.cache_id == cache_id:
                    return item
            return None

    def store_digest_preview(
        self, target: str, digest: VideoDigest, request: DigestRequest
    ) -> dict[str, Any]:
        content = digest.format(request.output_format)
        cache = CachedDigest(uuid.uuid4().hex[:12], target, digest, request)
        with self._lock:
            self._digest_cache = cache
        payload = digest.payload
        subs = payload.get("subtitles")
        tracks = subs.get("tracks") if isinstance(subs, dict) else []
        cmts = payload.get("comments")
        cmts_dict = cmts if isinstance(cmts, dict) else {}
        return {
            "cache_id": cache.cache_id,
            "format": request.output_format.value,
            "content": content,
            "char_count": len(content),
            "subtitle_tracks": len(tracks) if isinstance(tracks, list) else 0,
            "comments_fetched": cmts_dict.get("fetched", 0),
            "warnings": [w.to_dict() for w in digest.warnings],
        }

    def store_search_preview(self, result: SearchResult) -> dict[str, Any]:
        cache = CachedSearch(uuid.uuid4().hex[:12], result)
        with self._lock:
            self._search_cache.append(cache)
        payload = result.to_dict()
        manifest: Optional[str] = None
        if result.result_kind == SearchType.VIDEO:
            manifest = result.to_manifest(
                note=result.warnings[0].message if result.warnings else None
            )
        return {
            "cache_id": cache.cache_id,
            **payload,
            "manifest": manifest,
        }

    def submit_tasks(
        self, specs: Sequence[TaskSpec]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        snaps = self.queue.submit_many(specs)
        return [item.to_dict() for item in snaps], self.queue.snapshot().to_dict()

    def cancel_tasks(
        self,
        *,
        task_id: Optional[str] = None,
        group_id: Optional[str] = None,
        cancel_all: bool = False,
    ) -> dict[str, Any]:
        if task_id:
            ok = self.queue.cancel(task_id)
            return {"cancelled": ok, "count": 1 if ok else 0}
        if group_id:
            count = self.queue.cancel_group(group_id)
            return {"cancelled": count > 0, "count": count}
        if cancel_all:
            count = self.queue.cancel_all()
            return {"cancelled": count > 0, "count": count}
        snap = self.queue.snapshot()
        count = sum(1 for item in snap.running if self.queue.cancel(item.id))
        return {"cancelled": count > 0, "count": count}

    def clear_history(self) -> dict[str, Any]:
        self.queue.clear_history()
        return self.queue.snapshot().to_dict()

    def start_qr_login(self) -> dict[str, Any]:
        self.cancel_qr_login()
        cancel = CancelToken()
        attempt_id = uuid.uuid4().hex[:8]
        initial = {
            "attempt_id": attempt_id,
            "status": "generating",
            "message": "正在生成登录二维码…",
        }
        with self._lock:
            self._qr_cancel = cancel
            self._qr_state = dict(initial)
        self.bus.publish("qr_state", dict(initial))
        threading.Thread(target=self._run_qr, args=(attempt_id, cancel), daemon=True).start()
        return dict(initial)

    def _set_qr(self, attempt_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            if self._qr_state.get("attempt_id") != attempt_id:
                return
            self._qr_state = dict(payload)
        self.bus.publish("qr_state", dict(payload))

    def _run_qr(self, attempt_id: str, cancel: CancelToken) -> None:
        def on_session(session: QrSession) -> None:
            self._set_qr(
                attempt_id,
                {
                    "attempt_id": attempt_id,
                    "status": "ready",
                    "qr_svg": render_qr_svg_data_uri(session.url),
                    "message": "请使用哔哩哔哩手机客户端扫描二维码",
                },
            )

        def on_scanned() -> None:
            with self._lock:
                svg = self._qr_state.get("qr_svg")
            self._set_qr(
                attempt_id,
                {
                    "attempt_id": attempt_id,
                    "status": "scanned",
                    "qr_svg": svg,
                    "message": "已扫码，请在手机上确认登录",
                },
            )

        try:
            with self._client_factory() as client:
                res = client.login_qr(on_session=on_session, on_scanned=on_scanned, cancel=cancel)
            self.invalidate_sessions()
            self._set_qr(
                attempt_id,
                {
                    "attempt_id": attempt_id,
                    "status": "succeeded",
                    "login": res.to_dict(),
                    "message": f"已登录：{res.uname}",
                },
            )
        except CancelledError:
            self._set_qr(
                attempt_id,
                {"attempt_id": attempt_id, "status": "cancelled", "message": "登录已取消"},
            )
        except (QrExpiredError, BiliError) as exc:
            status = "expired" if isinstance(exc, QrExpiredError) else "failed"
            self._set_qr(
                attempt_id, {"attempt_id": attempt_id, "status": status, "message": exc.message}
            )
        except Exception:
            self._set_qr(
                attempt_id,
                {"attempt_id": attempt_id, "status": "failed", "message": "扫码登录发生异常"},
            )

    def cancel_qr_login(self) -> bool:
        with self._lock:
            cancel = self._qr_cancel
            self._qr_cancel = None
        if cancel is None:
            return False
        cancel.cancel()
        return True

    def reset_qr_state(self) -> None:
        """Cancel any active QR attempt and reset shared QR state to ``idle``."""
        with self._lock:
            cancel = self._qr_cancel
            self._qr_cancel = None
            self._qr_state = {"status": "idle"}
        if cancel is not None:
            cancel.cancel()
        self.invalidate_sessions()
        self.bus.publish("qr_state", {"status": "idle"})

    def shutdown(self) -> None:
        self.queue.unsubscribe(self._on_queue_event)
        self.queue.shutdown()
        self.cancel_qr_login()
        self.bus.close_all()
