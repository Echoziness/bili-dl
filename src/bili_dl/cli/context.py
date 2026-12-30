"""Shared CLI context and Click decorators for global options."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, TypeVar

import click

from ..client import BiliClient
from ..core.config import AppConfig, load_config
from ..core.paths import default_config_file
from ..targets.resolver import read_batch_manifest
from .presenter import CliPresenter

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
