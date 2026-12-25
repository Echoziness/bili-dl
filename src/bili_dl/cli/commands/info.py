"""``bili-dl info`` command: read-only video metadata & multi-part inspection."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError
from ...targets.resolver import VideoMeta
from ..context import CliContext, common_options
from ..presenter import EXIT_OK, exit_code_for_error


def _fmt_duration(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins:02d}:{secs:02d}"


def _fmt_count(value: Optional[int]) -> str:
    if value is None:
        return "-"
    if value >= 100_000_000:
        return f"{value / 100_000_000:.2f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def _render_human(meta: VideoMeta) -> str:
    lines = [
        f"标题：{meta.title}",
        f"标识：{meta.bvid} / av{meta.aid}  ({meta.canonical_url})",
    ]
    owner = f"{meta.owner_name} (UID {meta.owner_mid})" if meta.owner_mid else meta.owner_name
    if owner:
        lines.append(f"UP主：{owner}")
    meta_bits: list[str] = []
    if meta.tname:
        meta_bits.append(f"分区 {meta.tname}")
    if meta.pubdate is not None:
        pub = datetime.fromtimestamp(meta.pubdate, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
        meta_bits.append(f"发布 {pub}")
    if meta.duration_seconds is not None:
        meta_bits.append(f"时长 {_fmt_duration(meta.duration_seconds)}")
    if meta_bits:
        lines.append("信息：" + "  ·  ".join(meta_bits))
    if meta.stats is not None:
        s = meta.stats
        lines.append(
            "数据："
            f"播放 {_fmt_count(s.view)}  ·  点赞 {_fmt_count(s.like)}  ·  "
            f"投币 {_fmt_count(s.coin)}  ·  收藏 {_fmt_count(s.favorite)}  ·  "
            f"评论 {_fmt_count(s.reply)}  ·  弹幕 {_fmt_count(s.danmaku)}"
        )
    if meta.cover_url:
        lines.append(f"封面：{meta.cover_url}")
    if meta.description:
        snippet = meta.description.replace("\r\n", "\n").strip()
        if len(snippet) > 240:
            snippet = snippet[:240].rstrip() + "..."
        lines.append(f"简介：{snippet}")
    lines.append(f"分 P：共 {len(meta.pages)} P")
    for page in meta.pages[:20]:
        lines.append(f"  P{page.part:02d}  [{_fmt_duration(page.duration_seconds)}]  {page.title}")
    if len(meta.pages) > 20:
        lines.append(f"  ... 其余 {len(meta.pages) - 20} 个分 P 已省略")
    return "\n".join(lines)


@click.command("info", help="解析并查看 B 站视频元数据、互动统计与分 P 列表（支持 --json）。")
@click.argument("url", metavar="URL")
@click.option("-p", "--parts", default=None, metavar="SPEC", help='可选分 P 校验范围，如 "1-3"')
@common_options
@click.pass_obj
def info_cmd(
    parent_ctx: CliContext,
    url: str,
    parts: Optional[str],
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
            meta = client.resolve_video(url, parts=parts)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    if ctx.json_mode:
        click.echo(json.dumps(meta.to_dict(), ensure_ascii=False))
    else:
        click.echo(_render_human(meta))
    raise SystemExit(EXIT_OK)
