"""Bounded video-list extraction (collection, series, favorite, UP space, watchlater)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.errors import (
    BiliError,
    CancelledError,
    ConfigError,
    ErrorCode,
    InvalidReferenceError,
    RateLimitedError,
)
from ..core.events import (
    ArtifactEvent,
    CancelToken,
    EventSink,
    ProgressEvent,
    StageEvent,
    WarningEvent,
    emit_event,
)
from ..core.fs import atomic_publish, resolve_destination, sanitize_segment, staging_dir
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient, unwrap_api_data
from ..core.models import (
    MAX_LIST_LIMIT,
    Artifact,
    ArtifactKind,
    ConflictPolicy,
    ListKind,
    ListRequest,
    TaskResult,
    TaskStatus,
    WarningInfo,
)
from ..core.paths import expand_path
from ..core.wbi import WbiSigner
from ..targets.lists import ParsedListReference, resolve_list_reference
from ..targets.resolver import is_valid_bvid

COLLECTION_API = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
SERIES_META_API = "https://api.bilibili.com/x/series/series"
SERIES_ARCHIVES_API = "https://api.bilibili.com/x/series/archives"
FAVORITE_LIST_API = "https://api.bilibili.com/x/v3/fav/resource/list"
SPACE_ARCHIVES_API = "https://api.bilibili.com/x/space/wbi/arc/search"
WATCHLATER_API = "https://api.bilibili.com/x/v2/history/toview/web"

LIST_PAGE_DELAY = 0.5
_KIND_LABELS: dict[ListKind, str] = {
    ListKind.COLLECTION: "合集",
    ListKind.SERIES: "系列",
    ListKind.FAVORITE: "收藏夹",
    ListKind.SPACE: "UP 主投稿",
    ListKind.WATCHLATER: "稍后再看",
}


@dataclass(frozen=True)
class ListItem:
    """One entry discovered in a Bilibili video list."""

    bvid: str
    title: str
    duration_seconds: Optional[int] = None
    pubdate: Optional[int] = None
    owner_name: str = ""
    invalid: bool = False
    invalid_reason: str = ""


@dataclass(frozen=True)
class VideoList:
    """Resolved bounded video list ready to render as a ``--batch`` manifest."""

    kind: ListKind
    source_url: str
    title: str
    owner_name: str = ""
    owner_mid: Optional[int] = None
    list_id: Optional[int] = None
    total_count: Optional[int] = None
    truncated: bool = False
    items: tuple[ListItem, ...] = ()
    warnings: tuple[WarningInfo, ...] = ()

    @property
    def valid_count(self) -> int:
        return sum(1 for i in self.items if not i.invalid and i.bvid)

    @property
    def invalid_count(self) -> int:
        return len(self.items) - self.valid_count


@dataclass(frozen=True)
class _Page:
    items: list[ListItem]
    raw_count: int
    total: Optional[int] = None
    has_more: Optional[bool] = None
    title: Optional[str] = None
    owner: Optional[str] = None
    owner_mid: Optional[int] = None


_PageFetcher = Callable[[BiliHttpClient, WbiSigner, ParsedListReference, int, int], _Page]


@dataclass(frozen=True)
class _ListSource:
    page_cap: int
    fetch_page: _PageFetcher
    default_title: Callable[[ParsedListReference], str]
    title_from_owner: bool = False
    prefetch_title: Optional[Callable[[BiliHttpClient, ParsedListReference], Optional[str]]] = None


def _one_line(text: object) -> str:
    return " ".join(str(text or "").replace("\r", "\n").split())


def _as_dict(val: object) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: object) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    return val.strip() if isinstance(val, str) else ""


def _as_int(val: object) -> Optional[int]:
    return val if type(val) is int and val >= 0 else None


def _clean_bvid(val: object) -> str:
    return val.strip() if isinstance(val, str) and is_valid_bvid(val) else ""


def _parse_dur(val: object) -> Optional[int]:
    if type(val) is int and val >= 0:
        return val
    if not isinstance(val, str):
        return None
    parts = val.strip().split(":")
    if len(parts) not in {2, 3} or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    return nums[0] * 60 + nums[1] if len(nums) == 2 else nums[0] * 3600 + nums[1] * 60 + nums[2]


def _fmt_dur(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _parse_archives(raw_list: object) -> tuple[list[ListItem], int]:
    entries = _as_list(raw_list)
    items: list[ListItem] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid"))
        if not bvid:
            continue
        items.append(
            ListItem(
                bvid=bvid,
                title=str(raw.get("title") or bvid),
                duration_seconds=_as_int(raw.get("duration")),
                pubdate=_as_int(raw.get("pubdate")),
            )
        )
    return items, len(entries)


# ── Per-source page fetchers (flat, single-responsibility) ────────────────


def _require_id(value: Optional[int], label: str) -> int:
    if value is None or value < 1:
        raise InvalidReferenceError(f"列表链接缺少有效的{label}")
    return value


def _fetch_collection_page(
    http: BiliHttpClient, _wbi: WbiSigner, ref: ParsedListReference, pn: int, ps: int
) -> _Page:
    mid = _require_id(ref.mid, "UP 主 UID")
    season_id = _require_id(ref.list_id, "合集 ID")
    data = unwrap_api_data(
        http.get_json(
            COLLECTION_API,
            params={
                "mid": mid,
                "season_id": season_id,
                "sort_reverse": "false",
                "page_num": pn,
                "page_size": ps,
            },
            headers={"Referer": ref.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取合集列表",
    )
    meta = _as_dict(data.get("meta"))
    items, raw_n = _parse_archives(data.get("archives"))
    total = _as_int(meta.get("total"))
    if total is None:
        total = _as_int(_as_dict(data.get("page")).get("total"))
    return _Page(items, raw_n, total=total, title=_as_str(meta, "name") or None)


def _prefetch_series_title(http: BiliHttpClient, ref: ParsedListReference) -> Optional[str]:
    if ref.list_id is None:
        return None
    try:
        meta = _as_dict(
            unwrap_api_data(
                http.get_json(
                    SERIES_META_API,
                    params={"series_id": ref.list_id},
                    headers={"Referer": ref.canonical_url},
                    timeout=DEFAULT_TIMEOUT,
                ),
                stage="获取系列信息",
            ).get("meta")
        )
        return _as_str(meta, "name") or None
    except BiliError:
        return None


def _fetch_series_page(
    http: BiliHttpClient, _wbi: WbiSigner, ref: ParsedListReference, pn: int, ps: int
) -> _Page:
    mid = _require_id(ref.mid, "UP 主 UID")
    series_id = _require_id(ref.list_id, "系列 ID")
    data = unwrap_api_data(
        http.get_json(
            SERIES_ARCHIVES_API,
            params={
                "mid": mid,
                "series_id": series_id,
                "only_normal": "true",
                "sort": "desc",
                "pn": pn,
                "ps": ps,
            },
            headers={"Referer": ref.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取系列列表",
    )
    items, raw_n = _parse_archives(data.get("archives"))
    return _Page(items, raw_n, total=_as_int(_as_dict(data.get("page")).get("total")))


def _fetch_favorite_page(
    http: BiliHttpClient, _wbi: WbiSigner, ref: ParsedListReference, pn: int, ps: int
) -> _Page:
    media_id = _require_id(ref.list_id, "收藏夹 ID")
    data = unwrap_api_data(
        http.get_json(
            FAVORITE_LIST_API,
            params={
                "media_id": media_id,
                "pn": pn,
                "ps": ps,
                "order": "mtime",
                "type": 0,
                "platform": "web",
            },
            headers={"Referer": ref.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取收藏夹内容",
    )
    info = _as_dict(data.get("info"))
    upper = _as_dict(info.get("upper"))
    medias = _as_list(data.get("medias"))
    parsed: list[ListItem] = []
    for raw in medias:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid") or raw.get("bv_id"))
        it_title = str(raw.get("title") or bvid or "未命名条目")
        it_owner = _as_str(_as_dict(raw.get("upper")), "name")
        if raw.get("attr") == 9 or it_title == "已失效视频":
            parsed.append(
                ListItem(bvid, it_title, owner_name=it_owner, invalid=True, invalid_reason="已失效")
            )
        elif (type(raw.get("type")) is int and raw.get("type") != 2) or not bvid:
            parsed.append(
                ListItem(
                    bvid, it_title, owner_name=it_owner, invalid=True, invalid_reason="非视频条目"
                )
            )
        else:
            pub = _as_int(raw.get("pubtime"))
            parsed.append(
                ListItem(
                    bvid,
                    it_title,
                    duration_seconds=_as_int(raw.get("duration")),
                    pubdate=pub if pub is not None else _as_int(raw.get("ctime")),
                    owner_name=it_owner,
                )
            )
    return _Page(
        parsed,
        len(medias),
        total=_as_int(info.get("media_count")),
        has_more=bool(data.get("has_more")) if medias else False,
        title=_as_str(info, "title") or None,
        owner=_as_str(upper, "name") or None,
        owner_mid=_as_int(upper.get("mid")),
    )


def _fetch_watchlater_page(
    http: BiliHttpClient, _wbi: WbiSigner, ref: ParsedListReference, _pn: int, _ps: int
) -> _Page:
    data = unwrap_api_data(
        http.get_json(
            WATCHLATER_API, headers={"Referer": ref.canonical_url}, timeout=DEFAULT_TIMEOUT
        ),
        stage="获取稍后再看列表",
    )
    raw_list = _as_list(data.get("list"))
    parsed = [
        ListItem(
            bvid=bvid,
            title=str(raw.get("title") or bvid),
            duration_seconds=_as_int(raw.get("duration")),
            pubdate=_as_int(raw.get("pubdate")),
            owner_name=_as_str(_as_dict(raw.get("owner")), "name"),
        )
        for raw in raw_list
        if isinstance(raw, dict) and (bvid := _clean_bvid(raw.get("bvid")))
    ]
    total = _as_int(data.get("count"))
    return _Page(
        parsed, len(raw_list), total=total if total is not None else len(parsed), has_more=False
    )


def _fetch_space_page(
    _http: BiliHttpClient, wbi: WbiSigner, ref: ParsedListReference, pn: int, ps: int
) -> _Page:
    mid = _require_id(ref.mid, "UP 主 UID")
    data = unwrap_api_data(
        wbi.get_signed_json(
            SPACE_ARCHIVES_API,
            {
                "mid": mid,
                "pn": pn,
                "ps": ps,
                "tid": 0,
                "keyword": "",
                "order": "pubdate",
                "order_avoided": "true",
                "platform": "web",
                "web_location": "333.1387",
                "special_type": "",
                "index": 0,
            },
            headers={
                "Referer": f"https://space.bilibili.com/{ref.mid}/video",
                "Origin": "https://space.bilibili.com",
            },
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取 UP 主投稿列表",
    )
    raw_list = _as_list(_as_dict(data.get("list")).get("vlist"))
    parsed: list[ListItem] = []
    owner: Optional[str] = None
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid"))
        if not bvid:
            continue
        author = _as_str(raw, "author")
        if author and owner is None:
            owner = author
        parsed.append(
            ListItem(
                bvid=bvid,
                title=str(raw.get("title") or bvid),
                duration_seconds=_parse_dur(raw.get("length")),
                pubdate=_as_int(raw.get("created")),
                owner_name=author,
            )
        )
    return _Page(
        parsed, len(raw_list), total=_as_int(_as_dict(data.get("page")).get("count")), owner=owner
    )


_SOURCES: dict[ListKind, _ListSource] = {
    ListKind.COLLECTION: _ListSource(30, _fetch_collection_page, lambda r: f"合集 {r.list_id}"),
    ListKind.SERIES: _ListSource(
        30, _fetch_series_page, lambda r: f"系列 {r.list_id}", prefetch_title=_prefetch_series_title
    ),
    ListKind.FAVORITE: _ListSource(20, _fetch_favorite_page, lambda r: f"收藏夹 {r.list_id}"),
    ListKind.WATCHLATER: _ListSource(100, _fetch_watchlater_page, lambda _r: "稍后再看"),
    ListKind.SPACE: _ListSource(
        30, _fetch_space_page, lambda r: f"UP 主 {r.mid} 的投稿", title_from_owner=True
    ),
}


# ── Manifest rendering & atomic export ────────────────────────────────────


def render_batch_manifest(video_list: VideoList, *, note: Optional[str] = None) -> str:
    """Render *video_list* as a comment-annotated UTF-8 ``--batch`` manifest."""
    meta = [f"类型：{_KIND_LABELS[video_list.kind]}"]
    if video_list.title:
        meta.append(f"标题：{_one_line(video_list.title)}")
    if video_list.owner_name:
        meta.append(f"UP：{_one_line(video_list.owner_name)}")

    count = f"有效 {video_list.valid_count} 条"
    if video_list.invalid_count:
        count += f"，已注释失效/非视频 {video_list.invalid_count} 条"
    if video_list.truncated and video_list.total_count is not None:
        count += f"（上限截断，原列表共 {video_list.total_count} 条）"
    elif video_list.truncated:
        count += "（已提前截断）"
    elif video_list.total_count is not None:
        count += f"（列表共 {video_list.total_count} 条）"

    lines = [
        "# bili-dl 批量清单（可直接传入 --batch；删行或在 BV 号前加 # 即可跳过）",
        f"# 来源：{_one_line(video_list.source_url)}",
        "# " + " | ".join(meta),
        f"# 条目：{count}",
    ]
    if note:
        lines.append(f"# 提示：{_one_line(note)}")
    if not video_list.items:
        return "\n".join([*lines, "", "# （当前列表为空）"]) + "\n"

    width = max(2, len(str(len(video_list.items))))
    for idx, item in enumerate(video_list.items, start=1):
        lines.append("")
        title = _one_line(item.title) or "未命名视频"
        if item.invalid or not item.bvid:
            lines.append(
                f"# [{_one_line(item.invalid_reason) or '已失效'}] {idx:0{width}d} | {title}"
            )
            if item.bvid:
                lines.append(f"# {item.bvid}")
            continue
        bits = [f"{idx:0{width}d}", _fmt_dur(item.duration_seconds)]
        if item.pubdate and item.pubdate > 0:
            bits.append(datetime.fromtimestamp(item.pubdate, tz=UTC).strftime("%Y-%m-%d"))
        if item.owner_name and video_list.kind in {ListKind.FAVORITE, ListKind.WATCHLATER}:
            bits.append(_one_line(item.owner_name))
        bits.append(title)
        lines.extend(["# " + " | ".join(bits), item.bvid])
    return "\n".join(lines) + "\n"


def _default_filename(vlist: VideoList) -> str:
    stem = sanitize_segment(vlist.title or _KIND_LABELS[vlist.kind])
    tag = vlist.list_id if vlist.list_id is not None else (vlist.owner_mid or "all")
    return f"{stem} [{vlist.kind.value}_{tag}].txt"


class ListService:
    """Bounded pagination fetcher and atomic batch-manifest exporter for Bilibili lists."""

    def __init__(self, config: AppConfig, *, page_delay: float = LIST_PAGE_DELAY) -> None:
        self.config = config
        self.page_delay = max(0.0, float(page_delay))

    def _sleep(self, cancel: Optional[CancelToken]) -> None:
        if self.page_delay <= 0:
            return
        if cancel is not None:
            if cancel.wait(self.page_delay):
                cancel.raise_if_cancelled()
            return
        time.sleep(self.page_delay)

    @staticmethod
    def _append_page_items(
        items: list[ListItem],
        seen: set[str],
        page_items: Sequence[ListItem],
        max_items: int,
    ) -> tuple[int, bool]:
        added = 0
        for idx, entry in enumerate(page_items):
            if len(items) >= max_items:
                hit_limit = any(not tail.bvid or tail.bvid not in seen for tail in page_items[idx:])
                return added, hit_limit
            if entry.bvid:
                if entry.bvid in seen:
                    continue
                seen.add(entry.bvid)
            items.append(entry)
            added += 1
        return added, False

    def fetch(
        self,
        http: BiliHttpClient,
        wbi: WbiSigner,
        target: str,
        request: ListRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoList:
        """Fetch bounded video items from a collection, series, favorite, UP space, or watchlater."""
        if type(request.max_items) is not int or not (1 <= request.max_items <= MAX_LIST_LIMIT):
            raise ConfigError(
                ErrorCode.CONFIG_INVALID, f"列表提取上限必须是 1 到 {MAX_LIST_LIMIT} 之间的整数"
            )

        task_id = uuid.uuid4().hex[:8]
        if cancel is not None:
            cancel.raise_if_cancelled()

        emit_event(on_event, StageEvent(task_id=task_id, stage="resolving", detail=target))
        ref = resolve_list_reference(http, target)
        emit_event(
            on_event, StageEvent(task_id=task_id, stage="fetching_list", detail=ref.canonical_url)
        )

        source = _SOURCES[ref.kind]
        title = (
            source.prefetch_title(http, ref) if source.prefetch_title else None
        ) or source.default_title(ref)
        items: list[ListItem] = []
        seen: set[str] = set()
        warnings: list[WarningInfo] = []
        owner, owner_mid = "", ref.mid
        total: Optional[int] = None
        truncated = False
        reached_end = False
        hit_limit = False
        raw_seen = 0
        pn, ps = 1, min(source.page_cap, request.max_items)

        while len(items) < request.max_items:
            if cancel is not None:
                cancel.raise_if_cancelled()
            if pn > 1:
                self._sleep(cancel)
            try:
                page = source.fetch_page(http, wbi, ref, pn, ps)
            except RateLimitedError:
                if pn == 1:
                    raise
                msg = f"后续分页触发 B 站风控或限流，已保留前 {len(items)} 条记录"
                warnings.append(WarningInfo(code="list_rate_limited", message=msg))
                emit_event(
                    on_event, WarningEvent(task_id=task_id, code="list_rate_limited", message=msg)
                )
                truncated = True
                break

            title = page.title or title
            owner = owner or (page.owner or "")
            owner_mid = owner_mid if owner_mid is not None else page.owner_mid
            total = total if total is not None else page.total
            if page.raw_count == 0:
                reached_end = True
                break
            raw_seen += page.raw_count

            added, hit_limit = self._append_page_items(items, seen, page.items, request.max_items)

            emit_event(
                on_event,
                ProgressEvent(
                    task_id=task_id,
                    label="提取列表",
                    completed=len(items),
                    total=min(total, request.max_items) if total is not None else request.max_items,
                    unit="items",
                ),
            )
            if hit_limit:
                break
            if page.has_more is False:
                reached_end = True
                break
            if total is not None and raw_seen >= total:
                reached_end = True
                break
            if page.has_more is None and total is None and page.raw_count < ps:
                reached_end = True
                break
            if added == 0:
                break
            pn += 1

        if hit_limit or (not reached_end and len(items) >= request.max_items):
            truncated = True
        if source.title_from_owner and owner:
            title = f"{owner} 的投稿"

        return VideoList(
            kind=ref.kind,
            source_url=ref.canonical_url,
            title=title,
            owner_name=owner,
            owner_mid=owner_mid,
            list_id=ref.list_id,
            total_count=total,
            truncated=truncated,
            items=tuple(items),
            warnings=tuple(warnings),
        )

    def publish_list(
        self,
        vlist: VideoList,
        request: ListRequest,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
        task_id: Optional[str] = None,
    ) -> TaskResult:
        """Atomically persist an already-fetched :class:`VideoList` as a batch manifest."""
        tid = task_id or uuid.uuid4().hex[:8]
        effective_target = target or vlist.source_url
        warnings = list(vlist.warnings)

        def add_warning(code: str, message: str) -> None:
            info = WarningInfo(code, message)
            warnings.append(info)
            emit_event(on_event, WarningEvent(task_id=tid, code=code, message=message))

        try:
            explicit_file = (
                expand_path(request.output_file) if request.output_file is not None else None
            )
            if explicit_file is not None:
                desired_path = explicit_file
                out_dir = desired_path.parent
            else:
                out_dir = self.config.resolved_output_dir(request.output_dir)
                desired_path = out_dir / _default_filename(vlist)

            meta = {
                "kind": str(vlist.kind),
                "title": vlist.title,
                "valid_count": vlist.valid_count,
                "invalid_count": vlist.invalid_count,
                "truncated": vlist.truncated,
            }
            dest, should_skip = resolve_destination(desired_path, request.conflict)
            if should_skip:
                art = Artifact(ArtifactKind.LIST, dest, skipped=True, metadata=meta)
                emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
                return TaskResult(
                    effective_target,
                    TaskStatus.SKIPPED,
                    artifacts=(art,),
                    warnings=tuple(warnings),
                )

            content = render_batch_manifest(vlist, note=warnings[0].message if warnings else None)
            emit_event(on_event, StageEvent(task_id=tid, stage="writing", detail=dest.name))
            with staging_dir(out_dir, on_warning=add_warning) as stage:
                tmp_path = stage / "list.txt"
                tmp_path.write_text(content, encoding="utf-8", newline="\n")
                published, skipped = atomic_publish(
                    tmp_path, desired_path, request.conflict, cancel=cancel
                )

            art = Artifact(ArtifactKind.LIST, published, skipped=skipped, metadata=meta)
            emit_event(on_event, ArtifactEvent(task_id=tid, artifact=art))
            status = TaskStatus.SKIPPED if skipped else TaskStatus.SUCCEEDED
            return TaskResult(effective_target, status, artifacts=(art,), warnings=tuple(warnings))
        except CancelledError as exc:
            return TaskResult(
                effective_target,
                TaskStatus.CANCELLED,
                warnings=tuple(warnings),
                error=exc.to_info(),
            )
        except BiliError as exc:
            return TaskResult(
                effective_target, TaskStatus.FAILED, warnings=tuple(warnings), error=exc.to_info()
            )

    def export(
        self,
        http: BiliHttpClient,
        wbi: WbiSigner,
        target: str,
        request: ListRequest,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        """Fetch a video list and atomically publish a ``--batch`` manifest ``.txt`` file."""
        task_id = uuid.uuid4().hex[:8]
        warnings: list[WarningInfo] = []
        try:
            explicit_file = (
                expand_path(request.output_file) if request.output_file is not None else None
            )
            if explicit_file is not None and request.conflict == ConflictPolicy.SKIP:
                resolved, should_skip = resolve_destination(explicit_file, request.conflict)
                if should_skip:
                    art = Artifact(ArtifactKind.LIST, resolved, skipped=True)
                    emit_event(on_event, ArtifactEvent(task_id=task_id, artifact=art))
                    return TaskResult(target, TaskStatus.SKIPPED, artifacts=(art,))

            vlist = self.fetch(http, wbi, target, request, on_event=on_event, cancel=cancel)
            warnings.extend(vlist.warnings)
            if cancel is not None:
                cancel.raise_if_cancelled()

            return self.publish_list(
                vlist,
                request,
                target=target,
                on_event=on_event,
                cancel=cancel,
                task_id=task_id,
            )
        except CancelledError as exc:
            return TaskResult(
                target, TaskStatus.CANCELLED, warnings=tuple(warnings), error=exc.to_info()
            )
        except BiliError as exc:
            return TaskResult(
                target, TaskStatus.FAILED, warnings=tuple(warnings), error=exc.to_info()
            )
