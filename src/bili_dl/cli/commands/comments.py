"""``bili-dl comments`` command (main comments, reply threads via --root, and batch)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError
from ...core.events import CancelToken
from ...core.models import (
    DEFAULT_COMMENT_LIMIT,
    DEFAULT_REPLY_LIMIT,
    CommentFields,
    CommentSort,
    ConflictPolicy,
)
from ...core.requests import RequestDefaults
from ..context import CliContext, common_options, load_batch_inputs
from ..presenter import (
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
)


@click.command("comments", help="导出主评论或指定楼中楼为原子 UTF-8 JSON（支持批量文件）。")
@click.argument("urls", nargs=-1, metavar="[URL ...]")
@click.option(
    "--batch",
    "batch_file",
    type=click.Path(path_type=Path),
    default=None,
    metavar="FILE",
    help="UTF-8 链接列表文件，批量导出多个视频主评论（支持 # @dir: 自动建合集子目录）",
)
@click.option(
    "--flat",
    is_flag=True,
    default=False,
    help="忽略批量清单中的 # @dir: 子目录归档指令，直接输出到目标根目录",
)
@click.option(
    "--root",
    "root_id",
    default=None,
    metavar="ROOT_ID",
    help="指定主评论 rpid_str，导出该主评论及其全部楼中楼（仅支持单目标）",
)
@click.option(
    "--with-replies",
    is_flag=True,
    default=False,
    help="完整回复树模式：抓主评论时自动拉取各条主评论的楼中楼（与 --root 互斥）",
)
@click.option(
    "--reply-limit",
    type=click.IntRange(min=0),
    default=DEFAULT_REPLY_LIMIT,
    show_default=True,
    metavar="N",
    help="完整回复树下每条主评论最多抓取的楼中楼条数（0 表示不限制）",
)
@click.option(
    "--sort",
    type=click.Choice([s.value for s in CommentSort]),
    default=None,
    help="主评论排序：newest（最新，默认）/ hot（热门）",
)
@click.option(
    "--limit",
    type=click.IntRange(min=0),
    default=DEFAULT_COMMENT_LIMIT,
    show_default=True,
    metavar="N",
    help="最多保存 N 条（0 表示不限；主评论含置顶，楼中楼含主评论本身）",
)
@click.option("--full", is_flag=True, default=False, help="保留原始字段（默认仅保留阅读所需字段）")
@click.option(
    "-o",
    "--output-dir",
    type=click.Path(path_type=Path),
    default=None,
    metavar="DIR",
    help="JSON 输出目录",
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
def comments_cmd(
    parent_ctx: CliContext,
    urls: tuple[str, ...],
    batch_file: Optional[Path],
    flat: bool,
    root_id: Optional[str],
    with_replies: bool,
    reply_limit: int,
    sort: Optional[str],
    limit: int,
    full: bool,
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

    if root_id is not None and with_replies:
        presenter.error("--with-replies 与 --root 不能同时使用。")
        raise SystemExit(EXIT_USAGE)

    if root_id is not None and len(targets) > 1:
        presenter.error("指定 --root 导出楼中楼时仅支持单个视频目标。")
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
    req = RequestDefaults(cfg).comments(
        output_dir=output_dir,
        root_id=root_id,
        sort=CommentSort(sort) if sort else None,
        limit=(None if limit == 0 else limit),
        fields=CommentFields.FULL if full else None,
        conflict=eff_conflict,
        filename_template=template,
        with_replies=with_replies,
        reply_limit=(None if reply_limit == 0 else reply_limit),
        subdir=subdir,
    )
    cancel = CancelToken()

    with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
        if len(targets) == 1:
            res = client.download_comments(
                targets[0], req, on_event=presenter.on_event, cancel=cancel
            )
            presenter.present_task_result(res)
            raise SystemExit(exit_code_for_result(res))
        batch = client.run_batch(targets, req, on_event=presenter.on_event, cancel=cancel)
        for item in batch.items:
            presenter.present_task_result(item)
        presenter.present_batch_result(batch)
        raise SystemExit(exit_code_for_result(batch))
