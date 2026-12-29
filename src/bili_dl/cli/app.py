"""Click root application with DefaultDownloadGroup and independent TUI dispatch."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path
from typing import Optional

import click

from .. import __version__
from ..core.errors import BiliError, InvalidReferenceError, UnsupportedTargetError
from ..targets import validate_video_target
from .commands.auth import auth_group
from .commands.comments import comments_cmd
from .commands.config import config_group
from .commands.cover import cover_cmd
from .commands.digest import digest_cmd
from .commands.download import download_cmd
from .commands.info import info_cmd
from .commands.search import search_cmd
from .commands.web import web_cmd
from .context import CliContext, common_options
from .presenter import EXIT_CANCELLED, EXIT_FAILED, EXIT_USAGE, exit_code_for_error

_GLOBAL_VALUE_OPTS = frozenset({"--config", "--session-dir", "--proxy"})
_GLOBAL_FLAG_OPTS = frozenset({"--no-color", "-q", "--quiet", "--json"})
_META_FLAGS = frozenset({"-h", "--help", "-V", "--version"})


class DefaultDownloadGroup(click.Group):
    """Click group that routes ``bili-dl [download-flags] <URL>`` cleanly to ``download``."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        rewritten = self._maybe_route_to_download(list(args))
        return super().parse_args(ctx, rewritten)

    def _maybe_route_to_download(self, args: list[str]) -> list[str]:
        index = 0
        while index < len(args):
            token = args[index]
            if token in _META_FLAGS:
                return args
            if token in _GLOBAL_FLAG_OPTS:
                index += 1
                continue
            if token in _GLOBAL_VALUE_OPTS:
                index += 2
                continue
            if any(token.startswith(f"{opt}=") for opt in _GLOBAL_VALUE_OPTS):
                index += 1
                continue
            if token in self.commands:
                return args
            if self._looks_like_download_shortcut(token):
                return [*args[:index], "download", *args[index:]]
            # Unrecognized bare word (e.g. typoed subcommand `comment` / `inf`):
            # let Click emit `No such command` instead of accidentally downloading!
            return args
        return args

    @staticmethod
    def _looks_like_download_shortcut(token: str) -> bool:
        if token.startswith("-"):
            return True
        try:
            validate_video_target(token)
            return True
        except UnsupportedTargetError:
            return True
        except InvalidReferenceError:
            return False


@click.group(
    cls=DefaultDownloadGroup,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=(
        "面向人与 AI Agent 的 B 站内容工具箱（本地 Web / 全屏 TUI / 脚本化 CLI / Python SDK）。\n\n"
        "\b\n"
        "常用示例：\n"
        "  bili-dl web                   启动本地图形 Web 界面\n"
        "  bili-dl                       打开全屏交互工作台 (TUI)\n"
        "  bili-dl auth login            扫码登录\n"
        "  bili-dl BV1ra411d7xU          快捷下载（等同 download）\n"
        "  bili-dl -a BV1ra411d7xU       仅提取音频（原流封装不二次转码）\n"
        "  bili-dl info BV1ra411d7xU     解析视频元数据与分 P\n"
        "  bili-dl cover BV1ra411d7xU    独立下载高清封面图\n"
        "  bili-dl digest BV1ra411d7xU   导出视频文稿（简介+时间轴字幕+精选热评）\n"
        "  bili-dl search <词/范围链接>  全站搜视频/UP 或提取合集/收藏夹/空间清单\n"
        "  bili-dl comments BV1ra411d7xU 导出主评论 / 完整回复树 JSON"
    ),
)
@click.version_option(
    __version__,
    "-V",
    "--version",
    prog_name="bili-dl",
    message="%(prog)s %(version)s",
)
@common_options
@click.pass_context
def cli(
    click_ctx: click.Context,
    config_path: Optional[Path],
    session_dir: Optional[Path],
    proxy: Optional[str],
    no_color: bool,
    quiet: bool,
    json_mode: bool,
) -> None:
    ctx = CliContext(
        config_path=config_path,
        session_dir=session_dir,
        proxy=proxy,
        no_color=no_color,
        quiet=quiet,
        json_mode=json_mode,
    )
    click_ctx.obj = ctx
    if click_ctx.invoked_subcommand is not None:
        return

    presenter = ctx.presenter()
    if json_mode or not sys.stdin.isatty():
        presenter.error("非交互模式请提供目标链接或子命令（例如 bili-dl download <URL>）。")
        raise SystemExit(EXIT_USAGE)

    # Lazy import keeps the independent TUI frontend out of CLI startup.
    from ..tui import run as run_tui

    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    code = run_tui(
        config=cfg,
        config_path=ctx.config_path,
        session_dir=ctx.session_dir,
        proxy=ctx.proxy,
        no_color=presenter.no_color,
    )
    raise SystemExit(code)


@cli.command("tui", help="显式打开全屏交互工作台 (TUI)。")
@common_options
@click.pass_obj
def tui_cmd(
    parent_ctx: CliContext,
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
    if not sys.stdin.isatty():
        presenter.error("交互菜单需要 TTY 终端。")
        raise SystemExit(EXIT_USAGE)

    from ..tui import run as run_tui

    try:
        cfg = ctx.load_config()
    except BiliError as exc:
        presenter.present_error(exc)
        raise SystemExit(exit_code_for_error(exc)) from None

    code = run_tui(
        config=cfg,
        config_path=ctx.config_path,
        session_dir=ctx.session_dir,
        proxy=ctx.proxy,
        no_color=presenter.no_color,
    )
    raise SystemExit(code)


cli.add_command(download_cmd)
cli.add_command(comments_cmd)
cli.add_command(info_cmd)
cli.add_command(cover_cmd)
cli.add_command(digest_cmd)
cli.add_command(search_cmd)
cli.add_command(web_cmd)
cli.add_command(auth_group)
cli.add_command(config_group)


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint compatible with ``pyproject.toml`` scripts and ``python -m bili_dl``."""
    try:
        cli.main(args=argv, prog_name="bili-dl", standalone_mode=False)
        return 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (EXIT_FAILED if exc.code else 0)
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except click.Abort:
        click.echo("[取消] 操作已中断", err=True)
        return EXIT_CANCELLED
    except KeyboardInterrupt:
        click.echo("[取消] 操作已中断", err=True)
        return EXIT_CANCELLED
    except Exception:
        click.echo("[错误] 发生未预期错误，堆栈如下：", err=True)
        traceback.print_exc(file=sys.stderr)
        click.echo(
            f"环境: bili-dl {__version__} | Python {sys.version.split()[0]} | {sys.platform}",
            err=True,
        )
        click.echo("请将完整堆栈提交至 https://github.com/Echoziness/bili-dl/issues", err=True)
        return EXIT_FAILED
