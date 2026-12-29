"""Unified query scope parsing, URL normalization, and input classification."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Literal, Optional

from ..core.errors import BiliError, InvalidReferenceError, UnsupportedTargetError
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient
from ..core.models import ScopeKind, SearchType
from .resolver import (
    _BILI_HOSTS,
    _is_short_link,
    _split_url,
    extract_reference_text,
    is_short_link,
    parse_batch_manifest,
    parse_reference,
)

_ML_RE = re.compile(r"ml([0-9]{1,20})", flags=re.IGNORECASE)
_BARE_UID_RE = re.compile(r"^[0-9]{1,20}$")
_SPACE_ROOT_RE = re.compile(r"/([0-9]{1,20})(?:/(?:upload/)?video)?/?$")
_SPACE_CHANNEL_RE = re.compile(r"/([0-9]{1,20})/channel/(collection|series)detail/?$")
_SPACE_LISTS_ID_RE = re.compile(r"/([0-9]{1,20})/lists/([0-9]{1,20})/?$")
_SPACE_LISTS_ROOT_RE = re.compile(r"/([0-9]{1,20})/lists/?$")
_SPACE_FAV_RE = re.compile(r"/([0-9]{1,20})/favlist/?$")
_MAIN_FAV_RE = re.compile(r"/(?:medialist/detail|list)/ml([0-9]{1,20})/?$", flags=re.IGNORECASE)
_MAIN_LIST_RE = re.compile(r"/list/([0-9]{1,20})/?$")
_MOBILE_SPACE_RE = re.compile(r"/space/([0-9]{1,20})/?$")
_WATCHLATER_RE = re.compile(r"/(?:list/)?watchlater/?$")
_LOOKS_LIKE_URL_RE = re.compile(
    r"^(?:https?://|(?:www\.|m\.|space\.)?bilibili\.com/|(?:www\.)?b23\.tv/)",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class QueryScope:
    """Normalized Bilibili discovery scope parsed once at entry."""

    kind: ScopeKind
    canonical_url: str
    mid: Optional[int] = None
    list_id: Optional[int] = None
    default_type: SearchType = SearchType.VIDEO

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "kind": self.kind.value,
            "canonical_url": self.canonical_url,
            "default_type": self.default_type.value,
        }
        if self.mid is not None:
            payload["mid"] = self.mid
        if self.list_id is not None:
            payload["list_id"] = self.list_id
        return payload


GLOBAL_SCOPE = QueryScope(
    kind=ScopeKind.GLOBAL,
    canonical_url="https://search.bilibili.com",
    default_type=SearchType.VIDEO,
)


def _pos_int(raw: Optional[str], label: str) -> int:
    if not raw or not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise InvalidReferenceError(f"{label}必须是正整数")
    return int(raw)


def _qget(query: str, key: str) -> Optional[str]:
    vals = urllib.parse.parse_qs(query).get(key)
    return vals[0].strip() or None if vals else None


def _season_or_series_scope(mid: int, list_id: int, raw_type: Optional[str]) -> QueryScope:
    norm_type = (raw_type or "season").lower()
    if norm_type not in {"season", "series"}:
        raise UnsupportedTargetError("暂不支持该列表类型，仅支持合集 (season) 或系列 (series)")
    kind = ScopeKind.SERIES if norm_type == "series" else ScopeKind.COLLECTION
    return QueryScope(
        kind=kind,
        canonical_url=f"https://space.bilibili.com/{mid}/lists/{list_id}?type={norm_type}",
        mid=mid,
        list_id=list_id,
    )


def _parse_space_url(path: str, query: str) -> QueryScope:
    if m := _SPACE_CHANNEL_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        sid = _pos_int(_qget(query, "sid"), "列表 ID (sid)")
        raw_type = "season" if m.group(2) == "collection" else "series"
        return _season_or_series_scope(mid, sid, raw_type)

    if m := _SPACE_LISTS_ID_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        lid = _pos_int(m.group(2), "列表 ID")
        return _season_or_series_scope(mid, lid, _qget(query, "type"))

    if m := _SPACE_LISTS_ROOT_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        raw_sid = _qget(query, "sid")
        if raw_sid is not None:
            return _season_or_series_scope(
                mid, _pos_int(raw_sid, "列表 ID (sid)"), _qget(query, "type")
            )
        return QueryScope(
            kind=ScopeKind.SPACE,
            canonical_url=f"https://space.bilibili.com/{mid}/lists",
            mid=mid,
            default_type=SearchType.COLLECTION,
        )

    if m := _SPACE_FAV_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        ftype = (_qget(query, "ftype") or "create").lower()
        if ftype == "collect":
            raise UnsupportedTargetError(
                "暂不支持解析收藏夹中收藏的他人合集入口（ftype=collect），请打开该合集页面并复制 lists?sid=... 链接"
            )
        fid = _pos_int(_qget(query, "fid"), "收藏夹 ID (fid)")
        return QueryScope(
            kind=ScopeKind.FAVORITE,
            canonical_url=f"https://space.bilibili.com/{mid}/favlist?fid={fid}",
            mid=mid,
            list_id=fid,
        )

    if m := _SPACE_ROOT_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        return QueryScope(
            kind=ScopeKind.SPACE,
            canonical_url=f"https://space.bilibili.com/{mid}/video",
            mid=mid,
        )

    raise UnsupportedTargetError(
        "暂不支持该空间链接，请提供合集、系列、合集总览 (/lists)、收藏夹 (fid) 或 UP 主投稿主页"
    )


def _parse_main_url(host: str, path: str, query: str) -> QueryScope:
    if path.lower().startswith("/bangumi/"):
        raise UnsupportedTargetError(
            "暂不支持番剧/影视链接，仅支持 B 站普通投稿视频、合集、收藏夹与 UP 主空间"
        )
    if _WATCHLATER_RE.fullmatch(path):
        return QueryScope(
            kind=ScopeKind.WATCHLATER, canonical_url="https://www.bilibili.com/watchlater"
        )
    if m := _MAIN_FAV_RE.fullmatch(path):
        fid = _pos_int(m.group(1), "收藏夹 ID")
        return QueryScope(
            kind=ScopeKind.FAVORITE,
            canonical_url=f"https://www.bilibili.com/list/ml{fid}",
            list_id=fid,
        )
    if m := _MAIN_LIST_RE.fullmatch(path):
        mid = _pos_int(m.group(1), "UP 主 UID")
        sid = _pos_int(_qget(query, "sid"), "列表 ID (sid)")
        return _season_or_series_scope(mid, sid, _qget(query, "type"))
    if host == "m.bilibili.com" and (m := _MOBILE_SPACE_RE.fullmatch(path)):
        mid = _pos_int(m.group(1), "UP 主 UID")
        return QueryScope(
            kind=ScopeKind.SPACE,
            canonical_url=f"https://space.bilibili.com/{mid}/video",
            mid=mid,
        )
    raise UnsupportedTargetError(
        "请提供 B 站合集、系列、收藏夹（ml... / favlist?fid=...）、稍后再看或 UP 主空间链接"
    )


def parse_scope(raw: str, *, allow_bare_uid: bool = False) -> QueryScope:
    """Parse a Bilibili scope URL or shorthand (``ml<id>``, ``watchlater``, optional bare UID)."""
    value = extract_reference_text(raw)
    if "://" not in value:
        lower = value.lower()
        if lower == "watchlater":
            return QueryScope(
                kind=ScopeKind.WATCHLATER, canonical_url="https://www.bilibili.com/watchlater"
            )
        if m := _ML_RE.fullmatch(value):
            fid = _pos_int(m.group(1), "收藏夹 ID")
            return QueryScope(
                kind=ScopeKind.FAVORITE,
                canonical_url=f"https://www.bilibili.com/list/ml{fid}",
                list_id=fid,
            )
        if allow_bare_uid and _BARE_UID_RE.fullmatch(value):
            mid = _pos_int(value, "UP 主 UID")
            return QueryScope(
                kind=ScopeKind.SPACE,
                canonical_url=f"https://space.bilibili.com/{mid}/video",
                mid=mid,
            )
        raise InvalidReferenceError(
            "请提供合集、系列、收藏夹（如 ml123456）、稍后再看、UP 主空间链接或 b23.tv 短链"
        )

    parsed = _split_url(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"}:
        raise InvalidReferenceError("请提供 http/https 协议的 B 站范围链接")
    if host == "space.bilibili.com":
        return _parse_space_url(parsed.path, parsed.query)
    if host in _BILI_HOSTS:
        return _parse_main_url(host, parsed.path, parsed.query)
    raise InvalidReferenceError("请提供 B 站合集、系列、收藏夹、稍后再看或 UP 主空间链接")


def resolve_scope(http: BiliHttpClient, raw: str, *, allow_bare_uid: bool = False) -> QueryScope:
    """Resolve optional ``b23.tv`` short links (cookie-less) and parse a query scope."""
    extracted = extract_reference_text(raw)
    if short_url := _is_short_link(extracted):
        resolved = http.public().resolve_redirect(short_url, timeout=DEFAULT_TIMEOUT)
        return parse_scope(resolved, allow_bare_uid=allow_bare_uid)
    return parse_scope(extracted, allow_bare_uid=allow_bare_uid)


def validate_scope_target(raw: str, *, allow_bare_uid: bool = False) -> None:
    """Validate a scope URL, shorthand, or ``b23.tv`` short URL without making network requests."""
    if not is_short_link(raw):
        parse_scope(raw, allow_bare_uid=allow_bare_uid)


@dataclass(frozen=True)
class ClassifiedInput:
    """Parsed user input classification with cleaned target, batch items, or query scope."""

    kind: Literal["empty", "video", "scope", "batch", "query", "invalid"]
    target: str = ""
    items: tuple[str, ...] = ()
    subdir: Optional[str] = None
    scope: Optional[QueryScope] = None

    @property
    def count(self) -> int:
        if self.kind == "batch":
            return len(self.items)
        return 1 if self.kind in {"video", "scope", "query"} else 0


def _classify_single_ref(
    text: str,
) -> tuple[Literal["video", "scope", "invalid"], str, Optional[QueryScope]]:
    try:
        scope = parse_scope(text)
        return "scope", scope.canonical_url, scope
    except BiliError:
        pass
    if is_short_link(text):
        return "video", extract_reference_text(text), None
    try:
        parse_reference(text)
        return "video", extract_reference_text(text), None
    except BiliError:
        return "invalid", "", None


def _looks_like_url(text: str) -> bool:
    return "://" in text or bool(_LOOKS_LIKE_URL_RE.match(text))


def parse_user_input(raw: str) -> ClassifiedInput:
    """Parse arbitrary user input once into video, scope, multi-line batch, search query, or invalid."""
    trimmed = raw.strip()
    if not trimmed:
        return ClassifiedInput(kind="empty")

    if "\n" in trimmed:
        manifest = parse_batch_manifest(trimmed)
        if not manifest.targets:
            return ClassifiedInput(kind="invalid")
        videos: list[str] = []
        scopes: list[tuple[str, Optional[QueryScope]]] = []
        for line in manifest.targets:
            kind, clean, scope = _classify_single_ref(line)
            if kind == "video":
                videos.append(clean)
            elif kind == "scope":
                scopes.append((clean, scope))
        if len(videos) > 1:
            return ClassifiedInput(
                kind="batch",
                items=tuple(videos),
                subdir=manifest.subdir,
            )
        if len(videos) == 1 and not scopes:
            return ClassifiedInput(
                kind="video",
                target=videos[0],
                items=(videos[0],),
                subdir=manifest.subdir,
            )
        if len(scopes) == 1 and not videos:
            clean, scope = scopes[0]
            return ClassifiedInput(
                kind="scope",
                target=clean,
                items=(clean,),
                subdir=manifest.subdir,
                scope=scope,
            )
        return ClassifiedInput(kind="invalid")

    kind, clean, scope = _classify_single_ref(trimmed)
    if kind != "invalid":
        return ClassifiedInput(kind=kind, target=clean, items=(clean,), scope=scope)
    if _looks_like_url(trimmed):
        return ClassifiedInput(kind="invalid")
    return ClassifiedInput(kind="query", target=trimmed, items=(trimmed,))


def classify_input(raw: str) -> Literal["video", "scope", "batch", "query", "invalid"]:
    """Classify arbitrary user input into video, scope, batch, search query, or invalid."""
    parsed = parse_user_input(raw)
    if parsed.kind == "empty":
        return "invalid"
    return parsed.kind
