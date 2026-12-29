"""Unified Bilibili target parsing, short-link resolution, and video metadata lookup."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Optional

from ..core.errors import (
    ConfigError,
    ErrorCode,
    InvalidReferenceError,
    PartNotFoundError,
    TargetError,
    UnsupportedTargetError,
)
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient, host_matches_domain, unwrap_api_data

VIDEO_INFO_API = "https://api.bilibili.com/x/web-interface/view"

_BILI_HOSTS = frozenset({"bilibili.com", "www.bilibili.com", "m.bilibili.com"})
_COVER_HOSTS = ("hdslb.com", "bilibili.com", "biliimg.com")
_SHORT_HOSTS = frozenset({"b23.tv", "www.b23.tv"})
_URL_IN_TEXT = re.compile(r"https?://[^\s<>]+")
_TRAILING_PUNCT = "，。；！）】),.;!]\"'”’》」』"
_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_AV_RE = re.compile(r"av([0-9]{1,20})", flags=re.IGNORECASE)
_BARE_ID_RE = re.compile(
    r"^(?:BV[0-9A-Za-z]{10}|av[0-9]{1,20}|ml[0-9]{1,20})$",
    flags=re.IGNORECASE,
)
_VIDEO_PATH_RE = re.compile(r"/video/([^/]+)/?")
_DIR_DIRECTIVE_RE = re.compile(r"^#\s*@dir\s*:\s*(.+)$", flags=re.IGNORECASE)


class TargetKind(StrEnum):
    VIDEO = "video"


@dataclass(frozen=True)
class PartSelector:
    """Selection over 1-indexed video parts (single, comma/range list, or all)."""

    all_parts: bool = False
    indices: tuple[int, ...] = ()

    @classmethod
    def single(cls, part: int) -> PartSelector:
        if type(part) is not int or part < 1:
            raise InvalidReferenceError("分 P 参数必须是正整数")
        return cls(all_parts=False, indices=(part,))

    @classmethod
    def parse(cls, spec: str) -> PartSelector:
        text = spec.strip().lower()
        if not text:
            raise InvalidReferenceError("分 P 选择范围不能为空")
        if text in {"all", "*"}:
            return cls(all_parts=True)

        selected: set[int] = set()
        for token in text.split(","):
            chunk = token.strip()
            if not chunk:
                raise InvalidReferenceError(f"分 P 选择格式无效：{spec}")
            if "-" in chunk:
                bounds = chunk.split("-")
                if len(bounds) != 2 or not all(
                    item.isascii() and item.isdigit() for item in bounds
                ):
                    raise InvalidReferenceError(f"分 P 区间格式无效：{chunk}")
                start, end = int(bounds[0]), int(bounds[1])
                if start < 1 or end < start:
                    raise InvalidReferenceError(f"分 P 区间无效：{chunk}")
                if end - start > 2000:
                    raise InvalidReferenceError(f"分 P 区间过大：{chunk}")
                selected.update(range(start, end + 1))
            else:
                if not (chunk.isascii() and chunk.isdigit()):
                    raise InvalidReferenceError(f"分 P 序号无效：{chunk}")
                num = int(chunk)
                if num < 1:
                    raise InvalidReferenceError("分 P 序号必须是正整数")
                selected.add(num)
        return cls(all_parts=False, indices=tuple(sorted(selected)))

    def resolve(self, total_parts: int) -> tuple[int, ...]:
        if total_parts < 1:
            raise PartNotFoundError("视频缺少有效分 P 信息")
        if self.all_parts:
            return tuple(range(1, total_parts + 1))
        if not self.indices:
            return (1,)
        missing = [idx for idx in self.indices if idx < 1 or idx > total_parts]
        if missing:
            raise PartNotFoundError(f"请求的分 P {missing[0]} 不存在（当前视频共 {total_parts} P）")
        return self.indices

    def select_pages(self, pages: Sequence[PageMeta]) -> tuple[PageMeta, ...]:
        """Select matching :class:`PageMeta` entries by their ``part`` field."""
        if not pages:
            raise PartNotFoundError("视频缺少有效分 P 信息")
        if self.all_parts:
            return tuple(pages)
        if not self.indices:
            return (pages[0],)
        by_part = {page.part: page for page in pages}
        selected: list[PageMeta] = []
        for idx in self.indices:
            page = by_part.get(idx)
            if page is None:
                raise PartNotFoundError(f"请求的分 P {idx} 不存在（当前视频共 {len(pages)} P）")
            selected.append(page)
        return tuple(selected)


@dataclass(frozen=True)
class ParsedReference:
    """Normalized Bilibili UGC video reference parsed from URL, share text, or ID."""

    kind: TargetKind
    canonical_url: str
    bvid: Optional[str] = None
    aid: Optional[int] = None
    default_part: int = 1


@dataclass(frozen=True)
class PageMeta:
    """Metadata for one part (page) of a regular Bilibili video."""

    part: int
    cid: int
    title: str
    duration_seconds: Optional[int] = None


@dataclass(frozen=True)
class VideoStats:
    """Public engagement counters returned by Bilibili's ``/view`` endpoint."""

    view: Optional[int] = None
    like: Optional[int] = None
    coin: Optional[int] = None
    favorite: Optional[int] = None
    share: Optional[int] = None
    reply: Optional[int] = None
    danmaku: Optional[int] = None

    def to_dict(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for key in ("view", "like", "coin", "favorite", "share", "reply", "danmaku"):
            val = getattr(self, key)
            if val is not None:
                out[key] = val
        return out


@dataclass(frozen=True)
class VideoMeta:
    """Resolved metadata shared across media, subtitle, cover, and comment tasks."""

    aid: int
    bvid: str
    title: str
    owner_name: str
    pages: tuple[PageMeta, ...]
    selected_parts: tuple[PageMeta, ...]
    cover_url: Optional[str] = None
    owner_mid: Optional[int] = None
    description: str = ""
    pubdate: Optional[int] = None
    tname: str = ""
    duration_seconds: Optional[int] = None
    stats: Optional[VideoStats] = None

    @property
    def is_multi_part(self) -> bool:
        return len(self.pages) > 1

    @property
    def canonical_url(self) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "aid": self.aid,
            "bvid": self.bvid,
            "url": self.canonical_url,
            "title": self.title,
            "owner": {"name": self.owner_name, "mid": self.owner_mid},
            "tname": self.tname,
            "description": self.description,
            "pubdate": self.pubdate,
            "duration_seconds": self.duration_seconds,
            "cover_url": self.cover_url,
            "is_multi_part": self.is_multi_part,
            "pages": [
                {
                    "part": page.part,
                    "cid": page.cid,
                    "title": page.title,
                    "duration_seconds": page.duration_seconds,
                }
                for page in self.pages
            ],
            "selected_parts": [page.part for page in self.selected_parts],
        }
        if self.stats is not None:
            payload["stats"] = self.stats.to_dict()
        return payload


def is_valid_bvid(value: object) -> bool:
    """Return True if *value* is a canonical Bilibili BV ID."""
    return isinstance(value, str) and bool(_BV_RE.fullmatch(value.strip()))


def extract_reference_text(raw: str) -> str:
    """Extract a URL from pasted Bilibili share text, or return the trimmed ID."""
    text = raw.strip()
    if not text:
        raise InvalidReferenceError("视频链接或 BV/AV 号不能为空")
    if "\n" in text:
        lines = parse_batch_text(text)
        if not lines:
            raise InvalidReferenceError("视频链接或 BV/AV 号不能为空")
        for line in lines:
            match = _URL_IN_TEXT.search(line)
            if match:
                return match.group(0).rstrip(_TRAILING_PUNCT)
        if len(lines) == 1:
            return lines[0]
        id_matches = [line for line in lines if _BARE_ID_RE.fullmatch(line)]
        if len(id_matches) == 1:
            return id_matches[0]
        return text
    match = _URL_IN_TEXT.search(text)
    if match:
        return match.group(0).rstrip(_TRAILING_PUNCT)
    return text


def _split_url(value: str) -> urllib.parse.SplitResult:
    try:
        parsed = urllib.parse.urlsplit(value)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port not in {None, 80, 443}:
            raise ValueError
        return parsed
    except ValueError as exc:
        raise InvalidReferenceError("视频链接格式异常或包含不允许的认证/端口信息") from exc


def _is_short_link(value: str) -> Optional[str]:
    if "://" not in value:
        return None
    parsed = _split_url(value)
    host = (parsed.hostname or "").lower()
    if host in _SHORT_HOSTS and parsed.scheme in {"http", "https"} and parsed.path.strip("/"):
        return urllib.parse.urlunsplit(parsed._replace(scheme="https"))
    return None


def is_short_link(raw: str) -> bool:
    """Return True if *raw* (or share text containing it) is a valid ``b23.tv`` short URL."""
    extracted = extract_reference_text(raw)
    try:
        return _is_short_link(extracted) is not None
    except InvalidReferenceError:
        return False


def validate_video_target(raw: str) -> None:
    """Validate a single video reference or ``b23.tv`` short URL without making network requests."""
    if not is_short_link(raw):
        parse_reference(raw)


def parse_reference(raw: str) -> ParsedReference:
    """Parse a BV/AV ID, regular UGC video URL, or share text."""
    value = extract_reference_text(raw)
    default_part = 1
    if "://" in value:
        parsed = _split_url(value)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or host not in _BILI_HOSTS:
            raise InvalidReferenceError("请提供 B 站视频链接、b23.tv 短链或 BV/AV 号")

        if parsed.path.lower().startswith("/bangumi/"):
            raise UnsupportedTargetError("暂不支持番剧/影视链接，仅支持 B 站普通投稿视频（BV/AV）")

        video_match = _VIDEO_PATH_RE.fullmatch(parsed.path)
        if not video_match:
            raise UnsupportedTargetError("暂不支持该 B 站链接类型，请提供普通投稿视频链接（BV/AV）")

        raw_part = urllib.parse.parse_qs(parsed.query).get("p", ["1"])[0]
        if not (raw_part.isascii() and raw_part.isdigit()) or int(raw_part) < 1:
            raise InvalidReferenceError("分 P 参数 p 必须是正整数")
        default_part = int(raw_part)
        value = video_match.group(1)

    if _BV_RE.fullmatch(value):
        suffix = f"?p={default_part}" if default_part > 1 else ""
        return ParsedReference(
            kind=TargetKind.VIDEO,
            canonical_url=f"https://www.bilibili.com/video/{value}{suffix}",
            bvid=value,
            default_part=default_part,
        )

    av_match = _AV_RE.fullmatch(value)
    if av_match and int(av_match.group(1)) > 0:
        aid = int(av_match.group(1))
        suffix = f"?p={default_part}" if default_part > 1 else ""
        return ParsedReference(
            kind=TargetKind.VIDEO,
            canonical_url=f"https://www.bilibili.com/video/av{aid}{suffix}",
            aid=aid,
            default_part=default_part,
        )

    raise InvalidReferenceError("无法识别视频的 BV/AV 号")


def resolve_target(http: BiliHttpClient, raw: str) -> ParsedReference:
    """Resolve optional ``b23.tv`` short links (cookie-less) and parse the target."""
    extracted = extract_reference_text(raw)
    short_url = _is_short_link(extracted)
    if short_url is not None:
        resolved = http.public().resolve_redirect(short_url, timeout=DEFAULT_TIMEOUT)
        return parse_reference(resolved)
    return parse_reference(extracted)


def _normalize_cover_url(value: Any) -> Optional[str]:
    """Validate Bilibili cover CDN URLs and upgrade plaintext HTTP to HTTPS."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or not any(host_matches_domain(host, domain) for domain in _COVER_HOSTS)
    ):
        return None
    return str(urllib.parse.urlunsplit(parsed._replace(scheme="https")))


def resolve_video_meta(
    http: BiliHttpClient,
    raw: str,
    *,
    parts: Optional[str | PartSelector] = None,
) -> VideoMeta:
    """Resolve full video metadata and selected parts for a regular Bilibili video."""
    ref = resolve_target(http, raw)
    if ref.kind != TargetKind.VIDEO:
        raise UnsupportedTargetError("当前操作仅支持 B 站普通投稿视频（BV/AV）")

    params: dict[str, str] = {}
    if ref.bvid is not None:
        params["bvid"] = ref.bvid
    elif ref.aid is not None:
        params["aid"] = str(ref.aid)
    else:
        raise InvalidReferenceError("无法识别视频标识符")

    payload = http.get_json(VIDEO_INFO_API, params=params, timeout=DEFAULT_TIMEOUT)
    data = unwrap_api_data(payload, stage="获取视频信息")

    aid = data.get("aid")
    raw_pages = data.get("pages")
    if type(aid) is not int or aid <= 0 or not isinstance(raw_pages, list) or not raw_pages:
        raise TargetError(ErrorCode.VIDEO_META_ERROR, "视频缺少有效的 aid 或分 P 信息")

    bvid = str(data.get("bvid") or f"av{aid}")
    title = str(data.get("title") or bvid)
    owner = data.get("owner")
    owner_name = str(owner.get("name") or "") if isinstance(owner, dict) else ""
    owner_mid_raw = owner.get("mid") if isinstance(owner, dict) else None
    owner_mid = owner_mid_raw if type(owner_mid_raw) is int and owner_mid_raw > 0 else None
    cover_url = _normalize_cover_url(data.get("pic"))
    desc_raw = data.get("desc")
    description = desc_raw.strip() if isinstance(desc_raw, str) else ""
    pubdate_raw = data.get("pubdate")
    pubdate = pubdate_raw if type(pubdate_raw) is int and pubdate_raw > 0 else None
    tname_raw = data.get("tname") or data.get("tname_v2")
    tname = tname_raw.strip() if isinstance(tname_raw, str) else ""
    dur_total_raw = data.get("duration")
    duration_seconds = dur_total_raw if type(dur_total_raw) is int and dur_total_raw >= 0 else None

    def _stat_int(mapping: dict[str, Any], key: str) -> Optional[int]:
        val = mapping.get(key)
        return val if type(val) is int and val >= 0 else None

    stat_raw = data.get("stat")
    stats: Optional[VideoStats] = None
    if isinstance(stat_raw, dict):
        candidate_stats = VideoStats(
            view=_stat_int(stat_raw, "view"),
            like=_stat_int(stat_raw, "like"),
            coin=_stat_int(stat_raw, "coin"),
            favorite=_stat_int(stat_raw, "favorite"),
            share=_stat_int(stat_raw, "share"),
            reply=_stat_int(stat_raw, "reply"),
            danmaku=_stat_int(stat_raw, "danmaku"),
        )
        if candidate_stats.to_dict():
            stats = candidate_stats

    pages: list[PageMeta] = []
    for fallback_index, item in enumerate(raw_pages, 1):
        if not isinstance(item, dict):
            raise TargetError(ErrorCode.VIDEO_META_ERROR, "视频分 P 列表格式异常")
        cid = item.get("cid")
        if type(cid) is not int or cid <= 0:
            raise TargetError(ErrorCode.VIDEO_META_ERROR, "视频分 P 缺少有效的 cid")
        page_num_raw = item.get("page", fallback_index)
        page_num = (
            page_num_raw if type(page_num_raw) is int and page_num_raw > 0 else fallback_index
        )
        part_title = str(item.get("part") or f"P{page_num}")
        dur_raw = item.get("duration")
        duration = dur_raw if type(dur_raw) is int and dur_raw >= 0 else None
        pages.append(PageMeta(part=page_num, cid=cid, title=part_title, duration_seconds=duration))

    if parts is None:
        if ref.default_part == 1 and all(page.part != 1 for page in pages):
            selected: tuple[PageMeta, ...] = (pages[0],)
        else:
            selected = PartSelector.single(ref.default_part).select_pages(pages)
    elif isinstance(parts, str):
        selected = PartSelector.parse(parts).select_pages(pages)
    else:
        selected = parts.select_pages(pages)
    return VideoMeta(
        aid=aid,
        bvid=bvid,
        title=title,
        owner_name=owner_name,
        pages=tuple(pages),
        selected_parts=selected,
        cover_url=cover_url,
        owner_mid=owner_mid,
        description=description,
        pubdate=pubdate,
        tname=tname,
        duration_seconds=duration_seconds,
        stats=stats,
    )


_MAX_BATCH_FILE_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class BatchManifest:
    """Parsed batch input carrying ordered targets and an optional ``# @dir:`` archive folder."""

    targets: tuple[str, ...] = ()
    subdir: Optional[str] = None

    def to_text(self) -> str:
        """Render targets and optional single-line ``# @dir:`` directive back to manifest text."""
        body = "\n".join(self.targets)
        if self.subdir:
            clean_dir = " ".join(self.subdir.replace("\r", "\n").split())
            if clean_dir:
                return f"# @dir: {clean_dir}\n{body}" if body else f"# @dir: {clean_dir}"
        return body


def parse_batch_manifest(text: str) -> BatchManifest:
    """Parse multi-line batch text once into ordered targets and an optional ``# @dir:`` directive."""
    targets: list[str] = []
    subdir: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if subdir is None and (match := _DIR_DIRECTIVE_RE.match(line)):
                candidate = match.group(1).strip()
                if candidate:
                    subdir = candidate
            continue
        targets.append(line)
    return BatchManifest(targets=tuple(targets), subdir=subdir)


def read_batch_manifest(path: Path) -> BatchManifest:
    """Read a bounded UTF-8 batch manifest file, extracting targets and optional ``# @dir:``."""
    try:
        with path.open("rb") as stream:
            raw_bytes = stream.read(_MAX_BATCH_FILE_BYTES + 1)
    except OSError as exc:
        raise ConfigError(ErrorCode.CONFIG_IO, f"无法读取批量文件 {path}: {exc}") from exc
    if len(raw_bytes) > _MAX_BATCH_FILE_BYTES:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"批量文件 {path} 超过安全体积上限（4 MiB），请确认传入的是 UTF-8 文本清单",
        )
    return parse_batch_manifest(raw_bytes.decode("utf-8", errors="replace"))


def parse_batch_text(text: str) -> list[str]:
    """Extract non-empty, non-comment targets from multi-line batch text."""
    return list(parse_batch_manifest(text).targets)


def read_batch_file(path: Path) -> list[str]:
    """Read UTF-8 batch targets, skipping blank lines and ``#`` comments."""
    return list(read_batch_manifest(path).targets)
