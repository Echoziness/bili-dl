"""``bili-dl cover`` command: standalone high-resolution cover image downloader."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError
from ...core.events import CancelToken
from ...core.models import ConflictPolicy
from ...core.requests import RequestDefaults
from ..context import CliContext, common_options, load_batch_inputs
from ..presenter import (
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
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

    try:
        targets, subdir = load_batch_inputs(urls, batch_file, flat=flat)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    if not targets:
        if batch_file is not None:
            presenter.warn("批量文件中没有有效链接。")
            raise SystemExit(EXIT_OK)
        presenter.error("请提供至少一个视频链接、BV/AV 号或 --batch 文件。")
        raise SystemExit(EXIT_USAGE)

    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    eff_conflict = (
        ConflictPolicy.OVERWRITE
        if overwrite
        else (ConflictPolicy(conflict) if conflict else cfg.download.conflict)
    )
    req = RequestDefaults(cfg).cover(
        output_dir=output_dir,
        conflict=eff_conflict,
        filename_template=template,
        subdir=subdir,
    )
    cancel = CancelToken()

    with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
        if len(targets) == 1:
            res = client.download_cover(targets[0], req, on_event=presenter.on_event, cancel=cancel)
            presenter.present_task_result(res)
            raise SystemExit(exit_code_for_result(res))
        batch = client.run_batch(targets, req, on_event=presenter.on_event, cancel=cancel)
        for item in batch.items:
            presenter.present_task_result(item)
        presenter.present_batch_result(batch)
        raise SystemExit(exit_code_for_result(batch))
