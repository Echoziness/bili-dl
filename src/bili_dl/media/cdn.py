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
from typing import Optional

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


def _interleave_by_host(urls: list[str]) -> list[str]:
    """Round-robin URLs by hostname within one tier so failover hits a different edge pool first."""
    if len(urls) <= 1:
        return urls
    buckets: dict[str, list[str]] = {}
    for url in urls:
        parsed = _split_http_url(url)
        host = (parsed.hostname or "").lower() if parsed else ""
        buckets.setdefault(host, []).append(url)
    ordered: list[str] = []
    while any(buckets.values()):
        for queue in buckets.values():
            if queue:
                ordered.append(queue.pop(0))
    return ordered


def rank_stream_urls(
    base_url: str,
    backup_urls: Optional[Sequence[str]] = None,
) -> tuple[str, ...]:
    """Return deduplicated valid HTTP(S) candidate URLs ordered by CDN tier.

    Order: official commercial UPOS -> other non-PCDN -> PCDN/MCDN fallback,
    interleaving distinct hostnames within each tier so failover tries a new
    mirror pool immediately without modifying signed URLs.
    """
    seen: set[str] = set()
    upos: list[str] = []
    other: list[str] = []
    pcdn: list[str] = []

    raw_candidates: list[str] = [base_url, *(backup_urls or ())]
    for candidate in raw_candidates:
        if not isinstance(candidate, str) or not candidate or candidate in seen:
            continue
        if _split_http_url(candidate) is None:
            continue
        seen.add(candidate)
        if is_upos_url(candidate):
            upos.append(candidate)
        elif not is_pcdn_url(candidate):
            other.append(candidate)
        else:
            pcdn.append(candidate)
    return (
        *_interleave_by_host(upos),
        *_interleave_by_host(other),
        *_interleave_by_host(pcdn),
    )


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
