"""Unified Bilibili discovery engine: search planning, bounded pagination, and manifest export."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.errors import BiliError, CancelledError, ConfigError, ErrorCode, RateLimitedError
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    ProgressEvent,
    StageEvent,
    WarningCollector,
    emit_event,
    sleep_or_cancel,
)
from ..core.fs import atomic_publish, resolve_destination, sanitize_segment, staging_dir
from ..core.http import BiliHttpClient
from ..core.models import (
    DEFAULT_GLOBAL_SEARCH_LIMIT,
    DEFAULT_SCOPE_SEARCH_LIMIT,
    MAX_GLOBAL_SEARCH_LIMIT,
    MAX_SCOPE_SEARCH_LIMIT,
    Artifact,
    ArtifactKind,
    ScopeKind,
    SearchRequest,
    SearchSort,
    SearchType,
    StorageBucket,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.paths import expand_path
from ..core.wbi import WbiSigner
from ..targets.query import GLOBAL_SCOPE, QueryScope, resolve_scope
from ._search_adapters import (
    _ADAPTERS,
    _GLOBAL_USER_SORT,
    COLLECTION_API,
    FAVORITE_LIST_API,
    GLOBAL_SEARCH_API,
    SERIES_ARCHIVES_API,
    SERIES_META_API,
    SPACE_ARCHIVES_API,
    SPACE_SEASONS_SERIES_API,
    WATCHLATER_API,
    CollectionItem,
    SearchItem,
    UserItem,
    VideoItem,
    _clean_collection_title,
    _FetchContext,
    _one_line,
    _SearchAdapter,
)

__all__ = [
    "COLLECTION_API",
    "FAVORITE_LIST_API",
    "GLOBAL_SEARCH_API",
    "SEARCH_PAGE_DELAY",
    "SERIES_ARCHIVES_API",
    "SERIES_META_API",
    "SPACE_ARCHIVES_API",
    "SPACE_SEASONS_SERIES_API",
    "WATCHLATER_API",
    "CollectionItem",
    "SearchItem",
    "SearchPlan",
    "SearchResult",
    "SearchService",
    "UserItem",
    "VideoItem",
    "render_search_manifest",
    "requires_auth_for_query",
    "resolve_search_plan",
]

SEARCH_PAGE_DELAY = 0.5
_MAX_SEARCH_PAGES = 60

_SCOPE_LABELS: dict[ScopeKind, str] = {
    ScopeKind.GLOBAL: "全站检索",
    ScopeKind.SPACE: "UP 主空间",
    ScopeKind.COLLECTION: "合集",
    ScopeKind.SERIES: "系列",
    ScopeKind.FAVORITE: "收藏夹",
    ScopeKind.WATCHLATER: "稍后再看",
}

_ARCHIVE_DIR_SCOPES = frozenset(
    {ScopeKind.COLLECTION, ScopeKind.SERIES, ScopeKind.FAVORITE, ScopeKind.SPACE}
)


# ── Domain Result & Plan Value Objects (frozen=True) ──────────────────────


@dataclass(frozen=True)
class SearchPlan:
    """Validated orthogonal search parameters computed once at entry."""

    result_kind: SearchType
    sort: SearchSort
    max_items: int
    keyword: str


@dataclass(frozen=True)
class SearchResult:
    """Immutable search / discovery result carrying typed items and non-fatal warnings."""

    scope: QueryScope
    result_kind: SearchType
    keyword: str
    sort: SearchSort
    title: str
    owner_name: str = ""
    owner_mid: Optional[int] = None
    complete: bool = False
    total_count: Optional[int] = None
    truncated: bool = False
    items: tuple[SearchItem, ...] = ()
    warnings: tuple[WarningInfo, ...] = ()

    @property
    def valid_count(self) -> int:
        if self.result_kind != SearchType.VIDEO:
            return len(self.items)
        return sum(
            1
            for item in self.items
            if isinstance(item, VideoItem) and not item.invalid and item.bvid
        )

    @property
    def invalid_count(self) -> int:
        return len(self.items) - self.valid_count

    @property
    def archive_subdir(self) -> Optional[str]:
        if self.result_kind != SearchType.VIDEO or self.scope.kind not in _ARCHIVE_DIR_SCOPES:
            return None
        clean = _clean_collection_title(self.title)
        return clean or None

    def to_manifest(self, *, note: Optional[str] = None) -> str:
        """Render video results into a comment-annotated UTF-8 ``--batch`` manifest."""
        return render_search_manifest(self, note=note)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope.to_dict(),
            "result_kind": self.result_kind.value,
            "keyword": self.keyword,
            "sort": self.sort.value,
            "title": self.title,
            "owner_name": self.owner_name,
            "owner_mid": self.owner_mid,
            "archive_subdir": self.archive_subdir,
            "complete": self.complete,
            "total_count": self.total_count,
            "truncated": self.truncated,
            "valid_count": self.valid_count,
            "invalid_count": self.invalid_count,
            "items": [item.to_dict() for item in self.items],
            "warnings": [w.to_dict() for w in self.warnings],
        }


# ── Helpers & Manifest Rendering ──────────────────────────────────────────


def _fmt_dur(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _item_dedupe_key(item: SearchItem) -> Optional[str]:
    if isinstance(item, VideoItem):
        return f"v:{item.bvid}" if item.bvid else None
    if isinstance(item, UserItem):
        return f"u:{item.mid}"
    return f"c:{item.kind}:{item.list_id}"


def _matches_keyword(item: SearchItem, needle_lower: str) -> bool:
    if isinstance(item, VideoItem):
        if item.invalid:
            return False
        hay = f"{item.title} {item.owner_name} {item.bvid}".lower()
        return needle_lower in hay
    if isinstance(item, CollectionItem):
        hay = f"{item.title} {item.description}".lower()
        return needle_lower in hay
    return needle_lower in f"{item.uname} {item.sign}".lower()


def _render_manifest_header(result: SearchResult, note: Optional[str]) -> list[str]:
    meta = [f"类型：{_SCOPE_LABELS[result.scope.kind]}"]
    if result.title:
        meta.append(f"标题：{_one_line(result.title)}")
    if result.owner_name:
        meta.append(f"UP：{_one_line(result.owner_name)}")
    if result.keyword:
        meta.append(f"关键词：{_one_line(result.keyword)}")

    count = f"有效 {result.valid_count} 条"
    if result.invalid_count:
        count += f"，已注释失效/非视频 {result.invalid_count} 条"
    if result.truncated and result.total_count is not None:
        count += f"（上限截断，原列表共 {result.total_count} 条）"
    elif result.truncated:
        count += "（已提前截断）"
    elif result.total_count is not None:
        count += f"（列表共 {result.total_count} 条）"

    lines = [
        "# bili-dl 批量清单（可直接传入 --batch；删行或在 BV 号前加 # 即可跳过）",
        f"# 来源：{_one_line(result.scope.canonical_url)}",
        "# " + " | ".join(meta),
        f"# 条目：{count}",
    ]
    if result.archive_subdir:
        lines.append(f"# @dir: {result.archive_subdir}")
    if note:
        lines.append(f"# 提示：{_one_line(note)}")
    return lines


def _render_manifest_entry(idx: int, width: int, item: VideoItem, *, show_owner: bool) -> list[str]:
    title = _one_line(item.title) or "未命名视频"
    if item.invalid or not item.bvid:
        entry = [f"# [{_one_line(item.invalid_reason) or '已失效'}] {idx:0{width}d} | {title}"]
        if item.bvid:
            entry.append(f"# {item.bvid}")
        return entry

    bits = [f"{idx:0{width}d}", _fmt_dur(item.duration_seconds)]
    if item.pubdate and item.pubdate > 0:
        bits.append(datetime.fromtimestamp(item.pubdate, tz=UTC).strftime("%Y-%m-%d"))
    if item.owner_name and show_owner:
        bits.append(_one_line(item.owner_name))
    bits.append(title)
    return ["# " + " | ".join(bits), item.bvid]


def render_search_manifest(result: SearchResult, *, note: Optional[str] = None) -> str:
    """Render a video :class:`SearchResult` as a comment-annotated UTF-8 ``--batch`` manifest."""
    if result.result_kind != SearchType.VIDEO:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "仅视频检索结果支持导出批量清单")

    lines = _render_manifest_header(result, note)
    if not result.items:
        return "\n".join([*lines, "", "# （当前结果为空）"]) + "\n"

    width = max(2, len(str(len(result.items))))
    show_owner = result.scope.kind in {ScopeKind.GLOBAL, ScopeKind.FAVORITE, ScopeKind.WATCHLATER}
    for idx, item in enumerate(result.items, start=1):
        if not isinstance(item, VideoItem):
            continue
        lines.append("")
        lines.extend(_render_manifest_entry(idx, width, item, show_owner=show_owner))
    return "\n".join(lines) + "\n"


def _default_filename(result: SearchResult) -> str:
    stem = sanitize_segment(result.title or _SCOPE_LABELS[result.scope.kind])
    tag = (
        result.scope.list_id
        if result.scope.list_id is not None
        else (result.scope.mid or result.result_kind.value)
    )
    return f"{stem} [{result.scope.kind.value}_{tag}].txt"


# ── Validation & Service ──────────────────────────────────────────────────


def resolve_search_plan(request: SearchRequest, scope: QueryScope) -> SearchPlan:
    """Validate orthogonal ``(scope, search_type, keyword, sort, max_items)`` once at entry."""
    keyword = request.keyword.strip()
    result_kind = request.search_type or scope.default_type
    if (scope.kind, result_kind) not in _ADAPTERS:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"范围 {_SCOPE_LABELS[scope.kind]} 不支持检索类型 {result_kind.value}",
        )
    if scope.kind == ScopeKind.GLOBAL and not keyword:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID, "全站搜索必须提供非空关键词，或通过 --in 指定范围链接"
        )

    if request.sort != SearchSort.DEFAULT:
        if scope.kind == ScopeKind.GLOBAL and result_kind == SearchType.USER:
            if request.sort not in _GLOBAL_USER_SORT:
                raise ConfigError(
                    ErrorCode.CONFIG_INVALID,
                    "UP 主搜索仅支持 default（默认）或 views（粉丝数）排序",
                )
        elif scope.kind in {ScopeKind.COLLECTION, ScopeKind.SERIES, ScopeKind.WATCHLATER} or (
            scope.kind == ScopeKind.SPACE and result_kind == SearchType.COLLECTION
        ):
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"{_SCOPE_LABELS[scope.kind]}（{result_kind.value}）仅支持默认顺序，不支持 --sort {request.sort.value}",
            )

    if scope.kind == ScopeKind.GLOBAL:
        default_limit, upper_limit = DEFAULT_GLOBAL_SEARCH_LIMIT, MAX_GLOBAL_SEARCH_LIMIT
    else:
        default_limit, upper_limit = DEFAULT_SCOPE_SEARCH_LIMIT, MAX_SCOPE_SEARCH_LIMIT

    max_items = default_limit if request.max_items is None else request.max_items
    if type(max_items) is not int or not (1 <= max_items <= upper_limit):
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"结果上限必须是 1 到 {upper_limit} 之间的整数",
        )
    return SearchPlan(
        result_kind=result_kind, sort=request.sort, max_items=max_items, keyword=keyword
    )


def requires_auth_for_query(scope: QueryScope, result_kind: SearchType) -> bool:
    """Return True if the Bilibili endpoint strictly requires a logged-in SESSDATA session."""
    return scope.kind == ScopeKind.WATCHLATER or (
        scope.kind == ScopeKind.SPACE and result_kind == SearchType.VIDEO
    )


class SearchService:
    """Bounded pagination search & container discovery engine with atomic manifest publishing."""

    def __init__(self, config: AppConfig, *, page_delay: float = SEARCH_PAGE_DELAY) -> None:
        self.config = config
        self.page_delay = max(0.0, float(page_delay))

    def _sleep(self, cancel: Optional[CancelToken]) -> None:
        sleep_or_cancel(self.page_delay, cancel)

    @staticmethod
    def _append_page_items(
        items: list[SearchItem],
        seen: set[str],
        page_items: Sequence[SearchItem],
        limit: int,
    ) -> tuple[int, bool]:
        added = 0
        for idx, entry in enumerate(page_items):
            if len(items) >= limit:
                hit_limit = any(
                    (k := _item_dedupe_key(tail)) is None or k not in seen
                    for tail in page_items[idx:]
                )
                return added, hit_limit
            key = _item_dedupe_key(entry)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            items.append(entry)
            added += 1
        return added, False

    @dataclass
    class _LoopState:
        items: list[SearchItem]
        title: str
        owner: str
        owner_mid: Optional[int]
        total: Optional[int]
        rate_truncated: bool
        cap_truncated: bool
        reached_end: bool

        @property
        def source_truncated(self) -> bool:
            return self.rate_truncated or self.cap_truncated

    def _collect_pages(
        self,
        http: BiliHttpClient,
        wbi: WbiSigner,
        scope: QueryScope,
        adapter: _SearchAdapter,
        *,
        plan: SearchPlan,
        fetch_cap: int,
        task_id: str,
        warnings: WarningCollector,
        on_event: Optional[EventSink],
        cancel: Optional[CancelToken],
    ) -> _LoopState:
        title = (
            adapter.prefetch_title(http, scope) if adapter.prefetch_title else None
        ) or adapter.default_title(scope, plan.keyword)
        items: list[SearchItem] = []
        seen: set[str] = set()
        owner, owner_mid = "", scope.mid
        total: Optional[int] = None
        rate_truncated = False
        reached_end = False
        hit_limit = False
        hit_page_cap = False
        raw_seen = 0
        pn, ps = 1, min(adapter.page_cap, fetch_cap)

        while len(items) < fetch_cap:
            if pn > _MAX_SEARCH_PAGES:
                hit_page_cap = True
                break
            if cancel is not None:
                cancel.raise_if_cancelled()
            if pn > 1:
                self._sleep(cancel)
            try:
                page = adapter.fetch_page(
                    _FetchContext(
                        http, wbi, scope, plan.result_kind, plan.keyword, plan.sort, pn, ps
                    )
                )
            except RateLimitedError:
                if pn == 1:
                    raise
                warnings(
                    "search_rate_limited",
                    f"后续分页触发 B 站风控或限流，已保留前 {len(items)} 条记录",
                )
                rate_truncated = True
                break

            title = page.title or title
            owner = owner or (page.owner or "")
            owner_mid = owner_mid if owner_mid is not None else page.owner_mid
            total = total if total is not None else page.total
            if page.raw_count == 0:
                reached_end = True
                break
            raw_seen += page.raw_count

            added, hit_limit = self._append_page_items(items, seen, page.items, fetch_cap)
            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label="检索内容",
                    completed=len(items),
                    total=min(total, fetch_cap) if total is not None else fetch_cap,
                    unit="items",
                ),
            )
            if hit_limit:
                break
            if (
                page.has_more is False
                or (total is not None and raw_seen >= total)
                or (page.has_more is None and total is None and page.raw_count < ps)
            ):
                reached_end = True
                break
            if added == 0:
                break
            pn += 1

        cap_truncated = hit_limit or hit_page_cap or (not reached_end and len(items) >= fetch_cap)
        return self._LoopState(
            items=items,
            title=title,
            owner=owner,
            owner_mid=owner_mid,
            total=total,
            rate_truncated=rate_truncated,
            cap_truncated=cap_truncated,
            reached_end=reached_end,
        )

    def search_resolved(
        self,
        http: BiliHttpClient,
        wbi: WbiSigner,
        scope: QueryScope,
        request: SearchRequest,
        *,
        plan: Optional[SearchPlan] = None,
        initial_warnings: Sequence[WarningInfo] = (),
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        task_id: Optional[str] = None,
    ) -> SearchResult:
        """Execute a validated search against an already-resolved :class:`QueryScope`."""
        eff_plan = plan or resolve_search_plan(request, scope)
        tid = task_id or uuid.uuid4().hex[:8]
        if cancel is not None:
            cancel.raise_if_cancelled()

        adapter = _ADAPTERS[(scope.kind, eff_plan.result_kind)]
        local_filter = bool(eff_plan.keyword and not adapter.server_keyword)
        fetch_cap = MAX_SCOPE_SEARCH_LIMIT if local_filter else eff_plan.max_items

        detail = f"{scope.canonical_url}" + (f" · {eff_plan.keyword}" if eff_plan.keyword else "")
        emit_event(on_event, StageEvent(task_id=tid, stage="searching", detail=detail))

        warnings = WarningCollector(tid, on_event, initial=initial_warnings)
        state = self._collect_pages(
            http,
            wbi,
            scope,
            adapter,
            plan=eff_plan,
            fetch_cap=fetch_cap,
            task_id=tid,
            warnings=warnings,
            on_event=on_event,
            cancel=cancel,
        )

        items = state.items
        if local_filter:
            needle = eff_plan.keyword.lower()
            filtered = [entry for entry in items if _matches_keyword(entry, needle)]
            if state.cap_truncated and not state.rate_truncated:
                warnings(
                    "search_local_filter_truncated",
                    f"源列表已达拉取上限（{len(items)} 条），本地关键词过滤可能未覆盖更早条目",
                )
            truncated = state.source_truncated or len(filtered) > eff_plan.max_items
            items = filtered[: eff_plan.max_items]
            complete = not truncated
        else:
            truncated = state.source_truncated
            complete = state.reached_end and not truncated

        title = (
            f"{state.owner} 的投稿" if (adapter.title_from_owner and state.owner) else state.title
        )
        return SearchResult(
            scope=scope,
            result_kind=eff_plan.result_kind,
            keyword=eff_plan.keyword,
            sort=eff_plan.sort,
            title=title,
            owner_name=state.owner,
            owner_mid=state.owner_mid,
            complete=complete,
            total_count=state.total,
            truncated=truncated,
            items=tuple(items),
            warnings=warnings.as_tuple(),
        )

    def search(
        self,
        http: BiliHttpClient,
        wbi: WbiSigner,
        request: SearchRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        task_id: Optional[str] = None,
    ) -> SearchResult:
        """Resolve *request.scope* (or global) and execute bounded discovery."""
        tid = task_id or uuid.uuid4().hex[:8]
        if cancel is not None:
            cancel.raise_if_cancelled()

        if request.scope and request.scope.strip():
            emit_event(on_event, StageEvent(task_id=tid, stage="resolving", detail=request.scope))
            scope = resolve_scope(http, request.scope, allow_bare_uid=True)
        else:
            scope = GLOBAL_SCOPE
        plan = resolve_search_plan(request, scope)
        return self.search_resolved(
            http,
            wbi,
            scope,
            request,
            plan=plan,
            on_event=on_event,
            cancel=cancel,
            task_id=tid,
        )

    def publish_manifest(
        self,
        result: SearchResult,
        request: SearchRequest,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        task_id: Optional[str] = None,
    ) -> TaskResult:
        """Atomically persist a video :class:`SearchResult` as a ``--batch`` manifest in ``DOC``."""
        tid = task_id or uuid.uuid4().hex[:8]
        effective_target = target or result.scope.canonical_url
        warnings = WarningCollector(tid, on_event, initial=result.warnings)

        try:
            content = render_search_manifest(result, note=warnings[0].message if warnings else None)
            explicit_file = (
                expand_path(request.output_file) if request.output_file is not None else None
            )
            if explicit_file is not None:
                desired_path = explicit_file
                out_dir = desired_path.parent
            else:
                out_dir = self.config.resolve_dir(StorageBucket.DOC, override=request.output_dir)
                desired_path = out_dir / _default_filename(result)

            meta = {
                "scope": result.scope.kind.value,
                "result_kind": result.result_kind.value,
                "title": result.title,
                "valid_count": result.valid_count,
                "invalid_count": result.invalid_count,
                "truncated": result.truncated,
            }
            dest, should_skip = resolve_destination(desired_path, request.conflict)
            if should_skip:
                art = Artifact(ArtifactKind.MANIFEST, dest, skipped=True, metadata=meta)
                emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
                return TaskResult(
                    effective_target,
                    TaskStatus.SKIPPED,
                    artifacts=(art,),
                    warnings=warnings.as_tuple(),
                )

            emit_event(on_event, StageEvent(task_id=tid, stage="writing", detail=dest.name))
            with staging_dir(out_dir, on_warning=warnings) as stage:
                tmp_path = stage / "manifest.txt"
                tmp_path.write_text(content, encoding="utf-8", newline="\n")
                published, skipped = atomic_publish(
                    tmp_path, desired_path, request.conflict, cancel=cancel
                )

            art = Artifact(ArtifactKind.MANIFEST, published, skipped=skipped, metadata=meta)
            emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
            status = TaskStatus.SKIPPED if skipped else TaskStatus.SUCCEEDED
            return TaskResult(
                effective_target, status, artifacts=(art,), warnings=warnings.as_tuple()
            )
        except CancelledError as exc:
            return TaskResult(
                effective_target,
                TaskStatus.CANCELLED,
                warnings=warnings.as_tuple(),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                effective_target,
                TaskStatus.FAILED,
                warnings=warnings.as_tuple(),
                error=exc.to_info(),
            )
