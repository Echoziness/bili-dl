"""Shared CLI context and Click decorators for global options."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn, Optional, TypeVar

import click

from ..client import BiliClient
from ..core.config import AppConfig, load_config
from ..core.errors import BiliError
from ..core.events import CancelToken
from ..core.models import BatchResult, ConflictPolicy, TaskRequest
from ..core.paths import default_config_file
from ..targets.resolver import read_batch_manifest
from .presenter import (
    EXIT_OK,
    EXIT_USAGE,
    CliPresenter,
    exit_code_for_error,
    exit_code_for_result,
    sigint_to_cancel,
)

F = TypeVar("F", bound=Callable[..., Any])


@dataclass
class CliContext:
    config_path: Optional[Path] = None
    session_dir: Optional[Path] = None
    proxy: Optional[str] = None
    no_color: bool = False
    quiet: bool = False
    json_mode: bool = False

    def load_config(self) -> AppConfig:
        return load_config(self.config_path or default_config_file())

    def presenter(self) -> CliPresenter:
        return CliPresenter(
            no_color=self.no_color,
            quiet=self.quiet,
            json_mode=self.json_mode,
        )

    def build_client(self, config: Optional[AppConfig] = None) -> BiliClient:
        cfg = config if config is not None else self.load_config()
        return BiliClient(
            config=cfg,
            proxy=self.proxy,
            session_dir=self.session_dir,
        )

    def merge_overrides(
        self,
        *,
        config_path: Optional[Path] = None,
        session_dir: Optional[Path] = None,
        proxy: Optional[str] = None,
        no_color: bool = False,
        quiet: bool = False,
        json_mode: bool = False,
    ) -> CliContext:
        return CliContext(
            config_path=config_path if config_path is not None else self.config_path,
            session_dir=session_dir if session_dir is not None else self.session_dir,
            proxy=proxy if proxy is not None else self.proxy,
            no_color=self.no_color or no_color,
            quiet=self.quiet or quiet,
            json_mode=self.json_mode or json_mode,
        )


def common_options(func: F) -> F:
    """Attach global flags so they work consistently both before and after subcommands."""
    options = [
        click.option(
            "--config",
            "config_path",
            type=click.Path(path_type=Path),
            default=None,
            metavar="FILE",
            help="读取指定 TOML 配置文件",
        ),
        click.option(
            "--session-dir",
            type=click.Path(path_type=Path),
            default=None,
            metavar="DIR",
            help="指定会话文件（session.json）存储目录",
        ),
        click.option(
            "--proxy",
            default=None,
            metavar="URL",
            help='指定代理（支持 http/https/socks5）；--proxy "" 明确直连',
        ),
        click.option(
            "--no-color",
            is_flag=True,
            default=False,
            help="禁用彩色输出（同时遵循 NO_COLOR 与 TERM=dumb）",
        ),
        click.option(
            "-q",
            "--quiet",
            is_flag=True,
            default=False,
            help="减少常规进度与提示输出",
        ),
        click.option(
            "--json",
            "json_mode",
            is_flag=True,
            default=False,
            help="向 stdout 输出结构化 JSON（只读查询为单对象，任务/登录为 NDJSON 事件流）",
        ),
    ]
    for opt in reversed(options):
        func = opt(func)
    return func


def is_interactive_tty() -> bool:
    """Return ``True`` only when stdin is a real interactive terminal (not ``TERM=dumb``)."""
    return sys.stdin.isatty() and os.environ.get("TERM") != "dumb"


def load_batch_inputs(
    urls: Sequence[str], batch_file: Optional[Path], *, flat: bool
) -> tuple[list[str], Optional[str]]:
    """Combine CLI positional URLs with an optional ``--batch`` manifest and ``# @dir:``."""
    targets = list(urls)
    subdir: Optional[str] = None
    if batch_file is not None:
        manifest = read_batch_manifest(batch_file)
        targets.extend(manifest.targets)
        if not flat:
            subdir = manifest.subdir
    return targets, subdir


def resolve_cli_targets(
    presenter: CliPresenter,
    urls: Sequence[str],
    batch_file: Optional[Path],
    *,
    flat: bool,
) -> tuple[list[str], Optional[str]]:
    """Load positional + ``--batch`` targets, handling empty inputs and manifest errors uniformly."""
    try:
        targets, subdir = load_batch_inputs(urls, batch_file, flat=flat)
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    if not targets:
        if batch_file is not None:
            if presenter.json_mode:
                presenter.present_batch_result(BatchResult(items=()))
            else:
                presenter.warn("批量文件中没有有效链接。")
            raise SystemExit(EXIT_OK)
        presenter.error("请提供至少一个视频链接、BV/AV 号或 --batch 文件。")
        raise SystemExit(EXIT_USAGE)
    return targets, subdir


def load_cli_config(ctx: CliContext, presenter: CliPresenter) -> AppConfig:
    """Load ``AppConfig`` or present a typed error and exit with its mapped status code."""
    try:
        return ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None


def resolve_conflict(cfg: AppConfig, conflict: Optional[str], *, overwrite: bool) -> ConflictPolicy:
    """Resolve effective conflict policy from ``--overwrite`` / ``--conflict`` / config default."""
    if overwrite:
        return ConflictPolicy.OVERWRITE
    if conflict:
        return ConflictPolicy(conflict)
    return cfg.download.conflict


def execute_cli_tasks(
    ctx: CliContext,
    presenter: CliPresenter,
    cfg: AppConfig,
    targets: Sequence[str],
    req: TaskRequest,
) -> NoReturn:
    """Run one or more typed SDK tasks through ``BiliClient`` and exit with the mapped code."""
    cancel = CancelToken()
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
