"""``bili-dl config`` subcommands: init, show, path."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click

from ...core.config import AppConfig, dump_config_toml, proxy_display_label, write_config
from ...core.errors import BiliError
from ...core.paths import default_config_file, expand_path
from ..context import CliContext, common_options
from ..presenter import EXIT_OK, exit_code_for_error


@click.group("config", help="初始化、查看或定位 bili-dl 配置文件（config.toml）。")
def config_group() -> None:
    pass


@config_group.command("path", help="输出当前生效的默认配置文件路径与会话目录。")
@common_options
@click.pass_obj
def config_path_cmd(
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
    resolved_cfg = expand_path(ctx.config_path) if ctx.config_path else default_config_file()
    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    payload = {
        "config_file": str(resolved_cfg),
        "config_exists": resolved_cfg.is_file(),
        "session_dir": str(cfg.resolved_session_dir(ctx.session_dir)),
        "output_dir": str(cfg.resolved_output_dir()),
        "audio_dir": str(cfg.resolved_audio_dir()),
        "doc_dir": str(cfg.resolved_doc_dir()),
    }
    if ctx.json_mode:
        presenter.emit_json(payload)
    else:
        for key, value in payload.items():
            sys.stdout.write(f"{key}: {value}\n")
    raise SystemExit(EXIT_OK)


@config_group.command("show", help="显示合并后的当前有效配置（自动隐藏代理认证信息）。")
@common_options
@click.pass_obj
def config_show_cmd(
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
        resolved_proxy = cfg.resolved_proxy(ctx.proxy)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    if ctx.json_mode:
        presenter.emit_json(
            {
                "version": cfg.version,
                "paths": {
                    "output_dir": str(cfg.resolved_output_dir()),
                    "audio_dir": str(cfg.resolved_audio_dir()),
                    "doc_dir": str(cfg.resolved_doc_dir()),
                    "session_dir": str(cfg.resolved_session_dir(ctx.session_dir)),
                },
                "network": {
                    "proxy": proxy_display_label(resolved_proxy),
                    "timeout": cfg.network.timeout,
                },
                "download": {
                    "mode": cfg.download.mode.value,
                    "conflict": cfg.download.conflict.value,
                    "quality": cfg.download.quality.value,
                    "vcodec": cfg.download.vcodec.value,
                    "acodec": cfg.download.acodec.value,
                    "filename_template": cfg.download.filename_template,
                },
                "subtitles": {"languages": list(cfg.subtitles.languages)},
                "comments": {
                    "sort": cfg.comments.sort.value,
                    "fields": cfg.comments.fields.value,
                },
            }
        )
    else:
        sys.stdout.write(dump_config_toml(cfg, strip_proxy_auth=True))
    raise SystemExit(EXIT_OK)


@config_group.command("init", help="生成一份新的默认 config.toml（默认不覆盖已有文件）。")
@click.option(
    "--path",
    "target_path",
    type=click.Path(path_type=Path),
    default=None,
    metavar="FILE",
    help="目标文件路径（默认为系统配置目录下的 config.toml）",
)
@click.option("--force", is_flag=True, default=False, help="允许覆盖已存在的配置文件")
@common_options
@click.pass_obj
def config_init_cmd(
    parent_ctx: CliContext,
    target_path: Optional[Path],
    force: bool,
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
    destination = (
        expand_path(target_path)
        if target_path is not None
        else (expand_path(ctx.config_path) if ctx.config_path else default_config_file())
    )
    try:
        written = write_config(destination, AppConfig(), overwrite=force)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    if ctx.json_mode:
        presenter.emit_json({"event": "config_init", "path": str(written)})
    else:
        presenter.ok(f"已创建配置文件：{written}")
    raise SystemExit(EXIT_OK)
