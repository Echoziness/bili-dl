"""``bili-dl list`` command: export a Bilibili video list into a ``--batch`` manifest."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...content.lists import render_batch_manifest
from ...core.errors import BiliError
from ...core.events import CancelToken
from ...core.models import DEFAULT_LIST_MAX_ITEMS, MAX_LIST_LIMIT, ConflictPolicy
from ...core.requests import RequestDefaults
from ..context import CliContext, common_options
from ..presenter import (
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
)


@click.command(
    "list",
    help=(
        "提取合集、系列、收藏夹、稍后再看或 UP 主投稿为带注释的批量清单 (.txt)。\n\n"
        "\b\n"
        "生成的文件可直接传给 download / comments / digest 的 --batch；\n"
        "也可以加 --stdout 直接输出，方便管道或 AI Agent 先筛选再提取。"
    ),
)
@click.argument("url", metavar="URL")
@click.option(
    "--max",
    "max_items",
    type=int,
    default=DEFAULT_LIST_MAX_ITEMS,
    show_default=True,
    metavar="N",
    help=f"最多提取条数（1-{MAX_LIST_LIMIT}）",
)
@click.option(
    "--stdout", "to_stdout", is_flag=True, default=False, help="直接输出清单到 stdout（不写文件）"
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(path_type=Path),
    default=None,
    metavar="PATH",
    help="输出文件路径（.txt）或输出目录",
)
@click.option(
    "--conflict",
    type=click.Choice([c.value for c in ConflictPolicy]),
    default=None,
    help="文件冲突策略：skip / overwrite / rename",
)
@click.option("--overwrite", is_flag=True, default=False, help="等同 --conflict overwrite")
@common_options
@click.pass_obj
def list_cmd(
    parent_ctx: CliContext,
    url: str,
    max_items: int,
    to_stdout: bool,
    output_path: Optional[Path],
    conflict: Optional[str],
    overwrite: bool,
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

    if not (1 <= max_items <= MAX_LIST_LIMIT):
        presenter.error(f"--max 必须是 1 到 {MAX_LIST_LIMIT} 之间的整数。")
        raise SystemExit(EXIT_USAGE)
    if to_stdout and (ctx.json_mode or output_path is not None):
        presenter.error("--stdout 不能与 --json 或 -o/--output 同时使用。")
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
    is_file = (
        output_path is not None
        and output_path.suffix.lower() == ".txt"
        and not output_path.is_dir()
    )
    req = RequestDefaults(cfg).list(
        output_dir=None if is_file else output_path,
        output_file=output_path if is_file else None,
        max_items=max_items,
        conflict=eff_conflict,
    )
    cancel = CancelToken()

    if to_stdout:
        try:
            with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
                vlist = client.fetch_list(url, req, on_event=presenter.on_event, cancel=cancel)
        except BiliError as exc:
            presenter.present_error(exc)
            raise SystemExit(exit_code_for_error(exc)) from None
        click.echo(render_batch_manifest(vlist), nl=False)
        raise SystemExit(EXIT_OK)

    with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
        res = client.export_list(url, req, on_event=presenter.on_event, cancel=cancel)
        presenter.present_task_result(res)
        raise SystemExit(exit_code_for_result(res))
