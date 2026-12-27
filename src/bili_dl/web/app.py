"""Thin Starlette ASGI application + Uvicorn runner adapting Web requests to BiliClient."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, TypeVar

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__
from ..client import BiliClient
from ..core.config import AppConfig, proxy_display_label, write_config
from ..core.errors import BiliError, ConfigError, ErrorCode
from ..core.events import STAGE_LABELS, CancelToken, EventSink
from ..core.models import (
    DEFAULT_COMMENT_LIMIT,
    DEFAULT_LIST_MAX_ITEMS,
    MAX_LIST_LIMIT,
    CommentDepth,
    CommentSort,
    ConflictPolicy,
    DigestFormat,
    DigestRequest,
    MediaMode,
    QualityPreference,
    TaskRequest,
)
from ..core.paths import default_config_file, expand_path
from ..core.requests import RequestDefaults
from ..targets.lists import classify_input, validate_list_target
from ..targets.resolver import PartSelector, parse_batch_text, validate_video_target
from .runtime import ClientFactory, TaskBusyError, WebRuntime
from .security import (
    MAX_JSON_BODY_BYTES,
    SESSION_COOKIE_NAME,
    SecurityManager,
    is_loopback_host,
    is_unc_path,
)

if TYPE_CHECKING:
    from .desktop import DesktopBridge

_EnumT = TypeVar("_EnumT", bound=StrEnum)
_SSE_KEEPALIVE_SECONDS = 15.0


class _ConfigBox:
    """Thread-safe holder for the active ``AppConfig`` updated by ``/api/preferences``."""

    def __init__(self, initial: AppConfig) -> None:
        self._lock = threading.Lock()
        self._value = initial

    def get(self) -> AppConfig:
        with self._lock:
            return self._value

    def set(self, updated: AppConfig) -> None:
        with self._lock:
            self._value = updated


@dataclass(frozen=True)
class _WebState:
    """Explicit dependencies attached to ``app.state`` so route handlers stay flat & pure."""

    config_box: _ConfigBox
    config_path: Path
    proxy: str
    security: SecurityManager
    runtime: WebRuntime
    index_html: bytes
    desktop: Optional[DesktopBridge] = None
    on_shutdown: Optional[Callable[[], None]] = None

    @property
    def config(self) -> AppConfig:
        return self.config_box.get()


def _ctx(request: Request) -> _WebState:
    ctx: _WebState = request.app.state.ctx
    return ctx


def _err(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status_code=status)


def _opt_str(body: dict[str, Any], key: str) -> Optional[str]:
    val = body.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"参数 {key} 必须是字符串。")
    return val.strip() or None


def _opt_enum(body: dict[str, Any], key: str, cls: type[_EnumT], default: _EnumT) -> _EnumT:
    raw = _opt_str(body, key)
    if raw is None:
        return default
    try:
        return cls(raw)
    except ValueError as exc:
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"参数 {key} 无效。") from exc


def _opt_int(
    body: dict[str, Any],
    key: str,
    *,
    default: Optional[int] = None,
    lo: int = 1,
    hi: Optional[int] = None,
) -> Optional[int]:
    raw = body.get(key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        bound = f"{lo}-{hi}" if hi is not None else f">= {lo}"
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"参数 {key} 必须是 {bound} 的整数。")
    if raw < lo or (hi is not None and raw > hi):
        bound = f"{lo}-{hi}" if hi is not None else f">= {lo}"
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"参数 {key} 必须是 {bound} 的整数。")
    return raw


async def _read_json(request: Request) -> dict[str, Any]:
    raw_len = request.headers.get("content-length")
    if raw_len:
        try:
            if int(raw_len) > MAX_JSON_BODY_BYTES:
                raise ConfigError(ErrorCode.CONFIG_INVALID, "请求体过大（上限 256 KB）。")
        except ValueError as exc:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "无效的 Content-Length。") from exc
    raw = await request.body()
    if len(raw) > MAX_JSON_BODY_BYTES:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "请求体过大（上限 256 KB）。")
    if not raw:
        return {}
    if not (request.headers.get("content-type") or "").lower().startswith("application/json"):
        raise ConfigError(ErrorCode.CONFIG_INVALID, "仅接受 application/json 请求体。")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "JSON 格式无效。") from exc
    if not isinstance(parsed, dict):
        raise ConfigError(ErrorCode.CONFIG_INVALID, "请求体必须是 JSON 对象。")
    return parsed


def _parse_common_options(
    cfg: AppConfig, security: SecurityManager, body: dict[str, Any]
) -> tuple[ConflictPolicy, Path, Optional[str]]:
    conflict = _opt_enum(body, "conflict", ConflictPolicy, cfg.download.conflict)
    out_dir = security.resolve_output_dir(_opt_str(body, "output_dir"), cfg.resolved_output_dir())
    parts = _opt_str(body, "parts")
    if parts:
        PartSelector.parse(parts)
    return conflict, out_dir, parts


def _build_digest_request(
    cfg: AppConfig, security: SecurityManager, body: dict[str, Any]
) -> DigestRequest:
    conflict, out_dir, parts = _parse_common_options(cfg, security, body)
    return RequestDefaults(cfg).digest(
        output_dir=out_dir,
        output_format=_opt_enum(body, "format", DigestFormat, DigestFormat.MD),
        comment_depth=_opt_enum(body, "comment_depth", CommentDepth, CommentDepth.STANDARD),
        comment_sort=_opt_enum(body, "comment_sort", CommentSort, CommentSort.HOT),
        parts=parts,
        conflict=conflict,
    )


def _build_request(
    cfg: AppConfig, security: SecurityManager, action: str, body: dict[str, Any]
) -> TaskRequest:
    """Translate flat Web JSON options into a typed Core SDK request object."""
    if action == "digest":
        return _build_digest_request(cfg, security, body)

    conflict, out_dir, parts = _parse_common_options(cfg, security, body)
    defaults = RequestDefaults(cfg)
    if action == "media":
        return defaults.media(
            mode=_opt_enum(body, "mode", MediaMode, cfg.download.mode),
            output_dir=out_dir,
            audio_dir=security.resolve_output_dir(
                _opt_str(body, "audio_dir"), cfg.resolved_audio_dir()
            ),
            conflict=conflict,
            quality=_opt_enum(body, "quality", QualityPreference, cfg.download.quality),
            parts=parts,
        )
    if action == "comments":
        raw_limit = _opt_int(body, "limit", default=DEFAULT_COMMENT_LIMIT, lo=0)
        return defaults.comments(
            output_dir=out_dir,
            sort=_opt_enum(body, "sort", CommentSort, cfg.comments.sort),
            limit=(None if raw_limit == 0 else raw_limit),
            conflict=conflict,
            with_replies=bool(body.get("with_replies", False)),
        )
    return defaults.for_action(
        action,
        output_dir=out_dir,
        conflict=conflict,
        parts=parts,
    )


# ── Pure ASGI Security Middleware & Native Exception Handlers ────────


class _SecurityMiddleware:
    """Pure ASGI security boundary avoiding BaseHTTPMiddleware buffering on SSE streams."""

    def __init__(self, app: ASGIApp, security: SecurityManager, bound_port: Optional[int]) -> None:
        self._app = app
        self._security = security
        self._bound_port = bound_port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        request = Request(scope)
        path = request.url.path
        is_api = path.startswith("/api/")
        sec_headers = self._security.response_headers(is_api=is_api)

        blocked: Optional[Response] = None
        if not self._security.check_host_header(request.headers.get("host"), self._bound_port):
            blocked = _err(403, "FORBIDDEN_HOST", "无效的 Host 头")
        elif (
            is_api
            and request.method != "GET"
            and not self._security.check_csrf_headers(
                host_header=request.headers.get("host"),
                origin_header=request.headers.get("origin"),
                sec_fetch_site=request.headers.get("sec-fetch-site"),
            )
        ):
            blocked = _err(403, "CSRF_BLOCKED", "跨源写请求已被拒绝")
        elif (
            is_api
            and path != "/api/session"
            and not self._security.is_authenticated(
                cookie_sid=request.cookies.get(SESSION_COOKIE_NAME),
                token_header=request.headers.get("x-bili-token"),
            )
        ):
            blocked = _err(
                401,
                "UNAUTHORIZED",
                "会话未认证或已失效",
                requires_password=self._security.policy.requires_password,
            )

        if blocked is not None:
            for k, v in sec_headers.items():
                blocked.headers.setdefault(k, v)
            await blocked(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in sec_headers.items():
                    headers.setdefault(k, v)
            await send(message)

        await self._app(scope, receive, send_with_headers)


def _handle_task_busy(_request: Request, exc: Exception) -> Response:
    return _err(409, "TASK_BUSY", str(exc))


def _handle_bili_error(_request: Request, exc: Exception) -> Response:
    if isinstance(exc, ConfigError):
        return _err(400, str(exc.code), exc.message)
    if isinstance(exc, BiliError):
        status = 401 if exc.code in {ErrorCode.AUTH_NOT_LOGGED_IN, ErrorCode.AUTH_EXPIRED} else 400
        return _err(status, str(exc.code), exc.message)
    return _err(500, "INTERNAL_ERROR", "请求处理失败。")


# ── Page, Session & Event Stream Routes ──────────────────────────────


async def _index(request: Request) -> Response:
    ctx = _ctx(request)
    token = request.query_params.get("token")
    if token:
        sid = ctx.security.exchange_launch_token(token)
        if sid is not None:
            resp = RedirectResponse(url="/", status_code=302)
            resp.set_cookie(SESSION_COOKIE_NAME, sid, httponly=True, samesite="strict", path="/")
            return resp
    return HTMLResponse(ctx.index_html)


async def _post_session(request: Request) -> Response:
    ctx = _ctx(request)
    body = await _read_json(request)
    raw_pwd = body.get("password")
    pwd = raw_pwd if isinstance(raw_pwd, str) else ""
    client_ip = request.client.host if request.client else "unknown"
    check = ctx.security.verify_password(pwd, client_ip)
    if not check.ok:
        return _err(
            429 if check.rate_limited else 401,
            "AUTH_FAILED",
            check.message or "口令错误",
        )
    resp = JSONResponse({"authenticated": True})
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        ctx.security.issue_session(),
        httponly=True,
        samesite="strict",
        path="/",
    )
    return resp


async def _get_state(request: Request) -> Response:
    ctx = _ctx(request)
    cfg = ctx.config
    return JSONResponse(
        {
            "version": __version__,
            "mode": {
                "loopback_only": ctx.security.policy.loopback_only,
                "allow_custom_paths": ctx.security.policy.allow_custom_paths,
                "allow_remote_shutdown": ctx.security.policy.allow_remote_shutdown,
                "desktop_shell": ctx.desktop is not None,
            },
            "config": {
                "output_dir": str(cfg.resolved_output_dir()),
                "custom_output_dir": (
                    str(cfg.paths.output_dir) if cfg.paths.output_dir is not None else ""
                ),
                "audio_dir": str(cfg.resolved_audio_dir()),
                "config_path": str(ctx.config_path),
                "proxy_label": proxy_display_label(ctx.proxy),
                "defaults": {
                    "mode": cfg.download.mode.value,
                    "conflict": cfg.download.conflict.value,
                    "quality": cfg.download.quality.value,
                    "comment_sort": cfg.comments.sort.value,
                },
            },
            "stage_labels": STAGE_LABELS,
            "runtime": ctx.runtime.snapshot(),
        }
    )


async def _get_events(request: Request) -> Response:
    runtime = _ctx(request).runtime
    sub = runtime.bus.subscribe()

    async def stream() -> AsyncIterator[bytes]:
        try:
            snap = json.dumps(runtime.snapshot(), ensure_ascii=False)
            yield f"event: snapshot\ndata: {snap}\n\n".encode()
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(sub.get(), timeout=_SSE_KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                if item is None:
                    break
                etype, payload = item
                yield f"event: {etype}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
        finally:
            runtime.bus.unsubscribe(sub)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream; charset=utf-8",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ── Auth Routes ──────────────────────────────────────────────────────


async def _get_auth_status(request: Request) -> Response:
    runtime = _ctx(request).runtime

    def _check() -> dict[str, Any]:
        with runtime.open_client() as client:
            return client.auth_status().to_dict()

    return JSONResponse({"auth": await asyncio.to_thread(_check)})


async def _post_qr_start(request: Request) -> Response:
    return JSONResponse({"qr": _ctx(request).runtime.start_qr_login()}, status_code=202)


async def _post_qr_cancel(request: Request) -> Response:
    return JSONResponse({"cancelled": _ctx(request).runtime.cancel_qr_login()})


async def _post_logout(request: Request) -> Response:
    runtime = _ctx(request).runtime
    runtime.cancel_qr_login()

    def _do() -> dict[str, Any]:
        with runtime.open_client() as client:
            return client.logout().to_dict()

    details = await asyncio.to_thread(_do)
    return JSONResponse({"logged_out": True, **details})


# ── Content, Digest, List & Unified Task Routes ──────────────────────


async def _post_classify(request: Request) -> Response:
    body = await _read_json(request)
    raw = body.get("text")
    if raw is None:
        raw = ""
    elif not isinstance(raw, str):
        raise ConfigError(ErrorCode.CONFIG_INVALID, "参数 text 必须是字符串。")
    trimmed = raw.strip()
    if not trimmed:
        return JSONResponse({"kind": "empty", "target": "", "count": 0, "text": ""})
    kind = classify_input(trimmed)
    if kind == "batch":
        lines = parse_batch_text(trimmed)
        return JSONResponse({"kind": "batch", "target": "", "count": len(lines), "text": trimmed})
    return JSONResponse(
        {
            "kind": kind,
            "target": trimmed,
            "count": 1 if kind in {"video", "list"} else 0,
            "text": trimmed,
        }
    )


async def _post_resolve(request: Request) -> Response:
    runtime = _ctx(request).runtime
    body = await _read_json(request)
    target = _opt_str(body, "target")
    if not target:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "视频链接不能为空。")
    validate_video_target(target)

    def _do() -> dict[str, Any]:
        with runtime.open_client() as client:
            return client.inspect_video(target).to_dict()

    return JSONResponse(await asyncio.to_thread(_do))


def _enqueue_task(
    ctx: _WebState, body: dict[str, Any], *, force_action: Optional[str] = None
) -> Response:
    action = force_action or _opt_str(body, "action") or "media"
    raw_text = _opt_str(body, "text")
    single = _opt_str(body, "target")
    targets = parse_batch_text(raw_text) if raw_text else ([single] if single else [])
    if not targets:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "请输入至少一个视频链接或 BV 号。")
    if len(targets) > MAX_LIST_LIMIT:
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"单次最多处理 {MAX_LIST_LIMIT} 条目标。")
    if len(targets) == 1:
        validate_video_target(targets[0])

    req_obj = _build_request(ctx.config, ctx.security, action, body)
    is_batch = raw_text is not None or len(targets) > 1

    def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
        if is_batch:
            br = client.run_batch(targets, req_obj, on_event=on_event, cancel=cancel)
            return {"batch_result": br.to_dict()}
        res = client.run(targets[0], req_obj, on_event=on_event, cancel=cancel)
        return {"task_result": res.to_dict()}

    label = f"批量 ({action} · {len(targets)} 项)" if is_batch else f"{action} · {targets[0]}"
    return JSONResponse(
        {"task": ctx.runtime.start_task("batch" if is_batch else action, label, runner)},
        status_code=202,
    )


async def _post_tasks_run(request: Request) -> Response:
    return _enqueue_task(_ctx(request), await _read_json(request))


async def _post_digest_preview(request: Request) -> Response:
    ctx = _ctx(request)
    body = await _read_json(request)
    target = _opt_str(body, "target")
    if not target:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "视频链接不能为空。")
    validate_video_target(target)
    req = _build_digest_request(ctx.config, ctx.security, body)

    def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
        digest = client.build_digest(target, req, on_event=on_event, cancel=cancel)
        return {"digest_preview": ctx.runtime.store_digest_preview(target, digest, req)}

    return JSONResponse(
        {"task": ctx.runtime.start_task("digest_preview", f"AI 摘要 · {target}", runner)},
        status_code=202,
    )


async def _post_digest_save(request: Request) -> Response:
    ctx = _ctx(request)
    body = await _read_json(request)
    cache_id = _opt_str(body, "cache_id")
    if not cache_id:
        return _enqueue_task(ctx, body, force_action="digest")

    cached = ctx.runtime.get_cached_digest(cache_id)
    if cached is None:
        return _err(404, "CACHE_EXPIRED", "摘要预览已失效，请重新生成。")
    req = replace(
        cached.request,
        output_dir=ctx.security.resolve_output_dir(
            _opt_str(body, "output_dir"), ctx.config.resolved_output_dir()
        ),
        output_format=_opt_enum(body, "format", DigestFormat, cached.request.output_format),
        conflict=_opt_enum(body, "conflict", ConflictPolicy, cached.request.conflict),
    )

    def _save() -> dict[str, Any]:
        with ctx.runtime.open_client() as client:
            res = client.save_digest(cached.digest, req, target=cached.target)
            ctx.runtime.record_artifact_paths(art.path for art in res.artifacts)
            return {"task_result": res.to_dict()}

    return JSONResponse(await asyncio.to_thread(_save))


async def _post_list(request: Request) -> Response:
    ctx = _ctx(request)
    body = await _read_json(request)
    target = _opt_str(body, "target")
    if not target:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "列表链接不能为空。")
    validate_list_target(target)
    max_items = (
        _opt_int(body, "max_items", default=DEFAULT_LIST_MAX_ITEMS, lo=1, hi=MAX_LIST_LIMIT)
        or DEFAULT_LIST_MAX_ITEMS
    )
    req = RequestDefaults(ctx.config).list(
        output_dir=ctx.security.resolve_output_dir(
            _opt_str(body, "output_dir"), ctx.config.resolved_output_dir()
        ),
        max_items=max_items,
        conflict=_opt_enum(body, "conflict", ConflictPolicy, ctx.config.download.conflict),
    )

    def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
        vlist = client.fetch_list(target, req, on_event=on_event, cancel=cancel)
        return {"list_preview": ctx.runtime.store_list_preview(target, vlist)}

    return JSONResponse(
        {"task": ctx.runtime.start_task("list", f"提取清单 · {target}", runner)}, status_code=202
    )


async def _post_list_save(request: Request) -> Response:
    ctx = _ctx(request)
    body = await _read_json(request)
    cache_id = _opt_str(body, "cache_id")
    cached = ctx.runtime.get_cached_list(cache_id) if cache_id else None
    if cached is None:
        return _err(404, "CACHE_EXPIRED", "清单预览已失效，请重新提取。")
    req = RequestDefaults(ctx.config).list(
        output_dir=ctx.security.resolve_output_dir(
            _opt_str(body, "output_dir"), ctx.config.resolved_output_dir()
        ),
        conflict=_opt_enum(body, "conflict", ConflictPolicy, ctx.config.download.conflict),
    )

    def _save() -> dict[str, Any]:
        with ctx.runtime.open_client() as client:
            res = client.save_list(cached.vlist, req, target=cached.target)
            ctx.runtime.record_artifact_paths(art.path for art in res.artifacts)
            return {"task_result": res.to_dict()}

    return JSONResponse(await asyncio.to_thread(_save))


async def _post_preferences(request: Request) -> Response:
    ctx = _ctx(request)
    if not ctx.security.policy.loopback_only:
        return _err(403, "FORBIDDEN", "局域网模式禁止修改本机偏好配置。")
    body = await _read_json(request)
    current = ctx.config

    quality = _opt_enum(body, "quality", QualityPreference, current.download.quality)
    conflict = _opt_enum(body, "conflict", ConflictPolicy, current.download.conflict)
    if "output_dir" in body:
        raw_out = _opt_str(body, "output_dir")
        out_path: Optional[Path] = (
            ctx.security.resolve_output_dir(raw_out, current.resolved_output_dir())
            if raw_out
            else None
        )
    else:
        out_path = current.paths.output_dir

    updated = replace(
        current,
        paths=replace(current.paths, output_dir=out_path),
        download=replace(current.download, quality=quality, conflict=conflict),
    )
    await asyncio.to_thread(write_config, ctx.config_path, updated, overwrite=True)
    ctx.config_box.set(updated)
    return JSONResponse(
        {
            "saved": True,
            "output_dir": str(updated.resolved_output_dir()),
            "custom_output_dir": (
                str(updated.paths.output_dir) if updated.paths.output_dir is not None else ""
            ),
            "defaults": {
                "quality": updated.download.quality.value,
                "conflict": updated.download.conflict.value,
            },
        }
    )


async def _post_desktop_pick_dir(request: Request) -> Response:
    ctx = _ctx(request)
    if ctx.desktop is None or not ctx.security.policy.loopback_only:
        return _err(404, "NOT_FOUND", "当前运行模式不支持原生目录选择。")
    body = await _read_json(request)
    raw_init = _opt_str(body, "initial_dir")
    initial_dir = expand_path(raw_init) if raw_init else ctx.config.resolved_output_dir()
    selected = await asyncio.to_thread(ctx.desktop.pick_directory, initial_dir)
    return JSONResponse({"path": str(selected) if selected is not None else None})


def _is_reveal_path_allowed(ctx: _WebState, raw_path: str) -> Optional[Path]:
    if is_unc_path(raw_path):
        return None
    target = expand_path(raw_path.strip())
    if is_unc_path(target):
        return None
    try:
        resolved = target.resolve()
    except OSError:
        return None
    if is_unc_path(resolved):
        return None

    cfg = ctx.config
    allowed_roots: list[Path] = []
    for root in (cfg.resolved_output_dir(), cfg.resolved_audio_dir()):
        with contextlib.suppress(OSError):
            allowed_roots.append(root.resolve())
    if any(resolved.is_relative_to(root) for root in allowed_roots):
        return resolved
    if ctx.runtime.is_recorded_artifact(resolved):
        return resolved
    return None


async def _post_desktop_reveal(request: Request) -> Response:
    ctx = _ctx(request)
    if ctx.desktop is None or not ctx.security.policy.loopback_only:
        return _err(404, "NOT_FOUND", "当前运行模式不支持打开系统文件管理器。")
    body = await _read_json(request)
    raw_path = _opt_str(body, "path")
    if not raw_path:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "路径不能为空。")
    allowed = _is_reveal_path_allowed(ctx, raw_path)
    if allowed is None:
        return _err(403, "FORBIDDEN_PATH", "仅允许打开当前输出目录或本次下载产物所在路径。")
    opened = await asyncio.to_thread(ctx.desktop.reveal_path, allowed)
    if not opened:
        return _err(404, "PATH_NOT_FOUND", "目标文件或目录不存在，无法打开。")
    return JSONResponse({"opened": True})


async def _post_cancel(request: Request) -> Response:
    return JSONResponse({"cancelled": _ctx(request).runtime.cancel_active_task()})


async def _post_shutdown(request: Request) -> Response:
    ctx = _ctx(request)
    if not ctx.security.policy.allow_remote_shutdown:
        return _err(403, "FORBIDDEN", "局域网模式已禁用远程关服，请在本机终端按 Ctrl+C 停止。")
    ctx.runtime.shutdown()
    if ctx.on_shutdown is not None:
        ctx.on_shutdown()
    if ctx.desktop is not None:
        ctx.desktop.close_window()
    return JSONResponse({"shutting_down": True})


@contextlib.asynccontextmanager
async def _lifespan(app: Starlette) -> AsyncIterator[None]:
    try:
        yield
    finally:
        app.state.runtime.shutdown()


# ── ASGI App Factory & Reusable Server Preparation ───────────────────


def create_app(
    *,
    config: AppConfig,
    config_path: Optional[Path] = None,
    proxy: str = "",
    security: SecurityManager,
    client_factory: ClientFactory,
    bound_port: Optional[int] = None,
    desktop: Optional[DesktopBridge] = None,
    on_shutdown: Optional[Callable[[], None]] = None,
) -> Starlette:
    """Assemble the thin Starlette ASGI application backed by ``BiliClient``."""
    runtime = WebRuntime(client_factory)
    config_box = _ConfigBox(config)
    static_root = Path(str(resources.files("bili_dl.web").joinpath("static")))
    routes = [
        Route("/", _index, methods=["GET"]),
        Route("/favicon.ico", lambda _r: Response(status_code=204), methods=["GET"]),
        Route("/api/session", _post_session, methods=["POST"]),
        Route("/api/state", _get_state, methods=["GET"]),
        Route("/api/events", _get_events, methods=["GET"]),
        Route("/api/preferences", _post_preferences, methods=["POST"]),
        Route("/api/desktop/pick-dir", _post_desktop_pick_dir, methods=["POST"]),
        Route("/api/desktop/reveal", _post_desktop_reveal, methods=["POST"]),
        Route("/api/auth/status", _get_auth_status, methods=["GET"]),
        Route("/api/auth/qr/start", _post_qr_start, methods=["POST"]),
        Route("/api/auth/qr/cancel", _post_qr_cancel, methods=["POST"]),
        Route("/api/auth/logout", _post_logout, methods=["POST"]),
        Route("/api/classify", _post_classify, methods=["POST"]),
        Route("/api/resolve", _post_resolve, methods=["POST"]),
        Route("/api/digest/preview", _post_digest_preview, methods=["POST"]),
        Route("/api/digest/save", _post_digest_save, methods=["POST"]),
        Route("/api/tasks/run", _post_tasks_run, methods=["POST"]),
        Route("/api/tasks/list", _post_list, methods=["POST"]),
        Route("/api/tasks/list/save", _post_list_save, methods=["POST"]),
        Route("/api/tasks/cancel", _post_cancel, methods=["POST"]),
        Route("/api/shutdown", _post_shutdown, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(static_root)), name="static"),
    ]
    app = Starlette(
        routes=routes,
        lifespan=_lifespan,
        middleware=[Middleware(_SecurityMiddleware, security=security, bound_port=bound_port)],
        exception_handlers={TaskBusyError: _handle_task_busy, BiliError: _handle_bili_error},
    )
    app.state.ctx = _WebState(
        config_box=config_box,
        config_path=config_path or default_config_file(),
        proxy=proxy,
        security=security,
        runtime=runtime,
        index_html=(static_root / "index.html").read_bytes(),
        desktop=desktop,
        on_shutdown=on_shutdown,
    )
    app.state.runtime = runtime
    app.state.security = security
    app.state.config_box = config_box
    return app


class _GracefulUvicornServer(uvicorn.Server):
    """Cancel active tasks and close SSE streams immediately on Ctrl+C / SIGTERM."""

    def __init__(self, config: uvicorn.Config, on_exit: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_exit = on_exit

    def handle_exit(self, sig: int, frame: Any) -> None:
        self._on_exit()
        super().handle_exit(sig, frame)


class _ServerHandle:
    """Mutable coordinator linking ``PreparedWebServer`` lifecycle with app callbacks."""

    def __init__(self, initial_config: AppConfig) -> None:
        self._config_box = _ConfigBox(initial_config)
        self._server: Optional[uvicorn.Server] = None

    @property
    def config_box(self) -> _ConfigBox:
        return self._config_box

    def bind_config_box(self, box: _ConfigBox) -> None:
        self._config_box = box

    def attach_server(self, server: uvicorn.Server) -> None:
        self._server = server

    def is_started(self) -> bool:
        return self._server is not None and self._server.started

    def request_exit(self) -> None:
        if self._server is not None:
            self._server.should_exit = True


@dataclass
class PreparedWebServer:
    """Bound socket + ASGI app + launch URLs shared by CLI ``run_web`` and desktop launchers."""

    app: Starlette
    sock: socket.socket
    host: str
    port: int
    security: SecurityManager
    base_url: str
    launch_url: str
    _handle: _ServerHandle

    def request_shutdown(self) -> None:
        # Wake all active SSE streams and cancel running tasks before asking Uvicorn to exit.
        self.app.state.runtime.shutdown()
        self._handle.request_exit()

    def wait_until_ready(self, *, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._handle.is_started():
                return True
            time.sleep(0.02)
        return False

    def serve(self, *, log_level: str = "warning") -> None:
        uv_server = _GracefulUvicornServer(
            uvicorn.Config(
                self.app,
                host=self.host,
                port=self.port,
                log_level=log_level,
                timeout_graceful_shutdown=2,
            ),
            on_exit=self.app.state.runtime.shutdown,
        )
        self._handle.attach_server(uv_server)
        try:
            asyncio.run(uv_server.serve(sockets=[self.sock]))
        finally:
            self.sock.close()


def prepare_web_server(
    *,
    config: AppConfig,
    config_path: Optional[Path] = None,
    session_dir: Optional[Path] = None,
    proxy: Optional[str] = None,
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    password: Optional[str] = None,
    desktop: Optional[DesktopBridge] = None,
) -> PreparedWebServer:
    """Bind a TCP socket and construct the configured Web UI server without CLI side effects."""
    security = SecurityManager.for_bind(host, password=password)
    effective_port = port if port is not None else (0 if is_loopback_host(host) else 8765)
    resolved_proxy = config.resolved_proxy(proxy)

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, effective_port))
    bound_port = int(sock.getsockname()[1])

    handle = _ServerHandle(config)
    app = create_app(
        config=config,
        config_path=config_path,
        proxy=resolved_proxy,
        security=security,
        client_factory=lambda: BiliClient(
            config=handle.config_box.get(),
            proxy=proxy,
            session_dir=session_dir,
        ),
        bound_port=bound_port,
        desktop=desktop,
        on_shutdown=handle.request_exit,
    )
    handle.bind_config_box(app.state.config_box)

    display_host = (
        "127.0.0.1" if host in {"0.0.0.0", ""} else (f"[{host}]" if ":" in host else host)
    )
    base_url = f"http://{display_host}:{bound_port}"
    launch_url = (
        f"{base_url}/?token={urllib.parse.quote(security.policy.launch_token, safe='')}"
        if security.policy.launch_token
        else f"{base_url}/"
    )
    return PreparedWebServer(
        app=app,
        sock=sock,
        host=host,
        port=bound_port,
        security=security,
        base_url=base_url,
        launch_url=launch_url,
        _handle=handle,
    )


def run_web(
    *,
    config: AppConfig,
    config_path: Optional[Path] = None,
    session_dir: Optional[Path] = None,
    proxy: Optional[str] = None,
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    password: Optional[str] = None,
    open_browser: bool = True,
) -> int:
    """Start the local Web UI from the CLI and block until Ctrl+C or UI shutdown."""
    prepared = prepare_web_server(
        config=config,
        config_path=config_path,
        session_dir=session_dir,
        proxy=proxy,
        host=host,
        port=port,
        password=password,
    )
    if prepared.security.policy.loopback_only:
        shown = prepared.base_url if open_browser else prepared.launch_url
        sys.stderr.write(f"bili-dl Web UI 已启动：{shown}\n")
        if not open_browser and prepared.security.policy.launch_token:
            sys.stderr.write("请直接在浏览器中打开上方链接（含本次服务随机登录令牌）。\n")
        sys.stderr.write("按 Ctrl+C 或点击页面右上角「退出服务」停止。\n")
    else:
        sys.stderr.write(f"bili-dl Web UI 局域网服务已启动：监听 {host}:{prepared.port}\n")
        sys.stderr.write("已启用访问口令校验，输出目录锁定为配置默认目录。按 Ctrl+C 停止。\n")
    sys.stderr.flush()

    if open_browser and prepared.security.policy.loopback_only:
        webbrowser.open(prepared.launch_url)

    with contextlib.suppress(KeyboardInterrupt):
        prepared.serve()
    return 0
