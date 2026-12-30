"""``bili-dl digest`` command: single-file AI & editor digest (metadata + subtitles + hot comments)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError
from ...core.events import CancelToken
from ...core.models import CommentDepth, CommentSort, ConflictPolicy, DigestFormat
from ...core.requests import RequestDefaults
from ..context import CliContext, common_options, load_batch_inputs
from ..presenter import (
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
)


@click.command(
    "digest",
    help=(
        "导出面向人与 AI 阅读的单文件视频文稿（简介 + 时间轴字幕 + 精选热评；默认 .md，可选 --format json）。\n\n"
        "\b\n"
        "评论采样档位（--comment-depth）：\n"
        "  none      不拉评论\n"
        "  brief     前 20 条热评，不展开楼中楼\n"
        "  standard  前 20 条热评 + 前 5 条各 5 条楼中楼（默认）\n"
        "  deep      前 50 条热评 + 前 15 条各 10 条楼中楼"
    ),
)
@click.argument("urls", nargs=-1, metavar="[URL ...]")
@click.option(
    "--batch",
    "batch_file",
    type=click.Path(path_type=Path),
    default=None,
    metavar="FILE",
    help="UTF-8 链接列表文件，批量导出视频文稿（支持 # @dir: 自动建合集子目录）",
)
@click.option(
    "--flat",
    is_flag=True,
    default=False,
    help="忽略批量清单中的 # @dir: 子目录归档指令，直接输出到目标根目录",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice([f.value for f in DigestFormat]),
    default=DigestFormat.MD.value,
    show_default=True,
    help="输出格式：md（默认，单后缀极简结构化文本）或 json（标准缩进 JSON）",
)
@click.option(
    "--comment-depth",
    type=click.Choice([d.value for d in CommentDepth]),
    default=CommentDepth.STANDARD.value,
    show_default=True,
    help="评论区采样深度：none / brief / standard / deep",
)
@click.option(
    "--comments",
    "comment_limit",
    type=int,
    default=None,
    metavar="N",
    help="可选覆盖主评论上限（0 表示不拉评论；全量导出请用 comments 子命令）",
)
@click.option(
    "--sort",
    "comment_sort",
    type=click.Choice([s.value for s in CommentSort]),
    default=CommentSort.HOT.value,
    show_default=True,
    help="评论排序：hot（热度）或 newest（最新）",
)
@click.option(
    "--lang",
    "languages",
    multiple=True,
    metavar="LANG",
    help="字幕语言偏好，可重复指定（如 --lang zh-CN --lang ai-zh）",
)
@click.option(
    "--all-subtitles",
    is_flag=True,
    default=False,
    help="包含全部可用字幕轨（默认取首选单轨）",
)
@click.option("-p", "--parts", default=None, metavar="SPEC", help='分 P 范围，如 "1-3" 或 "all"')
@click.option(
    "--stdout",
    "to_stdout",
    is_flag=True,
    default=False,
    help="直接输出视频文稿内容到 stdout（不写文件，方便管道传给 AI / Agent）",
)
@click.option(
    "-o",
    "--output-dir",
    type=click.Path(path_type=Path),
    default=None,
    metavar="DIR",
    help="视频文稿输出目录（默认 Documents/bili_docs）",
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
def digest_cmd(
    parent_ctx: CliContext,
    urls: tuple[str, ...],
    batch_file: Optional[Path],
    flat: bool,
    output_format: str,
    comment_depth: str,
    comment_limit: Optional[int],
    comment_sort: str,
    languages: tuple[str, ...],
    all_subtitles: bool,
    parts: Optional[str],
    to_stdout: bool,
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

    if comment_limit is not None and comment_limit < 0:
        presenter.error("--comments 必须是非负整数。")
        raise SystemExit(EXIT_USAGE)

    if comment_depth == CommentDepth.NONE.value and comment_limit is not None and comment_limit > 0:
        presenter.error("--comment-depth none 与正数 --comments 冲突，请移除其中一项。")
        raise SystemExit(EXIT_USAGE)

    if to_stdout and ctx.json_mode:
        presenter.error("--stdout 与 --json 事件流模式互斥，请二选一。")
        raise SystemExit(EXIT_USAGE)

    if to_stdout and batch_file is not None:
        presenter.error("--stdout 仅支持单个视频目标，不能与 --batch 同时使用。")
        raise SystemExit(EXIT_USAGE)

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

    if to_stdout and len(targets) > 1:
        presenter.error("--stdout 仅支持单个视频目标。")
        raise SystemExit(EXIT_USAGE)

    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    eff_format = DigestFormat(output_format)
    eff_depth = CommentDepth.NONE if comment_limit == 0 else CommentDepth(comment_depth)
    eff_conflict = (
        ConflictPolicy.OVERWRITE
        if overwrite
        else (ConflictPolicy(conflict) if conflict else cfg.download.conflict)
    )
    req = RequestDefaults(cfg).digest(
        output_dir=output_dir,
        output_format=eff_format,
        comment_depth=eff_depth,
        comment_sort=CommentSort(comment_sort),
        comment_limit=comment_limit,
        languages=languages,
        all_subtitle_tracks=all_subtitles,
        parts=parts,
        conflict=eff_conflict,
        filename_template=template,
        subdir=subdir,
    )
    cancel = CancelToken()

    if to_stdout:
        try:
            with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
                digest = client.build_digest(
                    targets[0], req, on_event=presenter.on_event, cancel=cancel
                )
        except BiliError as exc:
            presenter.present_error(exc)
            raise SystemExit(exit_code_for_error(exc)) from None
        click.echo(digest.format(eff_format))
        raise SystemExit(EXIT_OK)

    with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
        if len(targets) == 1:
            res = client.download_digest(
                targets[0], req, on_event=presenter.on_event, cancel=cancel
            )
            presenter.present_task_result(res)
            raise SystemExit(exit_code_for_result(res))
        batch = client.run_batch(targets, req, on_event=presenter.on_event, cancel=cancel)
        for item in batch.items:
            presenter.present_task_result(item)
        presenter.present_batch_result(batch)
        raise SystemExit(exit_code_for_result(batch))
