"""``bili-dl web`` command: launch the thin local Web UI lazily."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError, ErrorCode
from ..context import CliContext, common_options
from ..presenter import EXIT_FAILED, EXIT_USAGE, exit_code_for_error


@click.command(
    "web",
    help=(
        "启动本地轻量 Web 界面（支持高清封面预览、视频文稿阅读与一键复制、大号二维码扫码）。\n\n"
        "\b\n"
        "安全说明：\n"
        "  默认仅监听 127.0.0.1 随机端口并使用启动令牌自动登录浏览器。\n"
        "  若需手机局域网访问（--host 0.0.0.0），必须同时通过 --password 或\n"
        "  BILI_DL_WEB_PASSWORD 设置访问口令，且输出目录自动锁定为默认目录。"
    ),
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="监听地址（默认 127.0.0.1；局域网访问请设为 0.0.0.0 并配置口令）",
)
@click.option(
    "--port",
    type=int,
    default=None,
    help="监听端口（本机默认随机空闲端口，局域网默认 8765）",
)
@click.option(
    "--password",
    default=None,
    help="访问口令（也可用环境变量 BILI_DL_WEB_PASSWORD；局域网监听必填）",
)
@click.option(
    "--no-open",
    is_flag=True,
    default=False,
    help="启动后不自动打开系统默认浏览器",
)
@click.option(
    "--app",
    "app_mode",
    is_flag=True,
    default=False,
    help="以独立桌面窗口模式启动（需安装可选依赖 [desktop] / pywebview）",
)
@common_options
@click.pass_obj
def web_cmd(
    parent_ctx: CliContext,
    host: str,
    port: Optional[int],
    password: Optional[str],
    no_open: bool,
    app_mode: bool,
    config_path: Optional[Path],
    session_dir: Optional[Path],
    proxy: Optional[str],
    no_color: bool,
    quiet: bool,
    json_mode: bool,
) -> None:
    ctx = parent_ctx.merge_overrides(
        config_path=config_path,
        session_dir=session_dir,
        proxy=proxy,
        no_color=no_color,
        quiet=quiet,
        json_mode=json_mode,
    )
    presenter = ctx.presenter()

    if app_mode:
        if host != "127.0.0.1" or port is not None or password is not None or no_open:
            presenter.error(
                "--app 桌面模式不支持与 --host、--port、--password 或 --no-open 同时使用。"
            )
            raise SystemExit(EXIT_USAGE)
    elif port is not None and not (0 <= port <= 65535):
        presenter.error("--port 必须是 0 到 65535 之间的整数。")
        raise SystemExit(EXIT_USAGE)

    if ctx.json_mode:
        presenter.error("Web 界面模式不支持 --json 输出。", code=ErrorCode.USAGE_ERROR)
        raise SystemExit(EXIT_USAGE)

    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    effective_password = (
        password if password is not None else os.environ.get("BILI_DL_WEB_PASSWORD")
    )

    if app_mode:
        from ...web.desktop import run_desktop

        try:
            code = run_desktop(
                config=cfg,
                config_path=ctx.config_path,
                session_dir=ctx.session_dir,
                proxy=ctx.proxy,
                single_instance=True,
            )
        except BiliError as exc:
            presenter.present_error(exc)
            raise SystemExit(exit_code_for_error(exc)) from None
        raise SystemExit(code)

    # Lazy import keeps the Web UI completely out of normal CLI startup.
    from ...web import run_web

    try:
        code = run_web(
            config=cfg,
            config_path=ctx.config_path,
            session_dir=ctx.session_dir,
            proxy=ctx.proxy,
            host=host,
            port=port,
            password=effective_password,
            open_browser=not no_open,
        )
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    except OSError as exc:
        presenter.error(f"无法启动 Web 服务：{exc}", code=ErrorCode.NETWORK_ERROR)
        raise SystemExit(EXIT_FAILED) from None

    raise SystemExit(code)
