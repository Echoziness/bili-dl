"""``bili-dl auth`` subcommands: login, qr-init, qr-complete, status, logout."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click

from ...auth.qr import DEFAULT_QR_COMPLETE_WAIT, QR_MAX_POLLS
from ...core.errors import BiliError
from ...core.events import CancelToken
from ..context import CliContext, common_options
from ..presenter import (
    EXIT_AUTH,
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    sigint_to_cancel,
)


def _is_interactive_tty() -> bool:
    return sys.stdin.isatty()


@click.group(
    "auth", help="管理 B 站独立登录会话（交互扫码、无阻塞两段式登录、状态检查、退出登录）。"
)
def auth_group() -> None:
    pass


@auth_group.command(
    "login",
    help=(
        "交互式终端扫码登录（单步等待扫码，需交互终端）。\n\n"
        "无交互或云端 AI 环境请使用无阻塞两段式命令：\n\n"
        "  1) bili-dl --json auth qr-init --qr-image ./qr.png\n\n"
        "  2) bili-dl --json auth qr-complete <qrcode_key>"
    ),
)
@click.option("--url-only", is_flag=True, default=False, help="仅输出扫码确认网址，不绘制二维码")
@common_options
@click.pass_obj
def auth_login(
    parent_ctx: CliContext,
    url_only: bool,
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
    if not _is_interactive_tty():
        presenter.error(
            "交互式扫码登录需要终端；无交互或云端环境请改用无阻塞两段式登录：\n"
            "  1) bili-dl --json auth qr-init --qr-image ./qr.png\n"
            "  2) bili-dl --json auth qr-complete <qrcode_key>"
        )
        raise SystemExit(EXIT_USAGE)

    cancel = CancelToken()
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
            result = client.login_qr(
                on_session=lambda session: presenter.present_qr(session.url, url_only=url_only),
                on_scanned=presenter.present_qr_scanned,
                cancel=cancel,
            )
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    presenter.present_login_result(result)
    raise SystemExit(EXIT_OK)


@auth_group.command(
    "qr-init",
    help="两段式无阻塞登录①：申请登录二维码（可选保存 PNG）并立即返回 url 与 qrcode_key。",
)
@click.option(
    "--qr-image",
    type=click.Path(path_type=Path),
    default=None,
    metavar="PNG",
    help="将登录二维码保存为标准 PNG 文件（适合云端 AI 或无交互环境）",
)
@common_options
@click.pass_obj
def auth_qr_init(
    parent_ctx: CliContext,
    qr_image: Optional[Path],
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
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client:
            session = client.start_qr_login()
        presenter.present_qr_init(session, qr_image=qr_image)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    raise SystemExit(EXIT_OK)


@auth_group.command(
    "qr-complete",
    help="两段式无阻塞登录②：凭 qr-init 返回的 qrcode_key 换取会话并落盘。",
)
@click.argument("qrcode_key")
@click.option(
    "--wait",
    "wait_seconds",
    type=click.IntRange(0, QR_MAX_POLLS),
    default=int(DEFAULT_QR_COMPLETE_WAIT),
    show_default=True,
    metavar="SEC",
    help=f"最多等待确认秒数（0-{QR_MAX_POLLS}，0 表示单次瞬检）",
)
@common_options
@click.pass_obj
def auth_qr_complete(
    parent_ctx: CliContext,
    qrcode_key: str,
    wait_seconds: int,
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
    cancel = CancelToken()
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
            result = client.complete_qr_login(
                qrcode_key,
                wait_seconds=float(wait_seconds),
                on_scanned=presenter.present_qr_scanned,
                cancel=cancel,
            )
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    presenter.present_login_result(result)
    raise SystemExit(EXIT_OK)


@auth_group.command("status", help="只读查询当前登录账号与续期状态（绝不触发续期或扫码）。")
@common_options
@click.pass_obj
def auth_status(
    parent_ctx: CliContext,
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
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client:
            status = client.auth_status()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    presenter.present_auth_status(status)
    raise SystemExit(EXIT_OK if status.logged_in else EXIT_AUTH)


@auth_group.command("logout", help="吊销远端登录会话并清除本地会话文件（session.json）。")
@common_options
@click.pass_obj
def auth_logout(
    parent_ctx: CliContext,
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
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client:
            result = client.logout()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    if json_mode:
        presenter.emit_json({"event": "logout", "ok": True, **result.to_dict()})
    else:
        for warn in result.warnings:
            presenter.warn(warn.message)
        if result.remote_revoked:
            presenter.ok("已吊销远端会话并清除本地登录文件。")
        else:
            presenter.ok("已清除本地登录会话。")
    raise SystemExit(EXIT_OK)
