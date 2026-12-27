"""Background task coordinator, QR login slot, and thread-safe SSE event bus."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import threading
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..auth.qr import QrSession
from ..client import BiliClient
from ..content.digest import VideoDigest
from ..content.lists import VideoList, render_batch_manifest
from ..core.errors import BiliError, CancelledError, QrExpiredError
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    Event,
    EventSink,
    ProgressEvent,
    StageEvent,
    WarningEvent,
)
from ..core.models import DigestRequest

ClientFactory = Callable[[], BiliClient]
TaskRunnerFn = Callable[[BiliClient, EventSink, CancelToken], dict[str, Any]]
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
class CachedList:
    cache_id: str
    target: str
    vlist: VideoList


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

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs)
        for loop, q in targets:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._push, q, (event_type, data))

    def close_all(self) -> None:
        with self._lock:
            targets = list(self._subs)
            self._subs.clear()
        for loop, q in targets:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._push, q, None)


class TaskBusyError(RuntimeError):
    """Raised when a task is submitted while another long-running task is active."""


class WebRuntime:
    """Single-worker task slot + isolated QR login slot + SSE hub."""

    def __init__(self, client_factory: ClientFactory) -> None:
        self._client_factory = client_factory
        self.bus = EventBus()
        self._lock = threading.Lock()
        self._active_task: Optional[dict[str, Any]] = None
        self._active_cancel: Optional[CancelToken] = None
        self._qr_state: dict[str, Any] = {"status": "idle"}
        self._qr_cancel: Optional[CancelToken] = None
        self._digest_cache: Optional[CachedDigest] = None
        self._list_cache: Optional[CachedList] = None
        self._recorded_artifacts: deque[Path] = deque(maxlen=512)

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

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_task": dict(self._active_task) if self._active_task else None,
                "qr": dict(self._qr_state),
            }

    def get_cached_digest(self, cache_id: str) -> Optional[CachedDigest]:
        with self._lock:
            return (
                self._digest_cache
                if self._digest_cache and self._digest_cache.cache_id == cache_id
                else None
            )

    def get_cached_list(self, cache_id: str) -> Optional[CachedList]:
        with self._lock:
            return (
                self._list_cache
                if self._list_cache and self._list_cache.cache_id == cache_id
                else None
            )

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

    def store_list_preview(self, target: str, vlist: VideoList) -> dict[str, Any]:
        manifest = render_batch_manifest(vlist)
        cache = CachedList(uuid.uuid4().hex[:12], target, vlist)
        with self._lock:
            self._list_cache = cache
        return {
            "cache_id": cache.cache_id,
            "title": vlist.title,
            "valid_count": vlist.valid_count,
            "invalid_count": vlist.invalid_count,
            "truncated": vlist.truncated,
            "manifest": manifest,
            "warnings": [w.to_dict() for w in vlist.warnings],
        }

    def start_task(self, kind: str, label: str, fn: TaskRunnerFn) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:10]
        cancel = CancelToken()
        record: dict[str, Any] = {
            "id": task_id,
            "kind": kind,
            "label": label,
            "status": "running",
            "stage": "starting",
            "detail": "",
            "progress": None,
            "artifacts": [],
            "warnings": [],
            "error": None,
            "data": None,
        }
        with self._lock:
            if self._active_task is not None and self._active_task["status"] == "running":
                raise TaskBusyError("已有任务正在运行，请等待完成或先取消当前任务。")
            self._active_task = record
            self._active_cancel = cancel

        self.bus.publish("task_started", dict(record))
        threading.Thread(target=self._run_task, args=(task_id, fn, cancel), daemon=True).start()
        return dict(record)

    def _extract_task_outcome(
        self, data: Any
    ) -> tuple[str, Optional[dict[str, Any]], Optional[list[dict[str, Any]]]]:
        if not isinstance(data, dict):
            return "succeeded", None, None
        tr = data.get("task_result")
        if isinstance(tr, dict):
            final_artifacts = tr.get("artifacts") if isinstance(tr.get("artifacts"), list) else None
            if final_artifacts:
                self.record_artifact_paths(
                    art["path"]
                    for art in final_artifacts
                    if isinstance(art, dict) and isinstance(art.get("path"), str)
                )
            err = tr.get("error") if isinstance(tr.get("error"), dict) else None
            return str(tr.get("status", "succeeded")), err, final_artifacts

        br = data.get("batch_result")
        if isinstance(br, dict):
            status = str(br.get("status", "succeeded"))
            raw_items = br.get("items")
            items: list[Any] = raw_items if isinstance(raw_items, list) else []
            self.record_artifact_paths(
                art["path"]
                for item in items
                if isinstance(item, dict) and isinstance(item.get("artifacts"), list)
                for art in item["artifacts"]
                if isinstance(art, dict) and isinstance(art.get("path"), str)
            )
            first_err = (
                next(
                    (
                        item["error"]
                        for item in items
                        if isinstance(item, dict) and isinstance(item.get("error"), dict)
                    ),
                    None,
                )
                if status in {"failed", "partial"}
                else None
            )
            return status, first_err, None
        return "succeeded", None, None

    def _run_task(self, task_id: str, fn: TaskRunnerFn, cancel: CancelToken) -> None:
        def on_event(event: Event) -> None:
            payload = event.to_dict()
            with self._lock:
                if self._active_task is not None and self._active_task["id"] == task_id:
                    if isinstance(event, StageEvent):
                        self._active_task["stage"] = event.stage
                        self._active_task["detail"] = event.detail
                    elif isinstance(event, ProgressEvent):
                        self._active_task["progress"] = payload
                    elif isinstance(event, WarningEvent):
                        self._active_task["warnings"].append(
                            {"code": event.code, "message": event.message}
                        )
                    elif isinstance(event, ArtifactEvent):
                        self._active_task["artifacts"].append(event.artifact.to_dict())
                        with contextlib.suppress(OSError):
                            self._recorded_artifacts.append(event.artifact.path.resolve())
            self.bus.publish("sdk_event", payload)

        status, data, error = "succeeded", None, None
        final_artifacts: Optional[list[dict[str, Any]]] = None
        try:
            with self._client_factory() as client:
                data = fn(client, on_event, cancel)
            status, error, final_artifacts = self._extract_task_outcome(data)
        except CancelledError as exc:
            status, error = "cancelled", exc.to_info().to_dict()
        except BiliError as exc:
            status, error = "failed", exc.to_info().to_dict()
        except Exception:
            status, error = (
                "failed",
                {"code": "INTERNAL_ERROR", "message": "任务执行出现未预期异常"},
            )

        finished: Optional[dict[str, Any]] = None
        with self._lock:
            if self._active_task is not None and self._active_task["id"] == task_id:
                self._active_task["status"] = status
                self._active_task["stage"] = "done"
                self._active_task["error"] = error
                self._active_task["data"] = data
                if final_artifacts is not None:
                    self._active_task["artifacts"] = final_artifacts
                finished = dict(self._active_task)
                self._active_task = None
                self._active_cancel = None
        if finished is not None:
            self.bus.publish("task_finished", finished)

    def cancel_active_task(self) -> bool:
        with self._lock:
            cancel, active = self._active_cancel, self._active_task
        if cancel is None or active is None or active["status"] != "running":
            return False
        cancel.cancel()
        return True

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
        self.bus.publish("qr_state", {"status": "idle"})

    def shutdown(self) -> None:
        self.cancel_active_task()
        self.cancel_qr_login()
        self.bus.close_all()
