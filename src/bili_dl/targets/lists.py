"""Parsing and short-link resolution for Bilibili list URLs."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Literal, Optional

from ..core.errors import BiliError, InvalidReferenceError, UnsupportedTargetError
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient
from ..core.models import ListKind
from .resolver import (
    _BILI_HOSTS,
    _is_short_link,
    _split_url,
    extract_reference_text,
    is_short_link,
    parse_batch_text,
    parse_reference,
)

_ML_RE = re.compile(r"ml([0-9]{1,20})", flags=re.IGNORECASE)
_SPACE_ROOT_RE = re.compile(r"/([0-9]{1,20})(?:/(?:upload/)?video)?/?$")
_SPACE_CHANNEL_RE = re.compile(r"/([0-9]{1,20})/channel/(collection|series)detail/?$")
_SPACE_LISTS_RE = re.compile(r"/([0-9]{1,20})/lists/([0-9]{1,20})/?$")
_SPACE_FAV_RE = re.compile(r"/([0-9]{1,20})/favlist/?$")
_MAIN_FAV_RE = re.compile(r"/(?:medialist/detail|list)/ml([0-9]{1,20})/?$", flags=re.IGNORECASE)
_MAIN_LIST_RE = re.compile(r"/list/([0-9]{1,20})/?$")
_MOBILE_SPACE_RE = re.compile(r"/space/([0-9]{1,20})/?$")
_WATCHLATER_RE = re.compile(r"/(?:list/)?watchlater/?$")


@dataclass(frozen=True)
class ParsedListReference:
    """Normalized Bilibili video-list reference for batch manifest extraction."""

    kind: ListKind
    canonical_url: str
    mid: Optional[int] = None
    list_id: Optional[int] = None


def _pos_int(raw: Optional[str], label: str) -> int:
    if not raw or not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise InvalidReferenceError(f"{label}必须是正整数")
    return int(raw)


def _qget(query: str, key: str) -> Optional[str]:
    vals = urllib.parse.parse_qs(query).get(key)
    return vals[0].strip() or None if vals else None


def parse_list_reference(raw: str) -> ParsedListReference:
    """Parse a Bilibili collection, series, favorite, UP space, or watchlater URL."""
    value = extract_reference_text(raw)
    if "://" not in value:
        if m := _ML_RE.fullmatch(value):
            fid = _pos_int(m.group(1), "收藏夹 ID")
            return ParsedListReference(
                ListKind.FAVORITE, f"https://www.bilibili.com/list/ml{fid}", list_id=fid
            )
        raise InvalidReferenceError(
            "请提供合集、系列、收藏夹（如 ml123456）、稍后再看、UP 主空间链接或 b23.tv 短链"
        )

    parsed = _split_url(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"}:
        raise InvalidReferenceError("请提供 http/https 协议的 B 站列表链接")

    path, query = parsed.path, parsed.query
    if host == "space.bilibili.com":
        if m := _SPACE_CHANNEL_RE.fullmatch(path):
            mid, sid = (
                _pos_int(m.group(1), "UP 主 UID"),
                _pos_int(_qget(query, "sid"), "列表 ID (sid)"),
            )
            kind = ListKind.COLLECTION if m.group(2) == "collection" else ListKind.SERIES
            return ParsedListReference(
                kind,
                f"https://space.bilibili.com/{mid}/channel/{m.group(2)}detail?sid={sid}",
                mid,
                sid,
            )
        if m := _SPACE_LISTS_RE.fullmatch(path):
            mid, lid = _pos_int(m.group(1), "UP 主 UID"), _pos_int(m.group(2), "列表 ID")
            raw_type = (_qget(query, "type") or "season").lower()
            if raw_type not in {"season", "series"}:
                raise UnsupportedTargetError(
                    "暂不支持该列表类型，仅支持合集 (season) 或系列 (series)"
                )
            kind = ListKind.SERIES if raw_type == "series" else ListKind.COLLECTION
            return ParsedListReference(
                kind, f"https://space.bilibili.com/{mid}/lists/{lid}?type={raw_type}", mid, lid
            )
        if m := _SPACE_FAV_RE.fullmatch(path):
            mid, fid = (
                _pos_int(m.group(1), "UP 主 UID"),
                _pos_int(_qget(query, "fid"), "收藏夹 ID (fid)"),
            )
            return ParsedListReference(
                ListKind.FAVORITE, f"https://space.bilibili.com/{mid}/favlist?fid={fid}", mid, fid
            )
        if m := _SPACE_ROOT_RE.fullmatch(path):
            mid = _pos_int(m.group(1), "UP 主 UID")
            return ParsedListReference(
                ListKind.SPACE, f"https://space.bilibili.com/{mid}/video", mid=mid
            )
        raise UnsupportedTargetError(
            "暂不支持该空间链接，请提供合集、系列、收藏夹（带 fid）或 UP 主投稿主页"
        )

    if host in _BILI_HOSTS:
        if _WATCHLATER_RE.fullmatch(path):
            return ParsedListReference(ListKind.WATCHLATER, "https://www.bilibili.com/watchlater")
        if m := _MAIN_FAV_RE.fullmatch(path):
            fid = _pos_int(m.group(1), "收藏夹 ID")
            return ParsedListReference(
                ListKind.FAVORITE, f"https://www.bilibili.com/list/ml{fid}", list_id=fid
            )
        if m := _MAIN_LIST_RE.fullmatch(path):
            mid, sid = (
                _pos_int(m.group(1), "UP 主 UID"),
                _pos_int(_qget(query, "sid"), "列表 ID (sid)"),
            )
            raw_type = (_qget(query, "type") or "season").lower()
            if raw_type not in {"season", "series"}:
                raise UnsupportedTargetError(
                    "暂不支持该列表类型，仅支持合集 (season) 或系列 (series)"
                )
            is_series = raw_type == "series"
            kind = ListKind.SERIES if is_series else ListKind.COLLECTION
            suffix = "&type=series" if is_series else ""
            return ParsedListReference(
                kind, f"https://www.bilibili.com/list/{mid}?sid={sid}{suffix}", mid, sid
            )
        if host == "m.bilibili.com" and (m := _MOBILE_SPACE_RE.fullmatch(path)):
            mid = _pos_int(m.group(1), "UP 主 UID")
            return ParsedListReference(
                ListKind.SPACE, f"https://space.bilibili.com/{mid}/video", mid=mid
            )
        raise UnsupportedTargetError(
            "请提供 B 站合集、系列、收藏夹（ml... / favlist?fid=...）、稍后再看或 UP 主空间链接"
        )

    raise InvalidReferenceError("请提供 B 站合集、系列、收藏夹、稍后再看或 UP 主空间链接")


def resolve_list_reference(http: BiliHttpClient, raw: str) -> ParsedListReference:
    """Resolve optional ``b23.tv`` short links (cookie-less) and parse a list reference."""
    extracted = extract_reference_text(raw)
    if short_url := _is_short_link(extracted):
        return parse_list_reference(
            http.public().resolve_redirect(short_url, timeout=DEFAULT_TIMEOUT)
        )
    return parse_list_reference(extracted)


def validate_list_target(raw: str) -> None:
    """Validate a list reference or ``b23.tv`` short URL without making network requests."""
    if not is_short_link(raw):
        parse_list_reference(raw)


@dataclass(frozen=True)
class ClassifiedInput:
    """Parsed user input classification with cleaned target / batch items."""

    kind: Literal["empty", "video", "list", "batch", "invalid"]
    target: str = ""
    items: tuple[str, ...] = ()

    @property
    def count(self) -> int:
        if self.kind == "batch":
            return len(self.items)
        return 1 if self.kind in {"video", "list"} else 0


def _classify_single(text: str) -> tuple[Literal["video", "list", "invalid"], str]:
    try:
        parse_list_reference(text)
        return "list", extract_reference_text(text)
    except BiliError:
        pass
    if is_short_link(text):
        return "video", extract_reference_text(text)
    try:
        parse_reference(text)
        return "video", extract_reference_text(text)
    except BiliError:
        return "invalid", ""


def parse_user_input(raw: str) -> ClassifiedInput:
    """Parse arbitrary user input into cleaned video, list, multi-line batch, empty, or invalid."""
    trimmed = raw.strip()
    if not trimmed:
        return ClassifiedInput(kind="empty")
    if "\n" in trimmed:
        lines = parse_batch_text(trimmed)
        if not lines:
            return ClassifiedInput(kind="invalid")
        valid: list[tuple[Literal["video", "list"], str]] = []
        for line in lines:
            kind, clean = _classify_single(line)
            if kind != "invalid":
                valid.append((kind, clean))
        if len(valid) > 1:
            return ClassifiedInput(kind="batch", items=tuple(clean for _, clean in valid))
        if len(valid) == 1:
            kind, clean = valid[0]
            return ClassifiedInput(kind=kind, target=clean, items=(clean,))
        return ClassifiedInput(kind="invalid")
    kind, clean = _classify_single(trimmed)
    if kind == "invalid":
        return ClassifiedInput(kind="invalid")
    return ClassifiedInput(kind=kind, target=clean, items=(clean,))


def classify_input(raw: str) -> Literal["video", "list", "batch", "invalid"]:
    """Classify arbitrary user input into single video, list URL, multi-line batch, or invalid."""
    parsed = parse_user_input(raw)
    if parsed.kind == "empty":
        return "invalid"
    return parsed.kind
