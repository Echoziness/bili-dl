"""WBI key extraction, signing, and session-scoped signer service.

Shared across all WBI-protected Bilibili APIs (comments, subtitles/player v2, etc.).
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
import urllib.parse
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Optional

from .errors import WbiError
from .http import AUTH_TIMEOUT, BiliHttpClient, host_matches_domain

NAV_API = "https://api.bilibili.com/x/web-interface/nav"

MIXIN_KEY_ENC_TAB = (
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
)

_KEY_PATTERN = re.compile(r"[0-9a-fA-F]{32}")
_FILTER_PATTERN = re.compile(r"[!'()*]")


def mixin_key(img_key: str, sub_key: str) -> str:
    """Derive the 32-character signing key from the two nav keys."""
    if not _KEY_PATTERN.fullmatch(img_key) or not _KEY_PATTERN.fullmatch(sub_key):
        raise WbiError("WBI key 格式无效")
    source = img_key + sub_key
    return "".join(source[index] for index in MIXIN_KEY_ENC_TAB)[:32]


def _key_from_url(value: object) -> str:
    if not isinstance(value, str):
        raise WbiError("WBI key URL 缺失")
    try:
        parsed = urllib.parse.urlsplit(value)
        hostname = parsed.hostname or ""
        if parsed.username or parsed.password or parsed.port not in {None, 443}:
            raise ValueError
    except ValueError as exc:
        raise WbiError("WBI key URL 格式无效") from exc
    if parsed.scheme != "https" or not host_matches_domain(hostname, "hdslb.com"):
        raise WbiError("WBI key URL 来源无效")
    key = PurePosixPath(parsed.path).stem
    if not _KEY_PATTERN.fullmatch(key):
        raise WbiError("WBI key 格式无效")
    return key


def extract_keys(payload: Mapping[str, Any]) -> tuple[str, str]:
    """Extract and validate WBI image keys from a nav API response."""
    code = payload.get("code")
    if type(code) is not int or code not in {0, -101}:
        raise WbiError("nav 接口未返回有效 WBI 数据")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise WbiError("nav 接口缺少 data")
    wbi_img = data.get("wbi_img")
    if not isinstance(wbi_img, dict):
        raise WbiError("nav 接口缺少 wbi_img")
    return _key_from_url(wbi_img.get("img_url")), _key_from_url(wbi_img.get("sub_url"))


def sign_params(
    params: Mapping[str, str | int],
    img_key: str,
    sub_key: str,
    *,
    timestamp: Optional[int] = None,
) -> dict[str, str]:
    """Return a signed copy of query parameters without mutating the input."""
    if any(type(value) not in {str, int} for value in params.values()):
        raise WbiError("WBI 参数值必须是字符串或整数")
    if timestamp is not None and (type(timestamp) is not int or timestamp < 0):
        raise WbiError("WBI 时间戳必须是非负整数")
    signed = {
        key: _FILTER_PATTERN.sub("", str(value))
        for key, value in params.items()
        if key not in {"w_rid", "wts"}
    }
    signed["wts"] = str(int(time.time()) if timestamp is None else timestamp)
    query = urllib.parse.urlencode(sorted(signed.items()), quote_via=urllib.parse.quote)
    signed["w_rid"] = hashlib.md5(
        (query + mixin_key(img_key, sub_key)).encode(), usedforsecurity=False
    ).hexdigest()
    return signed


def encode_signed_query(signed: Mapping[str, str]) -> str:
    """Encode signed parameters with JS-compatible %20 quoting."""
    return urllib.parse.urlencode(signed, quote_via=urllib.parse.quote)


class WbiSigner:
    """Cache WBI keys for a client session and refresh once on -403 rejection."""

    def __init__(self, http: BiliHttpClient) -> None:
        self._http = http
        self._lock = threading.RLock()
        self._keys: Optional[tuple[str, str]] = None

    @property
    def keys(self) -> Optional[tuple[str, str]]:
        with self._lock:
            return self._keys

    def refresh_keys(self) -> tuple[str, str]:
        with self._lock:
            payload = self._http.get_json(NAV_API, timeout=AUTH_TIMEOUT)
            self._keys = extract_keys(payload)
            return self._keys

    def ensure_keys(self) -> tuple[str, str]:
        with self._lock:
            if self._keys is None:
                return self.refresh_keys()
            return self._keys

    def sign(
        self,
        params: Mapping[str, str | int],
        *,
        timestamp: Optional[int] = None,
    ) -> dict[str, str]:
        img_key, sub_key = self.ensure_keys()
        return sign_params(params, img_key, sub_key, timestamp=timestamp)

    def get_signed_json(
        self,
        endpoint: str,
        params: Mapping[str, str | int],
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Fetch a WBI-signed endpoint, refreshing keys once if Bilibili returns -403."""
        used_keys = self.ensure_keys()
        query = encode_signed_query(sign_params(params, used_keys[0], used_keys[1]))
        payload = self._http.get_json(f"{endpoint}?{query}", headers=headers, timeout=timeout)
        if payload.get("code") == -403:
            with self._lock:
                if self._keys == used_keys:
                    self.refresh_keys()
                refreshed = self.ensure_keys()
            query = encode_signed_query(sign_params(params, refreshed[0], refreshed[1]))
            payload = self._http.get_json(f"{endpoint}?{query}", headers=headers, timeout=timeout)
        return payload
