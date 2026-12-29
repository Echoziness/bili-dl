"""``bili-dl download`` command (and default target shortcut)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from ...core.errors import BiliError
from ...core.events import CancelToken
from ...core.models import (
    AudioCodecPreference,
    ConflictPolicy,
    MediaMode,
    QualityPreference,
    TaskRequest,
    VideoCodecPreference,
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


@click.command("download", help="下载视频、音频或字幕（支持单链接、多 P 与批量文件）。")
@click.argument("urls", nargs=-1, metavar="[URL ...]")
@click.option(
    "--batch",
    "batch_file",
    type=click.Path(path_type=Path),
    default=None,
    metavar="FILE",
    help="UTF-8 链接列表文件，每行一个目标（忽略空行和 # 注释，支持 # @dir: 自动建合集子目录）",
)
@click.option(
    "--flat",
    is_flag=True,
    default=False,
    help="忽略批量清单中的 # @dir: 子目录归档指令，直接输出到目标根目录",
)
@click.option("--all", "mode_flag", flag_value="all", help="视频 + 独立音频（默认）")
@click.option("-v", "--video", "mode_flag", flag_value="video", help="仅视频（保留声音）")
@click.option(
    "-a", "--audio", "mode_flag", flag_value="audio", help="仅音频（优先 M4A，无损整理容器）"
)
@click.option(
    "-s", "--subtitle", "mode_flag", flag_value="subtitle", help="仅字幕（UTF-8 BOM + CRLF SRT）"
)
@click.option(
    "-o",
    "--output-dir",
    type=click.Path(path_type=Path),
    default=None,
    metavar="DIR",
    help="视频 / 字幕输出目录",
)
@click.option(
    "--audio-dir",
    type=click.Path(path_type=Path),
    default=None,
    metavar="DIR",
    help="独立音频输出目录",
)
@click.option(
    "-p",
    "--parts",
    default=None,
    metavar="SPEC",
    help='指定分 P，如 "2"、"1-3,5" 或 "all"',
)
@click.option(
    "--conflict",
    type=click.Choice([c.value for c in ConflictPolicy]),
    default=None,
    help="文件冲突策略：skip（默认跳过）/ overwrite / rename",
)
@click.option("--overwrite", is_flag=True, default=False, help="等同 --conflict overwrite")
@click.option(
    "--quality",
    type=click.Choice([q.value for q in QualityPreference]),
    default=None,
    help="视频画质偏好（best / 4k / 1080p / 720p）",
)
@click.option(
    "--vcodec",
    type=click.Choice([c.value for c in VideoCodecPreference]),
    default=None,
    help="视频编码偏好（any / avc / hevc / av1）",
)
@click.option(
    "--acodec",
    type=click.Choice([c.value for c in AudioCodecPreference]),
    default=None,
    help="音频编码偏好（any / flac / aac）",
)
@click.option(
    "--format",
    "format_override",
    default=None,
    metavar="EXPR",
    help="高级：直接传入 yt-dlp 格式选择器",
)
@click.option(
    "--template", default=None, metavar="TPL", help='自定义命名模板，如 "{title} [{bvid}]"'
)
@click.option(
    "--sub-lang",
    "sub_langs",
    multiple=True,
    metavar="LAN",
    help="字幕语言偏好（可重复指定，如 --sub-lang zh-CN --sub-lang en-US）",
)
@click.option("--all-subs", is_flag=True, default=False, help="下载当前分 P 全部可用字幕轨")
@click.option(
    "--no-metadata",
    is_flag=True,
    default=False,
    help="不向下载的视频/音频容器写入标题、UP 主、发布时间等原生元数据",
)
@common_options
@click.pass_obj
def download_cmd(
    parent_ctx: CliContext,
    urls: tuple[str, ...],
    batch_file: Optional[Path],
    flat: bool,
    mode_flag: Optional[str],
    output_dir: Optional[Path],
    audio_dir: Optional[Path],
    parts: Optional[str],
    conflict: Optional[str],
    overwrite: bool,
    quality: Optional[str],
    vcodec: Optional[str],
    acodec: Optional[str],
    format_override: Optional[str],
    template: Optional[str],
    sub_langs: tuple[str, ...],
    all_subs: bool,
    no_metadata: bool,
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

    mode = MediaMode(mode_flag) if mode_flag else cfg.download.mode
    eff_conflict = (
        ConflictPolicy.OVERWRITE
        if overwrite
        else (ConflictPolicy(conflict) if conflict else cfg.download.conflict)
    )
    cancel = CancelToken()

    defaults = RequestDefaults(cfg)
    req: TaskRequest
    if mode == MediaMode.SUBTITLE:
        req = defaults.subtitle(
            output_dir=output_dir,
            languages=sub_langs,
            all_tracks=all_subs,
            conflict=eff_conflict,
            filename_template=template,
            parts=parts,
            subdir=subdir,
        )
    else:
        req = defaults.media(
            mode=mode,
            output_dir=output_dir,
            audio_dir=audio_dir,
            conflict=eff_conflict,
            quality=QualityPreference(quality) if quality else None,
            vcodec=VideoCodecPreference(vcodec) if vcodec else None,
            acodec=AudioCodecPreference(acodec) if acodec else None,
            format_override=format_override,
            filename_template=template,
            parts=parts,
            embed_metadata=not no_metadata,
            subdir=subdir,
        )

    with ctx.build_client(cfg) as client, sigint_to_cancel(cancel), presenter.progress_scope():
        if len(targets) == 1:
            res = client.run(targets[0], req, on_event=presenter.on_event, cancel=cancel)
            presenter.present_task_result(res)
            raise SystemExit(exit_code_for_result(res))
        batch = client.run_batch(targets, req, on_event=presenter.on_event, cancel=cancel)
        for item in batch.items:
            presenter.present_task_result(item)
        presenter.present_batch_result(batch)
        raise SystemExit(exit_code_for_result(batch))
