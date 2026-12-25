"""Independent lightweight guided interactive frontend consuming only BiliClient."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from pathlib import Path
from typing import Optional

from .. import __version__
from ..client import BiliClient
from ..core.config import (
    AppConfig,
    DownloadDefaults,
    NetworkConfig,
    PathsConfig,
    proxy_display_label,
    validate_proxy,
    write_config,
)
from ..core.errors import BiliError, ErrorCode
from ..core.events import CancelToken
from ..core.models import (
    AudioCodecPreference,
    CommentFields,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    MediaMode,
    MediaRequest,
    QualityPreference,
    SubtitleRequest,
    VideoCodecPreference,
)
from ..core.paths import default_config_file, expand_path
from ..targets.resolver import PartSelector, parse_reference, read_batch_file
from .prompts import Back, WizardTerminal, compact_path, sigint_to_cancel

_HOME_CHOICES = [
    ("download", "下载视频 / 音频 / 字幕"),
    ("comments", "导出主评论 / 楼中楼"),
    ("batch", "批量任务（支持仅重试失败项）"),
    ("account", "登录与账号状态"),
    ("settings", "目录与高级设置"),
    ("help", "使用帮助"),
    ("exit", "退出"),
]

_MODE_CHOICES = [
    (MediaMode.VIDEO.value, "视频（保留声音）"),
    (MediaMode.AUDIO.value, "仅音频（无损整理容器）"),
    (MediaMode.ALL.value, "视频 + 独立音频"),
    (MediaMode.SUBTITLE.value, "仅字幕（SRT）"),
]


def _validate_target(value: str) -> bool | str:
    try:
        if "b23.tv" in value:
            return True
        parse_reference(value)
        return True
    except BiliError as exc:
        return exc.message


def _validate_positive(value: str) -> bool | str:
    return True if value.isascii() and value.isdigit() and int(value) > 0 else "请输入正整数。"


def _validate_parts(value: str) -> bool | str:
    if not value:
        return True
    try:
        PartSelector.parse(value)
        return True
    except BiliError as exc:
        return exc.message


class InteractiveApp:
    """Guided Chinese interactive wizard strictly layered over BiliClient."""

    def __init__(
        self,
        *,
        config: Optional[AppConfig] = None,
        config_path: Optional[Path] = None,
        session_dir: Optional[Path] = None,
        proxy: Optional[str] = None,
        no_color: bool = False,
        terminal: Optional[WizardTerminal] = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config_path = config_path or default_config_file()
        self.session_dir = session_dir
        self.proxy_override = proxy
        self.terminal = terminal or WizardTerminal(no_color=no_color)

    def _build_client(self) -> BiliClient:
        return BiliClient(
            config=self.config,
            proxy=self.proxy_override,
            session_dir=self.session_dir,
        )

    def _effective_proxy(self) -> str:
        return self.config.resolved_proxy(self.proxy_override)

    def run(self) -> int:
        term = self.terminal
        while True:
            try:
                term.header("首页")
                term.card(f"bili-dl  {__version__}", [("", "B 站视频、音频、字幕与评论下载工具")])
                choice = term.select("今天想保存什么？", _HOME_CHOICES)
            except (Back, KeyboardInterrupt, EOFError):
                break
            if choice == "exit":
                break
            try:
                if choice == "download":
                    self._download_flow()
                elif choice == "comments":
                    self._comments_flow()
                elif choice == "batch":
                    self._batch_flow()
                elif choice == "account":
                    self._account_flow()
                elif choice == "settings":
                    self._settings_flow()
                else:
                    self._help_flow()
            except (Back, KeyboardInterrupt):
                term.note("已取消当前操作，返回首页。", "yellow")
            except EOFError:
                break
            except BiliError as exc:
                term.note(f"操作未完成：{exc.message}", "red")
                with contextlib.suppress(Back, KeyboardInterrupt):
                    term.pause()
        term.note("已退出。")
        return 0

    def _ensure_login_interactive(self, client: BiliClient) -> bool:
        status = client.auth_status()
        if status.logged_in:
            return True
        self.terminal.card(
            "需要登录",
            [("说明", "当前没有可用的登录会话。使用 B 站 App 扫码登录后即可继续本次任务。")],
        )
        choice = self.terminal.select(
            "如何继续？", [("login", "现在扫码登录"), ("back", "返回首页")]
        )
        if choice != "login":
            return False
        return self._do_qr_login(client)

    def _do_qr_login(self, client: BiliClient) -> bool:
        self.terminal.header("扫码登录")
        cancel = CancelToken()
        try:
            with sigint_to_cancel(cancel):
                res = client.login_qr(
                    on_session=lambda session: self.terminal.show_qr(session.url),
                    on_scanned=lambda: self.terminal.note(
                        "已扫码，请在 B 站 App 中确认；切换账号请 Ctrl+C 重试。", "cyan"
                    ),
                    cancel=cancel,
                )
        except BiliError as exc:
            self.terminal.note(f"登录未完成：{exc.message}", "red")
            self.terminal.pause()
            return False
        self.terminal.card(
            "登录完成",
            [
                ("账号", res.uname),
                ("自动续期", "已启用" if res.auto_renewal_enabled else "未启用"),
            ],
        )
        self.terminal.pause("继续")
        return True

    def _download_flow(self) -> None:
        term = self.terminal
        term.header("下载内容")
        target = term.text("粘贴视频链接、分享文本或 BV / AV 号", validate=_validate_target)
        mode = MediaMode(
            term.select("保存什么？", _MODE_CHOICES, default=self.config.download.mode.value)
        )
        parts: Optional[str] = None
        quality = self.config.download.quality
        conflict = self.config.download.conflict
        sub_langs = self.config.subtitles.languages
        all_subs = False

        while True:
            rows = [
                ("目标", target),
                ("内容", dict(_MODE_CHOICES)[mode.value]),
                ("冲突策略", conflict.value),
                ("输出目录", compact_path(self.config.resolved_output_dir())),
                ("网络", proxy_display_label(self._effective_proxy())),
            ]
            if mode in {MediaMode.ALL, MediaMode.AUDIO}:
                rows.append(("音频目录", compact_path(self.config.resolved_audio_dir())))
            if mode != MediaMode.AUDIO and quality != QualityPreference.BEST:
                rows.append(("画质偏好", quality.value))
            if parts:
                rows.append(("分 P", parts))
            if mode == MediaMode.SUBTITLE:
                rows.append(
                    ("字幕轨道", "全部轨道" if all_subs else (", ".join(sub_langs) or "首条轨道"))
                )
            term.card("确认下载任务", rows)
            action = term.select(
                "下一步",
                [("start", "开始"), ("advanced", "调整本次高级选项"), ("back", "返回首页")],
            )
            if action == "back":
                return
            if action == "advanced":
                opt = term.select(
                    "调整哪一项？",
                    [
                        ("conflict", "文件冲突策略（skip / overwrite / rename）"),
                        ("parts", "分 P 范围（例如 1-3 或 all）"),
                        ("quality", "画质偏好"),
                        ("subs", "字幕轨道选择"),
                        ("done", "完成"),
                    ],
                    default="done",
                )
                if opt == "conflict":
                    conflict = ConflictPolicy(
                        term.select(
                            "冲突策略",
                            [
                                ("skip", "跳过已有（默认）"),
                                ("overwrite", "覆盖"),
                                ("rename", "重命名"),
                            ],
                            default=conflict.value,
                        )
                    )
                elif opt == "parts":
                    raw_parts = term.text(
                        "分 P（留空使用链接默认）", default=parts or "", validate=_validate_parts
                    )
                    parts = raw_parts or None
                elif opt == "quality":
                    quality = QualityPreference(
                        term.select(
                            "画质偏好",
                            [(q.value, q.value) for q in QualityPreference],
                            default=quality.value,
                        )
                    )
                elif opt == "subs":
                    sub_choice = term.select(
                        "字幕轨道策略",
                        [
                            ("first", "首条可用轨道"),
                            ("all", "全部可用轨道"),
                            ("lang", "指定语言代码"),
                        ],
                    )
                    if sub_choice == "first":
                        all_subs = False
                        sub_langs = ()
                    elif sub_choice == "all":
                        all_subs = True
                    else:
                        all_subs = False
                        raw_lan = term.text("语言代码（逗号分隔，如 zh-CN,en-US）")
                        sub_langs = tuple(
                            item.strip() for item in raw_lan.split(",") if item.strip()
                        )
                continue

            cancel = CancelToken()
            with self._build_client() as client:
                if not self._ensure_login_interactive(client):
                    return
                with sigint_to_cancel(cancel), term.progress_scope():
                    if mode == MediaMode.SUBTITLE:
                        res = client.download_subtitles(
                            target,
                            SubtitleRequest(
                                languages=sub_langs,
                                all_tracks=all_subs,
                                conflict=conflict,
                                parts=parts,
                            ),
                            on_event=term.on_event,
                            cancel=cancel,
                        )
                    else:
                        res = client.download_media(
                            target,
                            MediaRequest(
                                mode=mode,
                                conflict=conflict,
                                quality=quality,
                                parts=parts,
                            ),
                            on_event=term.on_event,
                            cancel=cancel,
                        )
            term.show_result(res)
            if not res.ok and term.confirm("是否重试本次任务？", default=True):
                continue
            term.pause()
            return

    def _comments_flow(self) -> None:
        term = self.terminal
        term.header("导出评论")
        target = term.text("粘贴视频链接、分享文本或 BV / AV 号", validate=_validate_target)
        kind = term.select(
            "导出范围",
            [("main", "主评论列表"), ("replies", "指定主评论及其楼中楼")],
        )
        root_id: Optional[str] = None
        sort = self.config.comments.sort
        if kind == "replies":
            term.note("主评论 ID 来自主评论 JSON 中的 rpid_str 字段。")
            root_id = term.text("主评论 ID（rpid_str）", validate=_validate_positive)
        else:
            sort = CommentSort(
                term.select(
                    "排序方式",
                    [(CommentSort.NEWEST.value, "最新"), (CommentSort.HOT.value, "热门")],
                    default=sort.value,
                )
            )
        limit: Optional[int] = None
        if term.select("数量上限", [("all", "全部可获取"), ("limit", "指定上限")]) == "limit":
            limit = int(term.text("最多保存条数", default="100", validate=_validate_positive))
        fields = CommentFields(
            term.select(
                "字段模式",
                [
                    (CommentFields.LEAN.value, "阅读所需字段（推荐）"),
                    (CommentFields.FULL.value, "完整原始字段"),
                ],
                default=self.config.comments.fields.value,
            )
        )
        req = CommentRequest(
            root_id=root_id,
            sort=sort,
            limit=limit,
            fields=fields,
            conflict=self.config.download.conflict,
        )
        cancel = CancelToken()
        with self._build_client() as client:
            if not self._ensure_login_interactive(client):
                return
            with sigint_to_cancel(cancel), term.progress_scope():
                res = client.download_comments(target, req, on_event=term.on_event, cancel=cancel)
        term.show_result(res)
        term.pause()

    def _batch_flow(self) -> None:
        term = self.terminal
        term.header("批量任务")
        raw_path = term.text("批量文件路径（UTF-8，每行一个链接）", path=True)
        targets = read_batch_file(expand_path(raw_path))
        if not targets:
            term.note("批量文件中没有有效链接。", "yellow")
            term.pause()
            return
        task_type = term.select(
            "批量类型",
            [("media", "下载视频 / 音频 / 字幕"), ("comments", "批量导出主评论")],
        )
        media_req: Optional[MediaRequest] = None
        comment_req: Optional[CommentRequest] = None
        if task_type == "media":
            mode = MediaMode(
                term.select("保存内容", _MODE_CHOICES, default=self.config.download.mode.value)
            )
            media_req = MediaRequest(mode=mode, conflict=self.config.download.conflict)
        else:
            comment_req = CommentRequest(
                sort=self.config.comments.sort,
                fields=self.config.comments.fields,
                conflict=self.config.download.conflict,
            )

        remaining = list(targets)
        while remaining:
            term.card("确认批量任务", [("数量", f"{len(remaining)} 个目标")])
            if not term.confirm("开始执行？", default=True):
                return
            cancel = CancelToken()
            with self._build_client() as client:
                if not self._ensure_login_interactive(client):
                    return
                with sigint_to_cancel(cancel), term.progress_scope():
                    batch = client.download_batch(
                        remaining,
                        media_request=media_req,
                        comment_request=comment_req,
                        on_event=term.on_event,
                        cancel=cancel,
                    )
            term.show_batch_summary(batch)
            if not batch.failed_targets:
                term.pause()
                return
            if not term.confirm(f"是否仅重试失败的 {len(batch.failed_targets)} 项？", default=True):
                return
            remaining = list(batch.failed_targets)

    def _account_flow(self) -> None:
        term = self.terminal
        term.header("登录与账号状态")
        choice = term.select(
            "账号操作",
            [
                ("login", "扫码登录 / 切换账号"),
                ("status", "只读检查登录与续期状态"),
                ("logout", "退出登录（清除本地 session.json）"),
                ("back", "返回首页"),
            ],
        )
        if choice == "back":
            return
        with self._build_client() as client:
            if choice == "login":
                self._do_qr_login(client)
            elif choice == "status":
                status = client.auth_status()
                rows = [
                    (
                        "登录状态",
                        f"已登录：{status.uname}" if status.logged_in else "未登录 / 已失效",
                    ),
                    (
                        "自动续期",
                        "已启用（待完成上次确认）"
                        if status.pending_confirmation
                        else ("已启用" if status.auto_renewal_enabled else "未启用"),
                    ),
                ]
                if status.renewal_required is not None:
                    rows.append(("服务端要求续期", "是" if status.renewal_required else "否"))
                term.card("账号状态", rows)
                term.pause()
            elif choice == "logout":
                if term.confirm("确认清除本地保存的登录会话？", default=False):
                    client.logout()
                    term.note("已清除本地登录会话。", "green")
                    term.pause()

    def _settings_flow(self) -> None:
        term = self.terminal
        while True:
            term.header("目录与高级设置")
            term.card(
                "当前会话设置",
                [
                    ("默认模式", self.config.download.mode.value),
                    ("冲突策略", self.config.download.conflict.value),
                    ("输出目录", compact_path(self.config.resolved_output_dir())),
                    ("音频目录", compact_path(self.config.resolved_audio_dir())),
                    ("会话目录", compact_path(self.config.resolved_session_dir(self.session_dir))),
                    ("代理", proxy_display_label(self._effective_proxy())),
                    ("跳过 yt-dlp 证书校验", "是" if self.config.network.insecure else "否"),
                ],
                subtitle="调整立即作用于本次会话；显式导出才会写入新配置文件",
            )
            choice = term.select(
                "调整哪一项？",
                [
                    ("mode", "默认保存模式"),
                    ("conflict", "默认冲突策略"),
                    ("output_dir", "主输出目录"),
                    ("audio_dir", "独立音频目录"),
                    ("proxy", "代理设置（支持 HTTP/SOCKS5）"),
                    ("insecure", "yt-dlp 证书校验开关"),
                    ("export", "导出当前设置为新 config.toml"),
                    ("back", "返回首页"),
                ],
                default="back",
            )
            if choice == "back":
                return
            if choice == "mode":
                mode = MediaMode(
                    term.select(
                        "默认保存模式", _MODE_CHOICES, default=self.config.download.mode.value
                    )
                )
                self.config = replace(
                    self.config, download=replace(self.config.download, mode=mode)
                )
            elif choice == "conflict":
                conflict = ConflictPolicy(
                    term.select(
                        "默认冲突策略",
                        [
                            ("skip", "skip（跳过已有）"),
                            ("overwrite", "overwrite（覆盖）"),
                            ("rename", "rename（重命名）"),
                        ],
                        default=self.config.download.conflict.value,
                    )
                )
                self.config = replace(
                    self.config, download=replace(self.config.download, conflict=conflict)
                )
            elif choice == "output_dir":
                new_dir = expand_path(
                    term.text(
                        "主输出目录",
                        default=compact_path(self.config.resolved_output_dir()),
                        path=True,
                    )
                )
                self.config = replace(
                    self.config, paths=replace(self.config.paths, output_dir=new_dir)
                )
            elif choice == "audio_dir":
                new_dir = expand_path(
                    term.text(
                        "独立音频目录",
                        default=compact_path(self.config.resolved_audio_dir()),
                        path=True,
                    )
                )
                self.config = replace(
                    self.config, paths=replace(self.config.paths, audio_dir=new_dir)
                )
            elif choice == "proxy":
                p_mode = term.select(
                    "网络代理方式",
                    [("direct", "显式直连"), ("custom", "自定义代理地址"), ("env", "跟随环境变量")],
                )
                if p_mode == "direct":
                    self.proxy_override = ""
                    self.config = replace(
                        self.config, network=replace(self.config.network, proxy="")
                    )
                elif p_mode == "env":
                    self.proxy_override = None
                    self.config = replace(
                        self.config, network=replace(self.config.network, proxy=None)
                    )
                else:
                    raw_proxy = term.text("代理地址（例如 socks5://127.0.0.1:1080）")
                    try:
                        valid = validate_proxy(raw_proxy)
                    except BiliError as exc:
                        term.note(exc.message, "yellow")
                        term.pause("返回设置")
                        continue
                    self.proxy_override = valid
                    self.config = replace(
                        self.config, network=replace(self.config.network, proxy=valid)
                    )
            elif choice == "insecure":
                insecure = term.confirm(
                    "跳过 yt-dlp 的 TLS 证书校验？（认证与内容 API 始终校验）",
                    default=self.config.network.insecure,
                )
                self.config = replace(
                    self.config, network=replace(self.config.network, insecure=insecure)
                )
            elif choice == "export":
                self._export_config()

    def _export_config(self) -> None:
        term = self.terminal
        default_dest = self.config_path
        if default_dest.exists():
            default_dest = default_dest.with_name(f"{default_dest.stem}.exported.toml")
        dest = expand_path(
            term.text("导出路径（不覆盖已有文件）", default=compact_path(default_dest), path=True)
        )
        export_cfg = AppConfig(
            paths=PathsConfig(
                output_dir=self.config.resolved_output_dir(),
                audio_dir=self.config.resolved_audio_dir(),
                session_dir=self.session_dir or self.config.paths.session_dir,
            ),
            network=NetworkConfig(
                proxy=self.config.network.proxy,
                insecure=self.config.network.insecure,
                timeout=self.config.network.timeout,
            ),
            download=DownloadDefaults(
                mode=self.config.download.mode,
                conflict=self.config.download.conflict,
                quality=self.config.download.quality,
                vcodec=VideoCodecPreference.ANY,
                acodec=AudioCodecPreference.ANY,
                filename_template=self.config.download.filename_template,
            ),
            subtitles=self.config.subtitles,
            comments=self.config.comments,
        )
        try:
            written = write_config(dest, export_cfg, overwrite=False, strip_proxy_auth=True)
        except BiliError as exc:
            if exc.code == ErrorCode.FILE_CONFLICT:
                term.note("目标文件已存在，未修改原配置。", "yellow")
            else:
                term.note(f"导出失败：{exc.message}", "red")
            term.pause("返回设置")
            return
        term.card("配置已导出", [("文件", compact_path(written))])
        term.pause("返回设置")

    def _help_flow(self) -> None:
        self.terminal.header("使用帮助")
        self.terminal.card(
            "常用命令与操作",
            [
                ("快捷下载", "bili-dl <URL>  或  bili-dl -a/-v/-s <URL>"),
                ("规范子命令", "bili-dl download / comments / auth / config"),
                ("机器输出", "添加 --json 向 stdout 输出 NDJSON 事件流与结果"),
                ("冲突保护", "默认 skip 不覆盖已有文件，显式 --overwrite 覆盖"),
                ("取消操作", "任意步骤按 Ctrl+C 取消并返回首页"),
                ("问题反馈", "https://github.com/Echoziness/bili-dl/issues"),
            ],
        )
        self.terminal.pause()


def run(
    *,
    config: Optional[AppConfig] = None,
    config_path: Optional[Path] = None,
    session_dir: Optional[Path] = None,
    proxy: Optional[str] = None,
    no_color: bool = False,
) -> int:
    return InteractiveApp(
        config=config,
        config_path=config_path,
        session_dir=session_dir,
        proxy=proxy,
        no_color=no_color,
    ).run()
