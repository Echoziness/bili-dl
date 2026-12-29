"""``bili-dl auth`` subcommands: login, status, logout."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click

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


@click.group("auth", help="管理 B 站独立登录会话（扫码登录、只读状态检查、退出登录）。")
def auth_group() -> None:
    pass


@auth_group.command("login", help="通过 B 站 App 扫码建立独立 Web 会话并启用每日自动续期。")
@click.option("--url-only", is_flag=True, default=False, help="仅输出扫码确认网址，不绘制二维码")
@click.option(
    "--qr-image",
    type=click.Path(path_type=Path),
    default=None,
    metavar="PNG",
    help="将登录二维码保存为 PNG 文件并输出确认网址（适合云端 AI 或无交互终端）",
)
@common_options
@click.pass_obj
def auth_login(
    parent_ctx: CliContext,
    url_only: bool,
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
    if not sys.stdin.isatty() and not (ctx.json_mode or url_only or qr_image is not None):
        presenter.error(
            "扫码登录需要交互终端，或使用 --qr-image PATH / --url-only / --json 进行非交互式登录。"
        )
        raise SystemExit(EXIT_USAGE)

    cancel = CancelToken()
    try:
        cfg = ctx.load_config()
        with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
            result = client.login_qr(
                on_session=lambda session: presenter.present_qr(
                    session.url, url_only=url_only, qr_image=qr_image
                ),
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
