"""``bili-dl search`` command: unified Bilibili search and container discovery."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.table import Table

from ...content.search import CollectionItem, SearchResult, UserItem, VideoItem
from ...core.errors import BiliError, InvalidReferenceError
from ...core.events import CancelToken
from ...core.models import (
    ConflictPolicy,
    SearchSort,
    SearchType,
)
from ...core.requests import RequestDefaults
from ...targets.query import parse_scope, parse_user_input
from ...targets.resolver import is_short_link
from ..context import CliContext, common_options
from ..presenter import (
    EXIT_OK,
    EXIT_USAGE,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
)


def _fmt_dur(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _fmt_num(val: Optional[int]) -> str:
    if val is None:
        return "-"
    if val >= 100_000_000:
        return f"{val / 100_000_000:.2f}亿"
    if val >= 10_000:
        return f"{val / 10_000:.1f}万"
    return str(val)


def _resolve_query_and_scope(
    query_or_scope: Optional[str], scope_opt: Optional[str]
) -> tuple[Optional[str], str]:
    if scope_opt is not None and scope_opt.strip():
        return scope_opt.strip(), (query_or_scope or "").strip()
    raw = (query_or_scope or "").strip()
    if not raw:
        return None, ""
    if is_short_link(raw):
        return raw, ""
    parsed = parse_user_input(raw)
    if parsed.kind == "scope":
        return parsed.target, ""
    if parsed.kind == "query":
        return None, parsed.target
    if parsed.kind == "video":
        raise InvalidReferenceError(
            "检测到单个视频链接/BV 号；查询单视频请使用 bili-dl info / download / digest"
        )
    # Surface the exact UnsupportedTargetError / InvalidReferenceError for URL inputs (e.g. bangumi).
    parse_scope(raw, allow_bare_uid=False)
    return None, raw


def _render_table(result: SearchResult, *, no_color: bool) -> None:
    console = Console(file=sys.stdout, no_color=no_color, highlight=False)
    subtitle = f"共 {len(result.items)} 条"
    if result.total_count is not None:
        subtitle += f" / 总计 {result.total_count}"
    if result.truncated:
        subtitle += "（已截断）"

    table = Table(title=f"{result.title}（{subtitle}）", show_lines=False)
    if result.result_kind == SearchType.USER:
        table.add_column("#", justify="right", style="dim")
        table.add_column("UID", style="cyan")
        table.add_column("UP 主", style="bold")
        table.add_column("粉丝", justify="right")
        table.add_column("投稿", justify="right")
        table.add_column("简介")
        for idx, item in enumerate(result.items, 1):
            if isinstance(item, UserItem):
                table.add_row(
                    str(idx),
                    str(item.mid),
                    item.uname,
                    _fmt_num(item.fans),
                    _fmt_num(item.videos),
                    item.sign[:48],
                )
    elif result.result_kind == SearchType.COLLECTION:
        table.add_column("#", justify="right", style="dim")
        table.add_column("类型", style="cyan")
        table.add_column("视频数", justify="right")
        table.add_column("标题", style="bold")
        table.add_column("范围链接")
        for idx, item in enumerate(result.items, 1):
            if isinstance(item, CollectionItem):
                kind_lbl = "合集" if item.kind == "collection" else "系列"
                table.add_row(
                    str(idx),
                    kind_lbl,
                    str(item.total_count) if item.total_count is not None else "-",
                    item.title,
                    item.canonical_url,
                )
    else:
        table.add_column("#", justify="right", style="dim")
        table.add_column("BV 号", style="cyan")
        table.add_column("时长", justify="right")
        table.add_column("播放", justify="right")
        table.add_column("UP 主")
        table.add_column("标题", style="bold")
        for idx, item in enumerate(result.items, 1):
            if isinstance(item, VideoItem):
                bvid_txt = f"[已失效] {item.bvid}" if item.invalid else item.bvid
                table.add_row(
                    str(idx),
                    bvid_txt,
                    _fmt_dur(item.duration_seconds),
                    _fmt_num(item.play_count),
                    item.owner_name or "-",
                    item.title,
                )
    console.print(table)


@click.command(
    "search",
    help=(
        "统一检索 B 站全站视频 / UP 主，或提取 UP 空间、合集、系列、收藏夹与稍后再看。\n\n"
        "\b\n"
        "常用示例：\n"
        '  bili-dl search "生成式软件工程"                  全站搜索视频（默认 20 条）\n'
        '  bili-dl search "蒋炎岩" --type user              搜索 UP 主\n'
        "  bili-dl search --in 202224425 --type collection  查看该 UP 的全部合集/系列\n"
        '  bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --manifest\n'
        '  bili-dl search "第3讲" --in ml123456 -o list.txt 范围内筛选并导出批量清单'
    ),
)
@click.argument("query_or_scope", required=False, default=None, metavar="[QUERY_OR_SCOPE]")
@click.option(
    "--in",
    "scope_opt",
    default=None,
    metavar="SCOPE",
    help="限定检索范围（合集/系列/收藏夹/稍后再看/UP 空间 URL、ml<id>、watchlater 或 UP UID）",
)
@click.option(
    "--type",
    "result_type",
    type=click.Choice([t.value for t in SearchType]),
    default=None,
    help="结果类型：video（默认）/ user（全站搜 UP）/ collection（UP 合集总览）",
)
@click.option(
    "--sort",
    type=click.Choice([s.value for s in SearchSort]),
    default=SearchSort.DEFAULT.value,
    show_default=True,
    help="排序方式：default / newest / views / favorites",
)
@click.option(
    "--max",
    "max_items",
    type=int,
    default=None,
    metavar="N",
    help="最多返回条数（全站默认 20 上限 100；范围内默认 100 上限 1000）",
)
@click.option(
    "--manifest",
    is_flag=True,
    default=False,
    help="直接输出带注释的 --batch 清单到 stdout（仅视频结果，含 # @dir: 归档头）",
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(path_type=Path),
    default=None,
    metavar="PATH",
    help="将视频结果导出为批量清单文件（.txt）或指定输出目录（默认 Documents/bili_docs）",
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
def search_cmd(
    parent_ctx: CliContext,
    query_or_scope: Optional[str],
    scope_opt: Optional[str],
    result_type: Optional[str],
    sort: str,
    max_items: Optional[int],
    manifest: bool,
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

    try:
        scope, keyword = _resolve_query_and_scope(query_or_scope, scope_opt)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None
    if not scope and not keyword:
        presenter.error("请提供搜索关键词，或提供合集/收藏夹/UP 空间范围链接（或 --in SCOPE）。")
        raise SystemExit(EXIT_USAGE)
    if manifest and (ctx.json_mode or output_path is not None):
        presenter.error("--manifest 不能与 --json 或 -o/--output 同时使用。")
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
    req = RequestDefaults(cfg).search(
        scope=scope,
        keyword=keyword,
        search_type=SearchType(result_type) if result_type else None,
        sort=SearchSort(sort),
        max_items=max_items,
        output_dir=None if is_file else output_path,
        output_file=output_path if is_file else None,
        conflict=eff_conflict,
    )
    cancel = CancelToken()

    if output_path is not None:
        with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
            res = client.export_search(req, on_event=presenter.on_event, cancel=cancel)
            presenter.present_task_result(res)
            raise SystemExit(exit_code_for_result(res))

    try:
        with ctx.build_client(cfg) as client, sigint_to_cancel(cancel):
            result = client.search(req, on_event=presenter.on_event, cancel=cancel)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    if manifest:
        try:
            rendered = result.to_manifest(
                note=result.warnings[0].message if result.warnings else None
            )
        except BiliError as exc:
            presenter.present_error(exc)
            raise SystemExit(exit_code_for_error(exc)) from None
        click.echo(rendered, nl=False)
        raise SystemExit(EXIT_OK)

    if ctx.json_mode:
        presenter.emit_json(result.to_dict())
        raise SystemExit(EXIT_OK)

    for warn in result.warnings:
        presenter.warn(warn.message)
    _render_table(result, no_color=presenter.no_color)
    raise SystemExit(EXIT_OK)
