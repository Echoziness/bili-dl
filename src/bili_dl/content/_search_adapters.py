"""Internal Bilibili search/list protocol adapters and item value objects.

Kept separate from ``content/search.py`` so upstream Bilibili endpoint churn
stays isolated from search orchestration, validation, and manifest rendering.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Optional, TypeAlias

from ..core.errors import BiliError, InvalidReferenceError, RateLimitedError
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient, unwrap_api_data
from ..core.models import ScopeKind, SearchSort, SearchType
from ..core.wbi import WbiSigner
from ..targets.query import QueryScope
from ..targets.resolver import _normalize_cover_url, is_valid_bvid

GLOBAL_SEARCH_API = "https://api.bilibili.com/x/web-interface/wbi/search/type"
SPACE_ARCHIVES_API = "https://api.bilibili.com/x/space/wbi/arc/search"
SPACE_SEASONS_SERIES_API = "https://api.bilibili.com/x/polymer/web-space/seasons_series_list"
COLLECTION_API = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
SERIES_META_API = "https://api.bilibili.com/x/series/series"
SERIES_ARCHIVES_API = "https://api.bilibili.com/x/series/archives"
FAVORITE_LIST_API = "https://api.bilibili.com/x/v3/fav/resource/list"
WATCHLATER_API = "https://api.bilibili.com/x/v2/history/toview/web"

_EM_TAG_RE = re.compile(r"</?em\b[^>]*>", flags=re.IGNORECASE)
_COLLECTION_PREFIX_RE = re.compile(r"^合集\s*[·・]\s*")

_GLOBAL_VIDEO_SORT: dict[SearchSort, str] = {
    SearchSort.DEFAULT: "totalrank",
    SearchSort.NEWEST: "pubdate",
    SearchSort.VIEWS: "click",
    SearchSort.FAVORITES: "stow",
}
_GLOBAL_USER_SORT: dict[SearchSort, str] = {
    SearchSort.DEFAULT: "0",
    SearchSort.VIEWS: "fans",
}
_SPACE_VIDEO_SORT: dict[SearchSort, str] = {
    SearchSort.DEFAULT: "pubdate",
    SearchSort.NEWEST: "pubdate",
    SearchSort.VIEWS: "click",
    SearchSort.FAVORITES: "stow",
}
_FAVORITE_SORT: dict[SearchSort, str] = {
    SearchSort.DEFAULT: "mtime",
    SearchSort.NEWEST: "pubtime",
    SearchSort.VIEWS: "view",
    SearchSort.FAVORITES: "mtime",
}


# ── Item Value Objects (all frozen=True) ──────────────────────────────────


@dataclass(frozen=True)
class VideoItem:
    """One video entry discovered across global search or any container scope."""

    bvid: str
    title: str
    owner_name: str = ""
    owner_mid: Optional[int] = None
    duration_seconds: Optional[int] = None
    pubdate: Optional[int] = None
    play_count: Optional[int] = None
    cover_url: Optional[str] = None
    invalid: bool = False
    invalid_reason: str = ""

    @property
    def url(self) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}" if self.bvid else ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "video",
            "bvid": self.bvid,
            "url": self.url,
            "title": self.title,
            "owner_name": self.owner_name,
            "owner_mid": self.owner_mid,
            "duration_seconds": self.duration_seconds,
            "pubdate": self.pubdate,
            "play_count": self.play_count,
            "cover_url": self.cover_url,
            "invalid": self.invalid,
        }
        if self.invalid_reason:
            payload["invalid_reason"] = self.invalid_reason
        return payload


@dataclass(frozen=True)
class UserItem:
    """One Bilibili creator (UP) discovered via global user search."""

    mid: int
    uname: str
    fans: Optional[int] = None
    videos: Optional[int] = None
    sign: str = ""
    avatar_url: Optional[str] = None
    verified_desc: str = ""

    @property
    def space_url(self) -> str:
        return f"https://space.bilibili.com/{self.mid}"

    @property
    def collections_url(self) -> str:
        return f"https://space.bilibili.com/{self.mid}/lists"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "user",
            "mid": self.mid,
            "uname": self.uname,
            "fans": self.fans,
            "videos": self.videos,
            "sign": self.sign,
            "avatar_url": self.avatar_url,
            "verified_desc": self.verified_desc,
            "space_url": self.space_url,
            "collections_url": self.collections_url,
        }


@dataclass(frozen=True)
class CollectionItem:
    """One season (collection) or series exposed by a creator's space."""

    kind: Literal["collection", "series"]
    list_id: int
    mid: int
    title: str
    total_count: Optional[int] = None
    cover_url: Optional[str] = None
    description: str = ""
    canonical_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "list_id": self.list_id,
            "mid": self.mid,
            "title": self.title,
            "total_count": self.total_count,
            "cover_url": self.cover_url,
            "description": self.description,
            "canonical_url": self.canonical_url,
        }


SearchItem: TypeAlias = VideoItem | UserItem | CollectionItem


# ── Field Normalization Helpers ───────────────────────────────────────────


def _one_line(text: object) -> str:
    return " ".join(str(text or "").replace("\r", "\n").split())


def _clean_html_text(text: object) -> str:
    return _one_line(html.unescape(_EM_TAG_RE.sub("", str(text or ""))))


def _clean_collection_title(title: str) -> str:
    return _COLLECTION_PREFIX_RE.sub("", _one_line(title)).strip()


def _as_dict(val: object) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: object) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    return val.strip() if isinstance(val, str) else ""


def _as_int(val: object) -> Optional[int]:
    if type(val) is int and val >= 0:
        return val
    if isinstance(val, str) and val.strip().isascii() and val.strip().isdigit():
        return int(val.strip())
    return None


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


def _check_search_voucher(data: dict[str, Any]) -> None:
    """Detect Bilibili's silent HTTP 200 + code=0 + v_voucher anti-bot trap."""
    if data.get("v_voucher"):
        raise RateLimitedError("搜索触发 B 站人机验证风控（v_voucher），请稍后重试或扫码登录")


def _require_id(value: Optional[int], label: str) -> int:
    if value is None or value < 1:
        raise InvalidReferenceError(f"范围链接缺少有效的{label}")
    return value


def _parse_archive_videos(raw_list: object) -> tuple[list[SearchItem], int]:
    entries = _as_list(raw_list)
    items: list[SearchItem] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid"))
        if not bvid:
            continue
        stat = _as_dict(raw.get("stat"))
        items.append(
            VideoItem(
                bvid=bvid,
                title=_one_line(raw.get("title")) or bvid,
                duration_seconds=_as_int(raw.get("duration")),
                pubdate=_as_int(raw.get("pubdate")),
                play_count=_as_int(stat.get("view")),
                cover_url=_normalize_cover_url(raw.get("pic")),
            )
        )
    return items, len(entries)


# ── Per-Scope Page Fetchers & Flat Registry ───────────────────────────────


@dataclass(frozen=True)
class _Page:
    items: list[SearchItem]
    raw_count: int
    total: Optional[int] = None
    has_more: Optional[bool] = None
    title: Optional[str] = None
    owner: Optional[str] = None
    owner_mid: Optional[int] = None


@dataclass(frozen=True)
class _FetchContext:
    http: BiliHttpClient
    wbi: WbiSigner
    scope: QueryScope
    result_kind: SearchType
    keyword: str
    sort: SearchSort
    pn: int
    ps: int


_PageFetcher = Callable[[_FetchContext], _Page]


@dataclass(frozen=True)
class _SearchAdapter:
    page_cap: int
    fetch_page: _PageFetcher
    default_title: Callable[[QueryScope, str], str]
    server_keyword: bool = False
    title_from_owner: bool = False
    prefetch_title: Optional[Callable[[BiliHttpClient, QueryScope], Optional[str]]] = None


def _fetch_global_video_page(ctx: _FetchContext) -> _Page:
    ctx.http.ensure_device_cookies()
    data = unwrap_api_data(
        ctx.wbi.get_signed_json(
            GLOBAL_SEARCH_API,
            {
                "search_type": "video",
                "keyword": ctx.keyword,
                "order": _GLOBAL_VIDEO_SORT[ctx.sort],
                "page": ctx.pn,
                "page_size": ctx.ps,
                "web_location": "1430654",
            },
            headers={
                "Referer": "https://search.bilibili.com/",
                "Origin": "https://search.bilibili.com",
            },
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="全站视频搜索",
    )
    _check_search_voucher(data)
    raw_list = _as_list(data.get("result"))
    items: list[SearchItem] = []
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid"))
        if not bvid:
            continue
        items.append(
            VideoItem(
                bvid=bvid,
                title=_clean_html_text(raw.get("title")) or bvid,
                owner_name=_one_line(raw.get("author")),
                owner_mid=_as_int(raw.get("mid")),
                duration_seconds=_parse_dur(raw.get("duration")),
                pubdate=_as_int(raw.get("pubdate")),
                play_count=_as_int(raw.get("play")),
                cover_url=_normalize_cover_url(raw.get("pic")),
            )
        )
    total = _as_int(data.get("numResults"))
    num_pages = _as_int(data.get("numPages"))
    has_more = (ctx.pn < num_pages) if num_pages is not None else None
    return _Page(items, len(raw_list), total=total, has_more=has_more)


def _fetch_global_user_page(ctx: _FetchContext) -> _Page:
    ctx.http.ensure_device_cookies()
    data = unwrap_api_data(
        ctx.wbi.get_signed_json(
            GLOBAL_SEARCH_API,
            {
                "search_type": "bili_user",
                "keyword": ctx.keyword,
                "order": _GLOBAL_USER_SORT[ctx.sort],
                "order_sort": 0,
                "user_type": 0,
                "page": ctx.pn,
                "page_size": ctx.ps,
                "web_location": "1430654",
            },
            headers={
                "Referer": "https://search.bilibili.com/",
                "Origin": "https://search.bilibili.com",
            },
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="全站 UP 主搜索",
    )
    _check_search_voucher(data)
    raw_list = _as_list(data.get("result"))
    items: list[SearchItem] = []
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        mid = _as_int(raw.get("mid"))
        if mid is None or mid < 1:
            continue
        verify = _as_dict(raw.get("official_verify"))
        items.append(
            UserItem(
                mid=mid,
                uname=_clean_html_text(raw.get("uname")) or f"UID {mid}",
                fans=_as_int(raw.get("fans")),
                videos=_as_int(raw.get("videos")),
                sign=_one_line(raw.get("usign")),
                avatar_url=_normalize_cover_url(raw.get("upic")),
                verified_desc=_one_line(verify.get("desc")),
            )
        )
    total = _as_int(data.get("numResults"))
    num_pages = _as_int(data.get("numPages"))
    has_more = (ctx.pn < num_pages) if num_pages is not None else None
    return _Page(items, len(raw_list), total=total, has_more=has_more)


def _fetch_space_video_page(ctx: _FetchContext) -> _Page:
    mid = _require_id(ctx.scope.mid, "UP 主 UID")
    data = unwrap_api_data(
        ctx.wbi.get_signed_json(
            SPACE_ARCHIVES_API,
            {
                "mid": mid,
                "pn": ctx.pn,
                "ps": ctx.ps,
                "tid": 0,
                "keyword": ctx.keyword,
                "order": _SPACE_VIDEO_SORT[ctx.sort],
                "order_avoided": "true",
                "platform": "web",
                "web_location": "333.1387",
                "special_type": "",
                "index": 0,
            },
            headers={
                "Referer": f"https://space.bilibili.com/{mid}/video",
                "Origin": "https://space.bilibili.com",
            },
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取 UP 主投稿列表",
    )
    raw_list = _as_list(_as_dict(data.get("list")).get("vlist"))
    items: list[SearchItem] = []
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
        items.append(
            VideoItem(
                bvid=bvid,
                title=_one_line(raw.get("title")) or bvid,
                owner_name=author,
                owner_mid=mid,
                duration_seconds=_parse_dur(raw.get("length")),
                pubdate=_as_int(raw.get("created")),
                play_count=_as_int(raw.get("play")),
                cover_url=_normalize_cover_url(raw.get("pic")),
            )
        )
    return _Page(
        items, len(raw_list), total=_as_int(_as_dict(data.get("page")).get("count")), owner=owner
    )


def _parse_collection_entries(
    raw_entries: list[Any],
    *,
    kind: Literal["collection", "series"],
    id_key: str,
    url_type: str,
    mid: int,
) -> list[SearchItem]:
    out: list[SearchItem] = []
    for entry in raw_entries:
        meta = _as_dict(_as_dict(entry).get("meta"))
        lid = _as_int(meta.get(id_key))
        if lid is None or lid < 1:
            continue
        raw_title = _as_str(meta, "title") or _as_str(meta, "name")
        clean_title = _clean_collection_title(raw_title) or f"{kind} {lid}"
        out.append(
            CollectionItem(
                kind=kind,
                list_id=lid,
                mid=mid,
                title=clean_title,
                total_count=_as_int(meta.get("total")),
                cover_url=_normalize_cover_url(meta.get("cover")),
                description=_one_line(meta.get("description")),
                canonical_url=f"https://space.bilibili.com/{mid}/lists/{lid}?type={url_type}",
            )
        )
    return out


def _fetch_space_collections_page(ctx: _FetchContext) -> _Page:
    mid = _require_id(ctx.scope.mid, "UP 主 UID")
    data = unwrap_api_data(
        ctx.http.get_json(
            SPACE_SEASONS_SERIES_API,
            params={"mid": mid, "page_num": ctx.pn, "page_size": ctx.ps},
            headers={"Referer": f"https://space.bilibili.com/{mid}/lists"},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取 UP 主合集与系列列表",
    )
    lists_box = _as_dict(data.get("items_lists"))
    seasons = _as_list(lists_box.get("seasons_list"))
    series = _as_list(lists_box.get("series_list"))
    items = _parse_collection_entries(
        seasons, kind="collection", id_key="season_id", url_type="season", mid=mid
    ) + _parse_collection_entries(
        series, kind="series", id_key="series_id", url_type="series", mid=mid
    )
    total = _as_int(_as_dict(lists_box.get("page")).get("total"))
    raw_count = len(seasons) + len(series)
    return _Page(items, raw_count, total=total)


def _fetch_collection_page(ctx: _FetchContext) -> _Page:
    mid = _require_id(ctx.scope.mid, "UP 主 UID")
    season_id = _require_id(ctx.scope.list_id, "合集 ID")
    data = unwrap_api_data(
        ctx.http.get_json(
            COLLECTION_API,
            params={
                "mid": mid,
                "season_id": season_id,
                "sort_reverse": "false",
                "page_num": ctx.pn,
                "page_size": ctx.ps,
            },
            headers={"Referer": ctx.scope.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取合集列表",
    )
    meta = _as_dict(data.get("meta"))
    items, raw_n = _parse_archive_videos(data.get("archives"))
    total = _as_int(meta.get("total"))
    if total is None:
        total = _as_int(_as_dict(data.get("page")).get("total"))
    raw_title = _as_str(meta, "title") or _as_str(meta, "name")
    clean_title = _clean_collection_title(raw_title) if raw_title else None
    return _Page(items, raw_n, total=total, title=clean_title or None)


def _prefetch_series_title(http: BiliHttpClient, scope: QueryScope) -> Optional[str]:
    if scope.list_id is None:
        return None
    try:
        meta = _as_dict(
            unwrap_api_data(
                http.get_json(
                    SERIES_META_API,
                    params={"series_id": scope.list_id},
                    headers={"Referer": scope.canonical_url},
                    timeout=DEFAULT_TIMEOUT,
                ),
                stage="获取系列信息",
            ).get("meta")
        )
        raw_title = _as_str(meta, "title") or _as_str(meta, "name")
        return _clean_collection_title(raw_title) if raw_title else None
    except BiliError:
        return None


def _fetch_series_page(ctx: _FetchContext) -> _Page:
    mid = _require_id(ctx.scope.mid, "UP 主 UID")
    series_id = _require_id(ctx.scope.list_id, "系列 ID")
    data = unwrap_api_data(
        ctx.http.get_json(
            SERIES_ARCHIVES_API,
            params={
                "mid": mid,
                "series_id": series_id,
                "only_normal": "true",
                "sort": "desc",
                "pn": ctx.pn,
                "ps": ctx.ps,
            },
            headers={"Referer": ctx.scope.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取系列列表",
    )
    items, raw_n = _parse_archive_videos(data.get("archives"))
    return _Page(items, raw_n, total=_as_int(_as_dict(data.get("page")).get("total")))


def _fetch_favorite_page(ctx: _FetchContext) -> _Page:
    media_id = _require_id(ctx.scope.list_id, "收藏夹 ID")
    params: dict[str, Any] = {
        "media_id": media_id,
        "pn": ctx.pn,
        "ps": ctx.ps,
        "order": _FAVORITE_SORT[ctx.sort],
        "type": 0,
        "platform": "web",
    }
    if ctx.keyword:
        params["keyword"] = ctx.keyword
    data = unwrap_api_data(
        ctx.http.get_json(
            FAVORITE_LIST_API,
            params=params,
            headers={"Referer": ctx.scope.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取收藏夹内容",
    )
    info = _as_dict(data.get("info"))
    upper = _as_dict(info.get("upper"))
    medias = _as_list(data.get("medias"))
    parsed: list[SearchItem] = []
    for raw in medias:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid") or raw.get("bv_id"))
        it_title = _one_line(raw.get("title")) or bvid or "未命名条目"
        it_upper = _as_dict(raw.get("upper"))
        it_owner = _as_str(it_upper, "name")
        it_mid = _as_int(it_upper.get("mid"))
        if raw.get("attr") == 9 or it_title == "已失效视频":
            parsed.append(
                VideoItem(
                    bvid,
                    it_title,
                    owner_name=it_owner,
                    owner_mid=it_mid,
                    invalid=True,
                    invalid_reason="已失效",
                )
            )
        elif (type(raw.get("type")) is int and raw.get("type") != 2) or not bvid:
            parsed.append(
                VideoItem(
                    bvid,
                    it_title,
                    owner_name=it_owner,
                    owner_mid=it_mid,
                    invalid=True,
                    invalid_reason="非视频条目",
                )
            )
        else:
            pub = _as_int(raw.get("pubtime"))
            cnt_info = _as_dict(raw.get("cnt_info"))
            parsed.append(
                VideoItem(
                    bvid=bvid,
                    title=it_title,
                    owner_name=it_owner,
                    owner_mid=it_mid,
                    duration_seconds=_as_int(raw.get("duration")),
                    pubdate=pub if pub is not None else _as_int(raw.get("ctime")),
                    play_count=_as_int(cnt_info.get("play")),
                    cover_url=_normalize_cover_url(raw.get("cover")),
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


def _fetch_watchlater_page(ctx: _FetchContext) -> _Page:
    data = unwrap_api_data(
        ctx.http.get_json(
            WATCHLATER_API,
            headers={"Referer": ctx.scope.canonical_url},
            timeout=DEFAULT_TIMEOUT,
        ),
        stage="获取稍后再看列表",
    )
    raw_list = _as_list(data.get("list"))
    parsed: list[SearchItem] = []
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        bvid = _clean_bvid(raw.get("bvid"))
        if not bvid:
            continue
        owner_obj = _as_dict(raw.get("owner"))
        stat = _as_dict(raw.get("stat"))
        parsed.append(
            VideoItem(
                bvid=bvid,
                title=_one_line(raw.get("title")) or bvid,
                owner_name=_as_str(owner_obj, "name"),
                owner_mid=_as_int(owner_obj.get("mid")),
                duration_seconds=_as_int(raw.get("duration")),
                pubdate=_as_int(raw.get("pubdate")),
                play_count=_as_int(stat.get("view")),
                cover_url=_normalize_cover_url(raw.get("pic")),
            )
        )
    total = _as_int(data.get("count"))
    return _Page(
        parsed, len(raw_list), total=total if total is not None else len(parsed), has_more=False
    )


_ADAPTERS: dict[tuple[ScopeKind, SearchType], _SearchAdapter] = {
    (ScopeKind.GLOBAL, SearchType.VIDEO): _SearchAdapter(
        20, _fetch_global_video_page, lambda _s, kw: f"全站搜索：{kw}", server_keyword=True
    ),
    (ScopeKind.GLOBAL, SearchType.USER): _SearchAdapter(
        20, _fetch_global_user_page, lambda _s, kw: f"UP 主搜索：{kw}", server_keyword=True
    ),
    (ScopeKind.SPACE, SearchType.VIDEO): _SearchAdapter(
        30,
        _fetch_space_video_page,
        lambda s, _kw: f"UP 主 {s.mid} 的投稿",
        server_keyword=True,
        title_from_owner=True,
    ),
    (ScopeKind.SPACE, SearchType.COLLECTION): _SearchAdapter(
        20,
        _fetch_space_collections_page,
        lambda s, _kw: f"UP 主 {s.mid} 的合集与系列",
        server_keyword=False,
    ),
    (ScopeKind.COLLECTION, SearchType.VIDEO): _SearchAdapter(
        30,
        _fetch_collection_page,
        lambda s, _kw: f"合集 {s.list_id}",
        server_keyword=False,
    ),
    (ScopeKind.SERIES, SearchType.VIDEO): _SearchAdapter(
        30,
        _fetch_series_page,
        lambda s, _kw: f"系列 {s.list_id}",
        server_keyword=False,
        prefetch_title=_prefetch_series_title,
    ),
    (ScopeKind.FAVORITE, SearchType.VIDEO): _SearchAdapter(
        20,
        _fetch_favorite_page,
        lambda s, _kw: f"收藏夹 {s.list_id}",
        server_keyword=True,
    ),
    (ScopeKind.WATCHLATER, SearchType.VIDEO): _SearchAdapter(
        100,
        _fetch_watchlater_page,
        lambda _s, _kw: "稍后再看",
        server_keyword=False,
    ),
}
