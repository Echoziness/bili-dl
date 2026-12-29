"""Product-first slim top bar and centered single-column content stage (Stage 0 -> Stage 1)."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Collapsible, DataTable, Input, Static

from ...client import VideoInspection
from ...content.search import CollectionItem, SearchResult, UserItem, VideoItem
from ...core.config import AppConfig
from ...core.models import (
    DEFAULT_COMMENT_LIMIT,
    DEFAULT_REPLY_LIMIT,
    CommentDepth,
    CommentFields,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    DigestFormat,
    MediaMode,
    QualityPreference,
    ScopeKind,
    SearchRequest,
    SearchType,
    TaskRequest,
    TaskResult,
    TaskStatus,
)
from ...core.requests import RequestDefaults
from ...targets.query import parse_user_input
from ...targets.resolver import BatchManifest, VideoMeta
from ..runner import (
    compact_path,
    format_count,
    format_duration,
    sanitize_text,
    validate_non_negative_int,
    validate_parts,
    validate_positive_int,
)
from ..widgets.pills import PillGroup

_QUALITY_LABELS = {
    QualityPreference.BEST: "最高画质",
    QualityPreference.UHD_4K: "4K",
    QualityPreference.FHD_1080: "1080P",
    QualityPreference.HD_720: "720P",
}
_CONFLICT_LABELS = {
    ConflictPolicy.SKIP: "跳过已有",
    ConflictPolicy.OVERWRITE: "覆盖已有",
    ConflictPolicy.RENAME: "自动重命名",
}
_DIGEST_DEPTH_OPTIONS = [
    ("不含评论", CommentDepth.NONE.value),
    ("精简", CommentDepth.BRIEF.value),
    ("标准", CommentDepth.STANDARD.value),
    ("深度", CommentDepth.DEEP.value),
]
_DIGEST_FORMAT_OPTIONS = [("Markdown", DigestFormat.MD.value), ("JSON", DigestFormat.JSON.value)]
_SUB_STRATEGY_OPTIONS = [("默认优先轨", "first"), ("全部语言轨", "all")]
_COMMENT_SCOPE_OPTIONS = [("主评论", "main"), ("完整回复树", "tree"), ("指定楼中楼", "replies")]
_COMMENT_SORT_OPTIONS = [("按热度", CommentSort.HOT.value), ("按时间", CommentSort.NEWEST.value)]
_COMMENT_FIELDS_OPTIONS = [
    ("精简字段", CommentFields.LEAN.value),
    ("完整字段", CommentFields.FULL.value),
]
_ACTION_BUTTONS = {
    "btn-act-video": "video",
    "btn-act-all": "all",
    "btn-act-cover": "cover",
    "btn-act-audio": "audio",
    "btn-act-digest": "digest",
    "btn-act-subtitle": "subtitle",
    "btn-act-comments": "comments",
}


class TopBar(Horizontal):
    """Single-line minimal top bar showing brand and 3 progressive-disclosure modal triggers."""

    class OpenModal(Message):
        def __init__(self, name: str) -> None:
            super().__init__()
            self.name = name

    def __init__(self, *, no_color: bool = False, id: Optional[str] = "top-bar") -> None:
        super().__init__(id=id)
        self._no_color = no_color
        self._compact = False
        self._account_label = "未登录"
        self._account_logged_in = False

    def compose(self) -> ComposeResult:
        dot_style = "bold" if self._no_color else "#E87EA1"
        yield Static(Text.assemble(("● ", dot_style), ("bili-dl", "bold")), id="top-brand")
        yield Static("", id="top-spacer")
        yield Button("Ctrl+B 批量", id="btn-top-batch", compact=True, flat=True)
        yield Button("Ctrl+A ○ 未登录", id="btn-top-account", compact=True, flat=True)
        yield Button("Ctrl+S 偏好", id="btn-top-settings", compact=True, flat=True)

    def set_compact(self, compact: bool) -> None:
        if compact != self._compact:
            self._compact = compact
            self._paint_labels()

    def update_account(self, label: str, *, logged_in: bool) -> None:
        self._account_label = sanitize_text(label)
        self._account_logged_in = logged_in
        self._paint_labels()

    def _paint_labels(self) -> None:
        dot = "●" if self._account_logged_in else "○"
        name = self._account_label[:10] + ("…" if len(self._account_label) > 10 else "")
        self.query_one("#btn-top-batch", Button).label = "批量" if self._compact else "Ctrl+B 批量"
        self.query_one("#btn-top-account", Button).label = (
            f"{dot} {name}" if self._compact else f"Ctrl+A {dot} {name}"
        )
        self.query_one("#btn-top-settings", Button).label = (
            "偏好" if self._compact else "Ctrl+S 偏好"
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        target = {
            "btn-top-batch": "batch",
            "btn-top-account": "account",
            "btn-top-settings": "settings",
        }.get(event.button.id or "")
        if target:
            self.post_message(self.OpenModal(target))
            event.stop()


class MainStage(VerticalScroll):
    """Centered single-column product stage: Stage 0 open input -> Stage 1 Video/Audio/Text."""

    class ResolveRequested(Message):
        def __init__(self, target: str) -> None:
            super().__init__()
            self.target = target

    class ScopeUrlDetected(Message):
        def __init__(self, target: str) -> None:
            super().__init__()
            self.target = target

    class SearchRequested(Message):
        def __init__(self, request: SearchRequest, label: str) -> None:
            super().__init__()
            self.request = request
            self.label = label

    class BatchTextDetected(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class ActionRequested(Message):
        def __init__(self, *, subject: str, label: str, target: str, request: TaskRequest) -> None:
            super().__init__()
            self.subject = subject
            self.label = label
            self.target = target
            self.request = request

    def __init__(
        self, config: AppConfig, *, embed_metadata: bool = True, id: str = "main-stage"
    ) -> None:
        super().__init__(id=id, classes="stage-scroll")
        self._config = config
        self._embed_metadata = embed_metadata
        self._resolved_target: Optional[str] = None
        self._meta: Optional[VideoMeta] = None
        self._search_result: Optional[SearchResult] = None
        self._has_subtitles: Optional[bool] = None
        self._busy = False

    @property
    def has_content(self) -> bool:
        return self._meta is not None and self._resolved_target is not None

    @property
    def has_search(self) -> bool:
        return self._search_result is not None

    def compose(self) -> ComposeResult:
        with Vertical(id="stage-column", classes="stage-column stage-empty"):
            with Vertical(id="hero-header"):
                yield Static(Text("保存 B 站视频、音频与文字"), id="hero-title")
                yield Static(
                    Text("粘贴视频链接、BV 号、合集列表，或输入关键词回车搜索视频与 UP 主"),
                    id="hero-subtitle",
                )

            with Horizontal(id="input-box"):
                yield Input(
                    placeholder="粘贴链接 / BV 号 / 合集，或输入关键词回车搜索…", id="stage-input"
                )
                yield Button("识别", id="btn-stage-resolve", variant="primary", flat=True)
                yield Button("清空", id="btn-stage-clear", flat=True, classes="ghost hidden")

            with Vertical(id="empty-hints"):
                yield Static(Text(""), id="stage-pref-summary", classes="hint-line")
                yield Static(
                    Text("Ctrl+U 清空输入 · Ctrl+B 批量 · Ctrl+A 账号 · Ctrl+S 偏好 · Ctrl+T 主题"),
                    classes="hint-line",
                )

            with Vertical(id="search-stage", classes="surface-sheet hidden"):
                with Horizontal(classes="feedback-header"):
                    yield Static(Text(""), id="search-title", classes="feedback-title")
                    yield Button("视频", id="btn-search-tab-a", compact=True, flat=True)
                    yield Button("UP 主", id="btn-search-tab-b", compact=True, flat=True)
                    yield Button("×", id="btn-search-close", compact=True, flat=True)
                yield DataTable(id="search-table", zebra_stripes=True, cursor_type="row")

            with Vertical(id="content-stage", classes="hidden"):
                with Vertical(id="meta-card", classes="surface-sheet"):
                    yield Static(Text(""), id="meta-title")
                    yield Static(Text(""), id="meta-subline")
                    yield Static(Text(""), id="meta-subtitle-badge")
                    yield Static(Text(""), id="meta-pages", classes="hidden")

                with Vertical(id="action-rows", classes="surface-sheet"):
                    with Horizontal(classes="action-row"):
                        yield Static(Text("视"), classes="group-tag tag-video")
                        yield Button(
                            Text("[v] 下载视频 MP4"),
                            id="btn-act-video",
                            variant="primary",
                            flat=True,
                        )
                        yield Button(Text("[m] 视+音全套"), id="btn-act-all", flat=True)
                        yield Button(Text("[c] 保存封面"), id="btn-act-cover", flat=True)
                    with Horizontal(classes="action-row"):
                        yield Static(Text("音"), classes="group-tag tag-audio")
                        yield Button(Text("[a] 提取音频 M4A"), id="btn-act-audio", flat=True)
                    with Horizontal(classes="action-row-last"):
                        yield Static(Text("文"), classes="group-tag tag-text")
                        yield Button(Text("[d] 导出视频文稿"), id="btn-act-digest", flat=True)
                        yield Button(Text("[s] 下载字幕 SRT"), id="btn-act-subtitle", flat=True)
                        yield Button(Text("[r] 导出评论 JSON"), id="btn-act-comments", flat=True)

                with Collapsible(
                    title="按需展开：分 P 范围 / 视频文稿深度 / 字幕与评论微调",
                    collapsed=True,
                    id="stage-options",
                ):
                    with Vertical(id="opt-parts-wrap", classes="hidden"):
                        yield Static(Text("分 P 范围（例如 1-3,5 或 all）"), classes="sheet-label")
                        yield Input(placeholder="留空默认当前分 P", id="opt-parts")
                    with Horizontal(classes="option-row"):
                        yield Static(Text("文稿热评"), classes="option-key")
                        yield PillGroup(
                            _DIGEST_DEPTH_OPTIONS,
                            value=CommentDepth.STANDARD.value,
                            id="opt-digest-depth",
                        )
                    with Horizontal(classes="option-row"):
                        yield Static(Text("文稿格式"), classes="option-key")
                        yield PillGroup(
                            _DIGEST_FORMAT_OPTIONS,
                            value=DigestFormat.MD.value,
                            id="opt-digest-format",
                        )
                    with Horizontal(classes="option-row"):
                        yield Static(Text("字幕轨道"), classes="option-key")
                        yield PillGroup(_SUB_STRATEGY_OPTIONS, value="first", id="opt-sub-strategy")
                    with Horizontal(classes="option-row"):
                        yield Static(Text("评论范围"), classes="option-key")
                        yield PillGroup(_COMMENT_SCOPE_OPTIONS, value="main", id="opt-cmt-scope")
                    with Horizontal(classes="option-row", id="opt-cmt-sort-wrap"):
                        yield Static(Text("评论排序"), classes="option-key")
                        yield PillGroup(
                            _COMMENT_SORT_OPTIONS, value=CommentSort.HOT.value, id="opt-cmt-sort"
                        )
                    with Horizontal(classes="option-row"):
                        yield Static(Text("评论字段"), classes="option-key")
                        yield PillGroup(
                            _COMMENT_FIELDS_OPTIONS,
                            value=self._config.comments.fields.value,
                            id="opt-cmt-fields",
                        )
                    with Vertical(id="opt-cmt-root-wrap", classes="hidden"):
                        yield Static(Text("目标主评论 ID (rpid)"), classes="sheet-label")
                        yield Input(placeholder="输入主评论数字 ID", id="opt-cmt-root")
                    with Horizontal(classes="row-inline"):
                        yield Input(
                            placeholder=f"评论上限（默认 {DEFAULT_COMMENT_LIMIT}，0=不限）",
                            id="opt-cmt-limit",
                        )
                        yield Input(
                            value=str(DEFAULT_REPLY_LIMIT),
                            placeholder="每条楼中楼上限（0=全部）",
                            id="opt-cmt-reply-limit",
                            classes="hidden",
                        )

                with Vertical(id="result-card", classes="feedback-sheet hidden"):
                    with Horizontal(classes="feedback-header"):
                        yield Static(Text(""), id="result-title", classes="feedback-title")
                        yield Button("×", id="btn-result-close", compact=True, flat=True)
                    yield Static(Text(""), id="result-body")

    def on_mount(self) -> None:
        self._refresh_pref_summary()
        self._sync_comment_option_rows()
        self.focus_input()

    def focus_input(self) -> None:
        self.query_one("#stage-input", Input).focus()

    def apply_config(self, config: AppConfig, *, embed_metadata: bool) -> None:
        self._config = config
        self._embed_metadata = embed_metadata
        self.query_one("#opt-cmt-fields", PillGroup).set_value_silent(config.comments.fields.value)
        self._refresh_pref_summary()

    def _refresh_pref_summary(self) -> None:
        dl = self._config.download
        q = _QUALITY_LABELS.get(dl.quality, dl.quality.value)
        c = _CONFLICT_LABELS.get(dl.conflict, dl.conflict.value)
        out = compact_path(self._config.resolved_output_dir())
        self.query_one("#stage-pref-summary", Static).update(
            Text(f"当前偏好：{q} · {c} · 输出 {out}")
        )

    def _sync_comment_option_rows(self) -> None:
        scope = self.query_one("#opt-cmt-scope", PillGroup).value
        self.query_one("#opt-cmt-root-wrap", Vertical).set_class(scope != "replies", "hidden")
        self.query_one("#opt-cmt-sort-wrap", Horizontal).set_class(scope == "replies", "hidden")
        self.query_one("#opt-cmt-reply-limit", Input).set_class(scope != "tree", "hidden")

    def on_pill_group_changed(self, event: PillGroup.Changed) -> None:
        if event.control.id == "opt-cmt-scope":
            self._sync_comment_option_rows()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for bid in (
            "btn-stage-resolve",
            "btn-stage-clear",
            "btn-act-video",
            "btn-act-all",
            "btn-act-cover",
            "btn-act-audio",
            "btn-act-digest",
            "btn-act-comments",
        ):
            self.query_one(f"#{bid}", Button).disabled = busy
        self._sync_subtitle_button()

    def _sync_subtitle_button(self) -> None:
        btn = self.query_one("#btn-act-subtitle", Button)
        btn.label = (
            Text("[s] 无在线字幕") if self._has_subtitles is False else Text("[s] 下载字幕 SRT")
        )
        btn.disabled = self._busy or self._has_subtitles is False

    def reset_to_empty(self) -> None:
        self._resolved_target = self._meta = self._search_result = self._has_subtitles = None
        self.query_one("#stage-input", Input).value = ""
        self.query_one("#opt-parts", Input).value = ""
        self.query_one("#stage-column", Vertical).add_class("stage-empty")
        for wid, hide in (
            ("#hero-header", False),
            ("#empty-hints", False),
            ("#btn-stage-clear", True),
            ("#search-stage", True),
            ("#content-stage", True),
            ("#result-card", True),
        ):
            self.query_one(wid).set_class(hide, "hidden")
        self._sync_subtitle_button()
        self.focus_input()

    def show_search_result(self, result: SearchResult) -> None:
        self._search_result = result
        self._resolved_target = self._meta = self._has_subtitles = None
        self.query_one("#stage-column", Vertical).remove_class("stage-empty")
        for wid, hide in (
            ("#hero-header", True),
            ("#empty-hints", True),
            ("#btn-stage-clear", False),
            ("#search-stage", False),
            ("#content-stage", True),
            ("#result-card", True),
        ):
            self.query_one(wid).set_class(hide, "hidden")

        is_space = result.scope.kind == ScopeKind.SPACE
        btn_a = self.query_one("#btn-search-tab-a", Button)
        btn_b = self.query_one("#btn-search-tab-b", Button)
        if is_space:
            btn_a.label = "合集与系列"
            btn_b.label = "空间投稿"
        else:
            btn_a.label = "视频"
            btn_b.label = "UP 主"

        count_txt = f"{len(result.items)} 条"
        if result.total_count is not None:
            count_txt += f" / 共 {result.total_count}"
        self.query_one("#search-title", Static).update(
            Text(f"{sanitize_text(result.title)}（{count_txt} · Enter 选定）")
        )

        table = self.query_one("#search-table", DataTable)
        table.clear(columns=True)
        if result.result_kind == SearchType.USER:
            table.add_columns("#", "UID", "UP 主", "粉丝", "投稿", "简介")
            for idx, item in enumerate(result.items, 1):
                if isinstance(item, UserItem):
                    table.add_row(
                        str(idx),
                        str(item.mid),
                        sanitize_text(item.uname),
                        format_count(item.fans),
                        str(item.videos or 0),
                        sanitize_text(item.sign)[:32],
                    )
        elif result.result_kind == SearchType.COLLECTION:
            table.add_columns("#", "类型", "条数", "合集 / 系列标题")
            for idx, item in enumerate(result.items, 1):
                if isinstance(item, CollectionItem):
                    kind_lbl = "合集" if item.kind == "collection" else "系列"
                    table.add_row(
                        str(idx),
                        kind_lbl,
                        str(item.total_count or "-"),
                        sanitize_text(item.title),
                    )
        else:
            table.add_columns("#", "BV 号", "时长", "播放", "UP 主", "标题")
            for idx, item in enumerate(result.items, 1):
                if isinstance(item, VideoItem):
                    table.add_row(
                        str(idx),
                        item.bvid,
                        format_duration(item.duration_seconds),
                        format_count(item.play_count),
                        sanitize_text(item.owner_name)[:12],
                        sanitize_text(item.title),
                    )
        if result.items:
            table.focus()

    def show_resolved(self, target: str, inspection: VideoInspection) -> None:
        meta = inspection.meta
        self._resolved_target, self._meta = target, meta
        self._search_result = None
        self.query_one("#stage-column", Vertical).remove_class("stage-empty")
        for wid, hide in (
            ("#hero-header", True),
            ("#empty-hints", True),
            ("#btn-stage-clear", False),
            ("#search-stage", True),
            ("#content-stage", False),
            ("#result-card", True),
        ):
            self.query_one(wid).set_class(hide, "hidden")

        self.query_one("#meta-title", Static).update(Text(sanitize_text(meta.title), style="bold"))
        bits = [sanitize_text(meta.owner_name)] if meta.owner_name else []
        bits.append(meta.bvid)
        if meta.duration_seconds is not None:
            bits.append(format_duration(meta.duration_seconds))
        if meta.stats is not None:
            bits.extend(
                [
                    f"播放 {format_count(meta.stats.view)}",
                    f"点赞 {format_count(meta.stats.like)}",
                    f"收藏 {format_count(meta.stats.favorite)}",
                ]
            )
        self.query_one("#meta-subline", Static).update(Text(" · ".join(bits), style="dim"))

        badge = self.query_one("#meta-subtitle-badge", Static)
        if inspection.subtitle_probed:
            tracks = [t for _p, ts in inspection.subtitles for t in ts]
            self._has_subtitles = bool(tracks)
            if tracks:
                names = list(
                    dict.fromkeys(
                        f"{sanitize_text(t.lan_doc)} ({sanitize_text(t.lan)})" for t in tracks
                    )
                )
                preview = "、".join(names[:3]) + (f" 等 {len(names)} 轨" if len(names) > 3 else "")
                badge.update(Text.assemble(("字幕可用：", "green"), (preview, "")))
            else:
                badge.update(Text("无在线字幕", style="dim"))
        else:
            self._has_subtitles = None
            badge.update(Text("字幕状态未探查（可直接尝试下载）", style="dim"))
        self._sync_subtitle_button()

        pages_w = self.query_one("#meta-pages", Static)
        parts_w = self.query_one("#opt-parts-wrap", Vertical)
        if meta.is_multi_part:
            p_text = Text(f"多 P 视频（共 {len(meta.pages)} P）：", style="bold dim")
            for p in meta.pages[:6]:
                p_text.append(
                    f"\n  {p.part:02d}  {format_duration(p.duration_seconds)}  {sanitize_text(p.title)}",
                    style="dim",
                )
            if len(meta.pages) > 6:
                p_text.append(
                    f"\n  … 其余 {len(meta.pages) - 6} P（展开下方微调可指定范围）", style="dim"
                )
            pages_w.update(p_text)
            pages_w.remove_class("hidden")
            parts_w.remove_class("hidden")
        else:
            pages_w.add_class("hidden")
            parts_w.add_class("hidden")
            self.query_one("#opt-parts", Input).value = ""

        self.query_one("#btn-act-video", Button).focus()

    def show_task_result(self, result: TaskResult, *, subject: str = "任务") -> None:
        titles = {
            TaskStatus.SUCCEEDED: (f"✓ {subject}完成", "ok"),
            TaskStatus.SKIPPED: ("↷ 已跳过（文件已存在）", "ok"),
            TaskStatus.PARTIAL: (f"⚠ {subject}部分完成", "warn"),
            TaskStatus.CANCELLED: (f"◌ {subject}已取消", "warn"),
            TaskStatus.FAILED: (f"✕ {subject}失败", "err"),
        }
        title, tone = titles.get(result.status, (f"{subject}结束", "ok"))
        self.query_one("#result-card", Vertical).set_classes(f"feedback-sheet {tone}")
        self.query_one("#result-title", Static).update(Text(title))

        lines = Text()
        if result.artifacts:
            for idx, art in enumerate(result.artifacts):
                if idx:
                    lines.append("\n")
                tag = "已跳过" if art.skipped else "已保存"
                lines.append(f"{tag} [{art.kind.value}]  ", style="dim" if art.skipped else "green")
                lines.append(compact_path(art.path))
                if "comments_fetched" in art.metadata:
                    lines.append(
                        f"  （字幕 {art.metadata.get('subtitle_tracks', 0)} 轨 · 评论 {art.metadata.get('comments_fetched', 0)} 条）",
                        style="dim",
                    )
        elif result.error is not None:
            lines.append(sanitize_text(result.error.message), style="red")
        else:
            lines.append("没有产生新文件。", style="dim")
        for warn in result.warnings:
            lines.append(f"\n警告：{sanitize_text(warn.message)}", style="yellow")
        self.query_one("#result-body", Static).update(lines)

    def _submit_input(self) -> None:
        raw = self.query_one("#stage-input", Input).value.strip()
        parsed = parse_user_input(raw)
        if parsed.kind == "batch":
            text = BatchManifest(targets=parsed.items, subdir=parsed.subdir).to_text()
            self.post_message(self.BatchTextDetected(text))
        elif parsed.kind == "scope":
            if parsed.scope is not None and parsed.scope.kind == ScopeKind.SPACE:
                req = RequestDefaults(self._config).search(
                    scope=parsed.target,
                    search_type=parsed.scope.default_type,
                    max_items=20,
                )
                self.post_message(self.SearchRequested(req, f"浏览空间 · {parsed.target}"))
            else:
                self.post_message(self.ScopeUrlDetected(parsed.target))
        elif parsed.kind == "video":
            self.post_message(self.ResolveRequested(parsed.target))
        elif parsed.kind == "query":
            req = RequestDefaults(self._config).search(
                keyword=parsed.target,
                search_type=SearchType.VIDEO,
                max_items=20,
            )
            self.post_message(self.SearchRequested(req, f"搜索 · {parsed.target}"))
        else:
            self.app.notify(
                "请输入关键词，或粘贴有效的 B 站视频 / 合集 / 收藏夹 / UP 空间链接。",
                severity="warning",
            )

    def _switch_search_tab(self, which: str) -> None:
        res = self._search_result
        if res is None:
            return
        defaults = RequestDefaults(self._config)
        if res.scope.kind == ScopeKind.SPACE and res.scope.mid is not None:
            next_type = SearchType.COLLECTION if which == "a" else SearchType.VIDEO
            if next_type == res.result_kind:
                return
            req = defaults.search(
                scope=res.scope.canonical_url, search_type=next_type, max_items=20
            )
            self.post_message(self.SearchRequested(req, f"空间 · {next_type.value}"))
            return
        next_type = SearchType.VIDEO if which == "a" else SearchType.USER
        if next_type == res.result_kind:
            return
        req = defaults.search(keyword=res.keyword, search_type=next_type, max_items=20)
        self.post_message(self.SearchRequested(req, f"搜索 · {res.keyword}"))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "search-table" or self._search_result is None:
            return
        idx = event.cursor_row
        if not (0 <= idx < len(self._search_result.items)):
            return
        item = self._search_result.items[idx]
        if isinstance(item, VideoItem):
            self.query_one("#stage-input", Input).value = item.bvid
            self.post_message(self.ResolveRequested(item.bvid))
        elif isinstance(item, UserItem):
            req = RequestDefaults(self._config).search(
                scope=item.collections_url,
                search_type=SearchType.COLLECTION,
                max_items=20,
            )
            self.post_message(self.SearchRequested(req, f"UP 合集 · {item.uname}"))
        elif isinstance(item, CollectionItem):
            self.post_message(self.ScopeUrlDetected(item.canonical_url))
        event.stop()

    def _focus_option_error(self, msg: str, widget_id: str) -> None:
        self.app.notify(msg, severity="warning")
        self.query_one("#stage-options", Collapsible).collapsed = False
        self.query_one(f"#{widget_id}", Input).focus()

    def _build_comment_request(self) -> Optional[tuple[str, CommentRequest]]:
        scope = self.query_one("#opt-cmt-scope", PillGroup).value
        root_id: Optional[str] = None
        reply_limit: Optional[int] = DEFAULT_REPLY_LIMIT
        if scope == "replies":
            raw_root = self.query_one("#opt-cmt-root", Input).value.strip()
            if err := validate_positive_int(raw_root, label="目标主评论 ID"):
                self._focus_option_error(err, "opt-cmt-root")
                return None
            root_id = raw_root
        elif scope == "tree":
            raw_rl = self.query_one("#opt-cmt-reply-limit", Input).value.strip()
            if err := validate_non_negative_int(raw_rl, label="每条楼中楼上限", allow_empty=True):
                self._focus_option_error(err, "opt-cmt-reply-limit")
                return None
            if raw_rl:
                reply_limit = None if int(raw_rl) == 0 else int(raw_rl)

        raw_lim = self.query_one("#opt-cmt-limit", Input).value.strip()
        if err := validate_non_negative_int(raw_lim, label="评论上限", allow_empty=True):
            self._focus_option_error(err, "opt-cmt-limit")
            return None
        limit: Optional[int] = DEFAULT_COMMENT_LIMIT
        if raw_lim:
            parsed_lim = int(raw_lim)
            limit = None if parsed_lim == 0 else parsed_lim

        label = "楼中楼" if root_id else ("完整回复树" if scope == "tree" else "主评论")
        return label, RequestDefaults(self._config).comments(
            root_id=root_id,
            sort=CommentSort(self.query_one("#opt-cmt-sort", PillGroup).value),
            limit=limit,
            fields=CommentFields(self.query_one("#opt-cmt-fields", PillGroup).value),
            with_replies=(scope == "tree"),
            reply_limit=reply_limit,
        )

    def trigger_action(self, action: str) -> None:
        if self._busy:
            self.app.notify("当前已有任务正在运行，请等待完成或按 Esc 取消。", severity="warning")
            return
        if not self._resolved_target:
            self.app.notify("请先粘贴并识别视频链接。", severity="warning")
            self.focus_input()
            return

        target = self._resolved_target
        defaults = RequestDefaults(self._config)
        raw_parts = self.query_one("#opt-parts", Input).value.strip()
        if raw_parts and (err := validate_parts(raw_parts)):
            self._focus_option_error(err, "opt-parts")
            return
        parts = raw_parts or None

        req: TaskRequest
        if action in {"video", "audio", "all"}:
            mode = MediaMode(action)
            subject, label = "媒体下载", f"下载 ({mode.value}) · {target}"
            req = defaults.media(
                mode=mode,
                parts=parts,
                embed_metadata=self._embed_metadata,
            )
        elif action == "cover":
            subject, label = "封面保存", f"保存封面 · {target}"
            req = defaults.cover()
        elif action == "subtitle":
            if self._has_subtitles is False:
                self.app.notify("该视频暂无在线字幕。", severity="warning")
                return
            subject, label = "字幕下载", f"下载字幕 · {target}"
            req = defaults.subtitle(
                all_tracks=(self.query_one("#opt-sub-strategy", PillGroup).value == "all"),
                parts=parts,
            )
        elif action == "digest":
            subject, label = "视频文稿导出", f"导出视频文稿 · {target}"
            req = defaults.digest(
                output_format=DigestFormat(self.query_one("#opt-digest-format", PillGroup).value),
                comment_depth=CommentDepth(self.query_one("#opt-digest-depth", PillGroup).value),
                parts=parts,
            )
        elif action == "comments":
            built = self._build_comment_request()
            if built is None:
                return
            scope_label, req = built
            subject, label = "评论导出", f"导出{scope_label} · {target}"
        else:
            return

        self.post_message(
            self.ActionRequested(subject=subject, label=label, target=target, request=req)
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "stage-input":
            self._submit_input()
            event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-stage-resolve":
            self._submit_input()
        elif bid in {"btn-stage-clear", "btn-search-close"}:
            self.reset_to_empty()
        elif bid == "btn-search-tab-a":
            self._switch_search_tab("a")
        elif bid == "btn-search-tab-b":
            self._switch_search_tab("b")
        elif bid == "btn-result-close":
            self.query_one("#result-card", Vertical).add_class("hidden")
        elif bid in _ACTION_BUTTONS:
            self.trigger_action(_ACTION_BUTTONS[bid])
        else:
            return
        event.stop()
