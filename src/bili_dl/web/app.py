"""Thin Starlette ASGI application + Uvicorn runner adapting Web requests to BiliClient."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import sys
import urllib.parse
import webbrowser
from collections.abc import AsyncIterator, Awaitable, Callable
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Any, Optional, TypeVar

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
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

from .. import __version__
from ..client import BiliClient
from ..core.config import AppConfig, proxy_display_label
from ..core.errors import BiliError, ConfigError, ErrorCode
from ..core.events import STAGE_LABELS, CancelToken, EventSink
from ..core.models import (
    DEFAULT_LIST_MAX_ITEMS,
    MAX_LIST_LIMIT,
    CommentDepth,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    CoverRequest,
    DigestFormat,
    DigestRequest,
    ListRequest,
    MediaMode,
    MediaRequest,
    QualityPreference,
    SubtitleRequest,
)
from ..core.paths import default_config_file
from ..targets.lists import parse_list_reference
from ..targets.resolver import PartSelector, parse_batch_text, parse_reference
from .runtime import ClientFactory, TaskBusyError, WebRuntime
from .security import MAX_JSON_BODY_BYTES, SESSION_COOKIE_NAME, SecurityManager, is_loopback_host

_EnumT = TypeVar("_EnumT", bound=StrEnum)
_SSE_KEEPALIVE_SECONDS = 15.0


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
    body: dict[str, Any], key: str, *, default: Optional[int] = None, lo: int = 1, hi: int = 5000
) -> Optional[int]:
    raw = body.get(key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or not (lo <= raw <= hi):
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"参数 {key} 必须是 {lo}-{hi} 的整数。")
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


def _build_request(
    cfg: AppConfig, security: SecurityManager, action: str, body: dict[str, Any]
) -> tuple[str, Any]:
    """Translate flat Web JSON options into a typed Core SDK request object."""
    conflict = _opt_enum(body, "conflict", ConflictPolicy, cfg.download.conflict)
    out_dir = security.resolve_output_dir(_opt_str(body, "output_dir"), cfg.resolved_output_dir())
    parts = _opt_str(body, "parts")
    if parts:
        PartSelector.parse(parts)

    if action == "media":
        return (
            "media_request",
            MediaRequest(
                mode=_opt_enum(body, "mode", MediaMode, cfg.download.mode),
                output_dir=out_dir,
                audio_dir=security.resolve_output_dir(
                    _opt_str(body, "audio_dir"), cfg.resolved_audio_dir()
                ),
                conflict=conflict,
                quality=_opt_enum(body, "quality", QualityPreference, cfg.download.quality),
                vcodec=cfg.download.vcodec,
                acodec=cfg.download.acodec,
                filename_template=cfg.download.filename_template,
                parts=parts,
            ),
        )
    if action == "subtitle":
        return (
            "subtitle_request",
            SubtitleRequest(
                output_dir=out_dir,
                languages=cfg.subtitles.languages,
                conflict=conflict,
                filename_template=cfg.download.filename_template,
                parts=parts,
            ),
        )
    if action == "cover":
        return (
            "cover_request",
            CoverRequest(
                output_dir=out_dir,
                conflict=conflict,
                filename_template=cfg.download.filename_template,
            ),
        )
    if action == "comments":
        return (
            "comment_request",
            CommentRequest(
                output_dir=out_dir,
                sort=_opt_enum(body, "sort", CommentSort, cfg.comments.sort),
                limit=_opt_int(body, "limit"),
                fields=cfg.comments.fields,
                conflict=conflict,
                filename_template=cfg.download.filename_template,
                with_replies=bool(body.get("with_replies", False)),
            ),
        )
    if action == "digest":
        return (
            "digest_request",
            DigestRequest(
                output_dir=out_dir,
                output_format=_opt_enum(body, "format", DigestFormat, DigestFormat.MD),
                comment_depth=_opt_enum(body, "comment_depth", CommentDepth, CommentDepth.STANDARD),
                comment_sort=_opt_enum(body, "comment_sort", CommentSort, CommentSort.HOT),
                languages=cfg.subtitles.languages,
                parts=parts,
                conflict=conflict,
                filename_template=cfg.download.filename_template,
            ),
        )
    raise ConfigError(ErrorCode.CONFIG_INVALID, "不支持的任务类型。")


def create_app(
    *,
    config: AppConfig,
    config_path: Optional[Path] = None,
    proxy: str = "",
    security: SecurityManager,
    client_factory: ClientFactory,
    bound_port: Optional[int] = None,
    on_shutdown: Optional[Callable[[], None]] = None,
) -> Starlette:
    """Create the thin Starlette ASGI application backed by ``BiliClient``."""
    runtime = WebRuntime(client_factory)
    static_root = Path(str(resources.files("bili_dl.web").joinpath("static")))
    index_html = (static_root / "index.html").read_bytes()
    cfg_path = config_path or default_config_file()

    def _run_api(
        fn: Callable[[Request], Awaitable[Response]],
    ) -> Callable[[Request], Awaitable[Response]]:
        async def wrapped(request: Request) -> Response:
            try:
                return await fn(request)
            except TaskBusyError as exc:
                return _err(409, "TASK_BUSY", str(exc))
            except ConfigError as exc:
                return _err(400, str(exc.code), exc.message)
            except BiliError as exc:
                st = (
                    401
                    if exc.code in {ErrorCode.AUTH_NOT_LOGGED_IN, ErrorCode.AUTH_EXPIRED}
                    else 400
                )
                return _err(st, str(exc.code), exc.message)

        return wrapped

    async def index(request: Request) -> Response:
        token = request.query_params.get("token")
        if token:
            sid = security.exchange_launch_token(token)
            if sid is not None:
                resp = RedirectResponse(url="/", status_code=302)
                resp.set_cookie(
                    SESSION_COOKIE_NAME, sid, httponly=True, samesite="strict", path="/"
                )
                return resp
        return HTMLResponse(index_html)

    async def post_session(request: Request) -> Response:
        body = await _read_json(request)
        raw_pwd = body.get("password")
        pwd = raw_pwd if isinstance(raw_pwd, str) else ""
        client_ip = request.client.host if request.client else "unknown"
        ok, msg = security.verify_password(pwd, client_ip)
        if not ok:
            return _err(429 if msg and "频繁" in msg else 401, "AUTH_FAILED", msg or "口令错误")
        resp = JSONResponse({"authenticated": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            security.issue_session(),
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp

    async def get_state(_request: Request) -> Response:
        return JSONResponse(
            {
                "version": __version__,
                "mode": {
                    "loopback_only": security.policy.loopback_only,
                    "allow_custom_paths": security.policy.allow_custom_paths,
                    "allow_remote_shutdown": security.policy.allow_remote_shutdown,
                },
                "config": {
                    "output_dir": str(config.resolved_output_dir()),
                    "audio_dir": str(config.resolved_audio_dir()),
                    "config_path": str(cfg_path),
                    "proxy_label": proxy_display_label(proxy),
                    "defaults": {
                        "mode": config.download.mode.value,
                        "conflict": config.download.conflict.value,
                        "quality": config.download.quality.value,
                        "comment_sort": config.comments.sort.value,
                    },
                },
                "stage_labels": STAGE_LABELS,
                "runtime": runtime.snapshot(),
            }
        )

    async def get_events(request: Request) -> Response:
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

    async def get_auth_status(_request: Request) -> Response:
        def _check() -> dict[str, Any]:
            with runtime.open_client() as client:
                return client.auth_status().to_dict()

        return JSONResponse({"auth": await asyncio.to_thread(_check)})

    async def post_qr_start(_request: Request) -> Response:
        return JSONResponse({"qr": runtime.start_qr_login()}, status_code=202)

    async def post_qr_cancel(_request: Request) -> Response:
        return JSONResponse({"cancelled": runtime.cancel_qr_login()})

    async def post_logout(_request: Request) -> Response:
        runtime.cancel_qr_login()

        def _do() -> None:
            with runtime.open_client() as client:
                client.logout()

        await asyncio.to_thread(_do)
        return JSONResponse({"logged_out": True})

    async def post_resolve(request: Request) -> Response:
        body = await _read_json(request)
        target = _opt_str(body, "target")
        if not target:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "视频链接不能为空。")
        if "b23.tv" not in target:
            parse_reference(target)

        def _do() -> dict[str, Any]:
            with runtime.open_client() as client:
                meta = client.resolve_video(target)
                subs: list[dict[str, Any]] = []
                warn: Optional[str] = None
                try:
                    for page, tracks in client.list_subtitles(
                        meta.canonical_url, parts=str(meta.selected_parts[0].part)
                    ):
                        subs.append(
                            {
                                "part": page.part,
                                "tracks": [
                                    {"lan": t.lan, "lan_doc": t.lan_doc, "is_ai": t.is_ai}
                                    for t in tracks
                                ],
                            }
                        )
                except BiliError as exc:
                    warn = exc.message
                return {"video": meta.to_dict(), "subtitles": subs, "subtitle_warning": warn}

        return JSONResponse(await asyncio.to_thread(_do))

    async def post_digest_preview(request: Request) -> Response:
        body = await _read_json(request)
        target = _opt_str(body, "target")
        if not target:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "视频链接不能为空。")
        if "b23.tv" not in target:
            parse_reference(target)
        _kw, req = _build_request(config, security, "digest", body)

        def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
            payload = client.build_digest(target, req, on_event=on_event, cancel=cancel)
            return {"digest_preview": runtime.store_digest_preview(target, payload, req)}

        return JSONResponse(
            {"task": runtime.start_task("digest_preview", f"AI 摘要 · {target}", runner)},
            status_code=202,
        )

    async def post_digest_save(request: Request) -> Response:
        body = await _read_json(request)
        cache_id = _opt_str(body, "cache_id")
        if cache_id:
            cached = runtime.get_cached_digest(cache_id)
            if cached is None:
                return _err(404, "CACHE_EXPIRED", "摘要预览已失效，请重新生成。")
            out_dir = security.resolve_output_dir(
                _opt_str(body, "output_dir"), config.resolved_output_dir()
            )
            req = DigestRequest(
                output_dir=out_dir,
                output_format=_opt_enum(body, "format", DigestFormat, cached.request.output_format),
                comment_depth=cached.request.comment_depth,
                comment_sort=cached.request.comment_sort,
                languages=cached.request.languages,
                parts=cached.request.parts,
                conflict=_opt_enum(body, "conflict", ConflictPolicy, cached.request.conflict),
                filename_template=cached.request.filename_template,
            )

            def _save() -> dict[str, Any]:
                with runtime.open_client() as client:
                    return {
                        "task_result": client.save_digest_payload(
                            cached.payload, req, target=cached.target
                        ).to_dict()
                    }

            return JSONResponse(await asyncio.to_thread(_save))

        return await post_tasks_run(request, force_action="digest")

    async def post_tasks_run(request: Request, *, force_action: Optional[str] = None) -> Response:
        """Unified single-target & batch execution endpoint backed directly by BiliClient."""
        body = await _read_json(request)
        action = force_action or _opt_str(body, "action") or "media"
        raw_text = _opt_str(body, "text")
        single = _opt_str(body, "target")
        targets = parse_batch_text(raw_text) if raw_text else ([single] if single else [])
        if not targets:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "请输入至少一个视频链接或 BV 号。")
        if len(targets) > MAX_LIST_LIMIT:
            raise ConfigError(ErrorCode.CONFIG_INVALID, f"单次最多处理 {MAX_LIST_LIMIT} 条目标。")
        if len(targets) == 1 and "b23.tv" not in targets[0]:
            parse_reference(targets[0])

        kw_name, req_obj = _build_request(config, security, action, body)
        is_batch = raw_text is not None or len(targets) > 1

        def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
            if is_batch:
                br = client.download_batch(
                    targets, on_event=on_event, cancel=cancel, **{kw_name: req_obj}
                )
                return {"batch_result": br.to_dict()}
            t = targets[0]
            dispatch: dict[str, Callable[[], Any]] = {
                "media": lambda: client.download_media(
                    t, req_obj, on_event=on_event, cancel=cancel
                ),
                "subtitle": lambda: client.download_subtitles(
                    t, req_obj, on_event=on_event, cancel=cancel
                ),
                "cover": lambda: client.download_cover(
                    t, req_obj, on_event=on_event, cancel=cancel
                ),
                "comments": lambda: client.download_comments(
                    t, req_obj, on_event=on_event, cancel=cancel
                ),
                "digest": lambda: client.download_digest(
                    t, req_obj, on_event=on_event, cancel=cancel
                ),
            }
            return {"task_result": dispatch[action]().to_dict()}

        label = f"批量 ({action} · {len(targets)} 项)" if is_batch else f"{action} · {targets[0]}"
        return JSONResponse(
            {"task": runtime.start_task("batch" if is_batch else action, label, runner)},
            status_code=202,
        )

    async def post_list(request: Request) -> Response:
        body = await _read_json(request)
        target = _opt_str(body, "target")
        if not target:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "列表链接不能为空。")
        if "b23.tv" not in target:
            parse_list_reference(target)
        max_items = (
            _opt_int(body, "max_items", default=DEFAULT_LIST_MAX_ITEMS, lo=1, hi=MAX_LIST_LIMIT)
            or DEFAULT_LIST_MAX_ITEMS
        )
        req = ListRequest(
            output_dir=security.resolve_output_dir(
                _opt_str(body, "output_dir"), config.resolved_output_dir()
            ),
            max_items=max_items,
            conflict=_opt_enum(body, "conflict", ConflictPolicy, config.download.conflict),
        )

        def runner(client: BiliClient, on_event: EventSink, cancel: CancelToken) -> dict[str, Any]:
            vlist = client.fetch_list(target, req, on_event=on_event, cancel=cancel)
            return {"list_preview": runtime.store_list_preview(target, vlist)}

        return JSONResponse(
            {"task": runtime.start_task("list", f"提取清单 · {target}", runner)}, status_code=202
        )

    async def post_list_save(request: Request) -> Response:
        body = await _read_json(request)
        cache_id = _opt_str(body, "cache_id")
        cached = runtime.get_cached_list(cache_id) if cache_id else None
        if cached is None:
            return _err(404, "CACHE_EXPIRED", "清单预览已失效，请重新提取。")
        req = ListRequest(
            output_dir=security.resolve_output_dir(
                _opt_str(body, "output_dir"), config.resolved_output_dir()
            ),
            conflict=_opt_enum(body, "conflict", ConflictPolicy, config.download.conflict),
        )

        def _save() -> dict[str, Any]:
            with runtime.open_client() as client:
                return {
                    "task_result": client.save_list(
                        cached.vlist, req, target=cached.target
                    ).to_dict()
                }

        return JSONResponse(await asyncio.to_thread(_save))

    async def post_cancel(_request: Request) -> Response:
        return JSONResponse({"cancelled": runtime.cancel_active_task()})

    async def post_shutdown(_request: Request) -> Response:
        if not security.policy.allow_remote_shutdown:
            return _err(403, "FORBIDDEN", "局域网模式已禁用远程关服，请在本机终端按 Ctrl+C 停止。")
        runtime.shutdown()
        if on_shutdown is not None:
            on_shutdown()
        return JSONResponse({"shutting_down": True})

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/favicon.ico", lambda _r: Response(status_code=204), methods=["GET"]),
        Route("/api/session", _run_api(post_session), methods=["POST"]),
        Route("/api/state", _run_api(get_state), methods=["GET"]),
        Route("/api/events", _run_api(get_events), methods=["GET"]),
        Route("/api/auth/status", _run_api(get_auth_status), methods=["GET"]),
        Route("/api/auth/qr/start", _run_api(post_qr_start), methods=["POST"]),
        Route("/api/auth/qr/cancel", _run_api(post_qr_cancel), methods=["POST"]),
        Route("/api/auth/logout", _run_api(post_logout), methods=["POST"]),
        Route("/api/resolve", _run_api(post_resolve), methods=["POST"]),
        Route("/api/digest/preview", _run_api(post_digest_preview), methods=["POST"]),
        Route("/api/digest/save", _run_api(post_digest_save), methods=["POST"]),
        Route("/api/tasks/run", _run_api(post_tasks_run), methods=["POST"]),
        Route("/api/tasks/list", _run_api(post_list), methods=["POST"]),
        Route("/api/tasks/list/save", _run_api(post_list_save), methods=["POST"]),
        Route("/api/tasks/cancel", _run_api(post_cancel), methods=["POST"]),
        Route("/api/shutdown", _run_api(post_shutdown), methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(static_root)), name="static"),
    ]

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            runtime.shutdown()

    async def security_dispatch(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        is_api = path.startswith("/api/")
        if not security.check_host_header(request.headers.get("host"), bound_port):
            resp: Response = _err(403, "FORBIDDEN_HOST", "无效的 Host 头")
        elif (
            is_api
            and request.method != "GET"
            and not security.check_csrf_headers(
                host_header=request.headers.get("host"),
                origin_header=request.headers.get("origin"),
                sec_fetch_site=request.headers.get("sec-fetch-site"),
            )
        ):
            resp = _err(403, "CSRF_BLOCKED", "跨源写请求已被拒绝")
        elif (
            is_api
            and path != "/api/session"
            and not security.is_authenticated(
                cookie_sid=request.cookies.get(SESSION_COOKIE_NAME),
                token_header=request.headers.get("x-bili-token"),
            )
        ):
            resp = _err(
                401,
                "UNAUTHORIZED",
                "会话未认证或已失效",
                requires_password=security.policy.requires_password,
            )
        else:
            resp = await call_next(request)
        for k, v in security.response_headers(is_api=is_api).items():
            resp.headers.setdefault(k, v)
        return resp

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[Middleware(BaseHTTPMiddleware, dispatch=security_dispatch)],
    )
    app.state.runtime = runtime
    app.state.security = security

    return app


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
    """Bind a socket, start the Uvicorn ASGI server, and block until Ctrl+C or shutdown."""
    security = SecurityManager.for_bind(host, password=password)
    effective_port = port if port is not None else (0 if is_loopback_host(host) else 8765)
    resolved_proxy = config.resolved_proxy(proxy)

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, effective_port))
    bound_port = int(sock.getsockname()[1])

    server_ref: dict[str, uvicorn.Server] = {}
    app = create_app(
        config=config,
        config_path=config_path,
        proxy=resolved_proxy,
        security=security,
        client_factory=lambda: BiliClient(config=config, proxy=proxy, session_dir=session_dir),
        bound_port=bound_port,
        on_shutdown=lambda: (
            setattr(server_ref["srv"], "should_exit", True) if "srv" in server_ref else None
        ),
    )

    display_host = (
        "127.0.0.1" if host in {"0.0.0.0", ""} else (f"[{host}]" if ":" in host else host)
    )
    base_url = f"http://{display_host}:{bound_port}"
    launch_url = (
        f"{base_url}/?token={urllib.parse.quote(security.policy.launch_token, safe='')}"
        if security.policy.launch_token
        else f"{base_url}/"
    )
    if security.policy.loopback_only:
        sys.stderr.write(f"bili-dl Web UI 已启动：{base_url if open_browser else launch_url}\n")
        if not open_browser and security.policy.launch_token:
            sys.stderr.write("请直接在浏览器中打开上方链接（含本机一次性登录令牌）。\n")
        sys.stderr.write("按 Ctrl+C 或点击页面右上角「退出服务」停止。\n")
    else:
        sys.stderr.write(f"bili-dl Web UI 局域网服务已启动：监听 {host}:{bound_port}\n")
        sys.stderr.write("已启用访问口令校验，输出目录锁定为配置默认目录。按 Ctrl+C 停止。\n")
    sys.stderr.flush()

    if open_browser and security.policy.loopback_only:
        webbrowser.open(launch_url)

    uv_server = uvicorn.Server(uvicorn.Config(app, host=host, port=bound_port, log_level="warning"))
    server_ref["srv"] = uv_server
    try:
        asyncio.run(uv_server.serve(sockets=[sock]))
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    return 0
