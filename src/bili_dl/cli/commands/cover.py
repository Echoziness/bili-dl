"""``bili-dl cover`` command: standalone high-resolution cover image downloader."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...core.models import ConflictPolicy
from ...core.requests import RequestDefaults
from ..context import (
    CliContext,
    common_options,
    execute_cli_tasks,
    load_cli_config,
    resolve_cli_targets,
    resolve_conflict,
)


@click.command("cover", help="独立小工具：下载 B 站视频高清封面图（支持批量文件）。")
@click.argument("urls", nargs=-1, metavar="[URL ...]")
@click.option(
    "--batch",
    "batch_file",
    type=click.Path(path_type=Path),
    default=None,
    metavar="FILE",
    help="UTF-8 链接列表文件，批量保存多个视频封面（支持 # @dir: 自动建合集子目录）",
)
@click.option(
    "--flat",
    is_flag=True,
    default=False,
    help="忽略批量清单中的 # @dir: 子目录归档指令，直接输出到目标根目录",
)
@click.option(
    "-o",
    "--output-dir",
    type=click.Path(path_type=Path),
    default=None,
    metavar="DIR",
    help="封面图输出目录",
)
@click.option(
    "--conflict",
    type=click.Choice([c.value for c in ConflictPolicy]),
    default=None,
    help="文件冲突策略：skip / overwrite / rename",
)
@click.option("--overwrite", is_flag=True, default=False, help="等同 --conflict overwrite")
@click.option("--template", default=None, metavar="TPL", help="自定义文件名前缀模板")
@common_options
@click.pass_obj
def cover_cmd(
    parent_ctx: CliContext,
    urls: tuple[str, ...],
    batch_file: Optional[Path],
    flat: bool,
    output_dir: Optional[Path],
    conflict: Optional[str],
    overwrite: bool,
    template: Optional[str],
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

    targets, subdir = resolve_cli_targets(presenter, urls, batch_file, flat=flat)
    cfg = load_cli_config(ctx, presenter)
    req = RequestDefaults(cfg).cover(
        output_dir=output_dir,
        conflict=resolve_conflict(cfg, conflict, overwrite=overwrite),
        filename_template=template,
        subdir=subdir,
    )
    execute_cli_tasks(ctx, presenter, cfg, targets, req)
