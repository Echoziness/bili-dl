"""Pure Bilibili CDN host classification and signed-URL promotion helpers.

Zero external dependencies and zero global state: selects among Bilibili's own
server-supplied ``backupUrl`` entries to avoid residential PCDN/MCDN edge nodes
without forging hostnames or altering signed URLs.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from collections.abc import Sequence
from typing import Any, Optional

_PCDN_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "mcdn.bilivideo.cn",
    "mcdn.bilivideo.com",
    "mcdn.bilivideo.net",
    "szbdyd.com",
    "mountaintoys.cn",
    "ppio.bilivideo.com",
    "ppio.bilivideo.cn",
    "ppio.bilivideo.net",
)
_UPOS_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "bilivideo.com",
    "bilivideo.cn",
    "bilivideo.net",
    "akamaized.net",
)
# Residential PCDN node label encoding an IPv4 address, e.g. xy27x159x98x116xy.*
_XY_PCDN_LABEL_RE = re.compile(r"^xy\d+x\d+x\d+x\d+xy$")
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"<>]+")
_SENSITIVE_QUERY_KEYS = frozenset(
    {"upsig", "sign", "auth_key", "deadline", "trid", "sessdata", "bili_jct", "token"}
)


def _host_matches_suffix(host: str, suffixes: tuple[str, ...]) -> bool:
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in suffixes)


def _split_http_url(url: str) -> Optional[urllib.parse.SplitResult]:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed


def is_upos_url(url: str) -> bool:
    """Return True if *url* points to an official Bilibili UPOS commercial CDN host."""
    parsed = _split_http_url(url)
    if parsed is None:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host.startswith("upos-"):
        return False
    if _host_matches_suffix(host, _PCDN_DOMAIN_SUFFIXES):
        return False
    return _host_matches_suffix(host, _UPOS_DOMAIN_SUFFIXES)


def is_pcdn_url(url: str) -> bool:
    """Return True if *url* points to a known Bilibili PCDN / MCDN residential edge node."""
    parsed = _split_http_url(url)
    if parsed is None:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if _host_matches_suffix(host, _PCDN_DOMAIN_SUFFIXES):
        return True
    labels = host.split(".")
    if _XY_PCDN_LABEL_RE.match(labels[0]):
        return True
    if any("pcdn" in label for label in labels):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not ip.is_loopback:
            return True
    if not is_upos_url(url):
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        os_values = query.get("os")
        if os_values and any(val.lower() == "mcdn" for val in os_values):
            return True
    return False


def prefer_commercial_url(
    base_url: str,
    backup_urls: Optional[Sequence[str]],
) -> tuple[str, bool]:
    """Promote a commercial UPOS (or other non-PCDN) backup URL when *base_url* is PCDN.

    Returns ``(chosen_url, promoted)``. Never modifies URLs or forges hosts: it only
    selects among Bilibili's own signed backup URLs, preserving *base_url* untouched
    when it is already non-PCDN or when every candidate is PCDN.
    """
    if not base_url or not is_pcdn_url(base_url) or not backup_urls:
        return base_url, False

    fallback_non_pcdn: Optional[str] = None
    for candidate in backup_urls:
        if not isinstance(candidate, str) or _split_http_url(candidate) is None:
            continue
        if is_upos_url(candidate):
            return candidate, True
        if fallback_non_pcdn is None and not is_pcdn_url(candidate):
            fallback_non_pcdn = candidate

    if fallback_non_pcdn is not None:
        return fallback_non_pcdn, True
    return base_url, False


def _rewrite_stream_item(item: Any) -> tuple[Any, bool]:
    if not isinstance(item, dict):
        return item, False

    base_url = item.get("baseUrl") or item.get("base_url") or item.get("url")
    if not isinstance(base_url, str) or not base_url:
        return item, False

    raw_backups: list[str] = []
    for key in ("backupUrl", "backup_url"):
        val = item.get(key)
        if isinstance(val, list):
            for entry in val:
                if isinstance(entry, str) and entry and entry not in raw_backups:
                    raw_backups.append(entry)

    chosen, promoted = prefer_commercial_url(base_url, raw_backups)
    if not promoted:
        return item, False

    updated = dict(item)
    for key in ("baseUrl", "base_url", "url"):
        if key in updated and isinstance(updated[key], str):
            updated[key] = chosen

    reordered_backups = [u for u in raw_backups if u != chosen]
    if base_url not in reordered_backups:
        reordered_backups.append(base_url)
    for key in ("backupUrl", "backup_url"):
        if key in updated and isinstance(updated[key], list):
            updated[key] = list(reordered_backups)
    return updated, True


def _rewrite_stream_list(items: Any) -> tuple[Any, int]:
    if not isinstance(items, list):
        return items, 0
    out: list[Any] = []
    promoted_count = 0
    for item in items:
        rewritten, promoted = _rewrite_stream_item(item)
        out.append(rewritten)
        if promoted:
            promoted_count += 1
    return (out, promoted_count) if promoted_count else (items, 0)


def rewrite_play_info_urls(play_info: Any) -> tuple[Any, int]:
    """Return a copy of Bilibili *play_info* with commercial CDN URLs promoted over PCDN.

    Covers DASH video, standard audio, Dolby audio, FLAC audio, and legacy ``durl``
    entries without mutating the original mapping.
    """
    if not isinstance(play_info, dict):
        return play_info, 0

    total_promoted = 0
    updated_root: Optional[dict[str, Any]] = None

    dash = play_info.get("dash")
    if isinstance(dash, dict):
        dash_promoted = 0
        updated_dash: Optional[dict[str, Any]] = None

        for key in ("video", "audio"):
            new_list, count = _rewrite_stream_list(dash.get(key))
            if count:
                if updated_dash is None:
                    updated_dash = dict(dash)
                updated_dash[key] = new_list
                dash_promoted += count

        dolby = dash.get("dolby")
        if isinstance(dolby, dict):
            new_dolby_audio, count = _rewrite_stream_list(dolby.get("audio"))
            if count:
                if updated_dash is None:
                    updated_dash = dict(dash)
                updated_dolby = dict(dolby)
                updated_dolby["audio"] = new_dolby_audio
                updated_dash["dolby"] = updated_dolby
                dash_promoted += count

        flac = dash.get("flac")
        if isinstance(flac, dict):
            new_flac_audio, promoted = _rewrite_stream_item(flac.get("audio"))
            if promoted:
                if updated_dash is None:
                    updated_dash = dict(dash)
                updated_flac = dict(flac)
                updated_flac["audio"] = new_flac_audio
                updated_dash["flac"] = updated_flac
                dash_promoted += 1

        if dash_promoted and updated_dash is not None:
            updated_root = dict(play_info)
            updated_root["dash"] = updated_dash
            total_promoted += dash_promoted

    new_durl, durl_count = _rewrite_stream_list(play_info.get("durl"))
    if durl_count:
        if updated_root is None:
            updated_root = dict(play_info)
        updated_root["durl"] = new_durl
        total_promoted += durl_count

    return (updated_root if updated_root is not None else play_info), total_promoted


def sanitize_diagnostic(text: str) -> str:
    """Redact signed CDN or credential query parameters from downloader diagnostics."""

    def _redact(match: re.Match[str]) -> str:
        raw = match.group(0)
        parsed = _split_http_url(raw)
        if parsed is None or not parsed.query:
            return raw
        keys = {k.lower() for k in urllib.parse.parse_qs(parsed.query, keep_blank_values=True)}
        if keys & _SENSITIVE_QUERY_KEYS:
            return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "...", ""))
        return raw

    return _HTTP_URL_RE.sub(_redact, text)
