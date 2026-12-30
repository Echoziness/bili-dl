"""Pure stateless Bilibili Web QR-login protocol (zero terminal or QR-image rendering)."""

from __future__ import annotations

import math
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from ..core.errors import AuthError, ConfigError, ErrorCode, QrExpiredError, QrPendingError
from ..core.events import CancelToken, sleep_or_cancel
from ..core.http import BiliHttpClient
from ..core.models import WarningInfo
from .credential import CookieRecord, Credential, is_bili_domain

QR_GENERATE_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
QR_POLL_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
QR_TIMEOUT = 10.0
QR_POLL_INTERVAL = 1.0
QR_MAX_POLLS = 180
DEFAULT_QR_COMPLETE_WAIT = 15.0
_MAX_QRCODE_KEY_LENGTH = 128


@dataclass(frozen=True)
class QrSession:
    """Stateless Bilibili QR login challenge (immutable data; holds no open HTTP socket)."""

    url: str
    key: str
    warnings: tuple[WarningInfo, ...] = ()

    def __repr__(self) -> str:
        return "QrSession(url=<redacted>, key=<redacted>)"

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "qrcode_key": self.key,
            "warnings": [item.to_dict() for item in self.warnings],
        }


@dataclass(frozen=True)
class QrLoginPayload:
    """Credentials returned by Bilibili upon successful QR confirmation."""

    credential: Credential
    refresh_token: Optional[str]


def validate_qrcode_key(key: str) -> str:
    """Normalize and validate an opaque Bilibili ``qrcode_key`` challenge token."""
    cleaned = key.strip()
    if (
        not cleaned
        or len(cleaned) > _MAX_QRCODE_KEY_LENGTH
        or any(not (ch.isascii() and (ch.isalnum() or ch in "_-")) for ch in cleaned)
    ):
        raise AuthError(ErrorCode.AUTH_QR_FAILED, "qrcode_key 格式无效，请重新生成登录二维码")
    return cleaned


def _valid_login_url(url: str, key: str) -> bool:
    """Accept only Bilibili's HTTPS confirmation URL matching this QR key."""
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        keys = urllib.parse.parse_qs(parsed.query).get("qrcode_key", [])
        return (
            parsed.scheme == "https"
            and is_bili_domain(host)
            and parsed.username is None
            and parsed.password is None
            and parsed.port in {None, 443}
            and keys == [key]
        )
    except ValueError:
        return False


def _fallback_credential_from_url(payload: dict[str, Any]) -> Optional[Credential]:
    value = payload.get("url")
    if not isinstance(value, str) or not value:
        return None
    fields = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(value).query))
    allowed = ("DedeUserID", "DedeUserID__ckMd5", "SESSDATA", "bili_jct", "sid")
    records = [CookieRecord(name=name, value=fields[name]) for name in allowed if fields.get(name)]
    if not any(rec.name == "SESSDATA" for rec in records):
        return None
    return Credential.from_cookies({rec.name: rec.value for rec in records})


def start_qr_login(
    *,
    proxy: str = "",
    transport: Optional[httpx.BaseTransport] = None,
) -> QrSession:
    """Request a new Bilibili Web QR challenge and close the HTTP session immediately."""
    with BiliHttpClient(proxy=proxy, timeout=QR_TIMEOUT, transport=transport) as http:
        data = http.get_json(QR_GENERATE_API, timeout=QR_TIMEOUT)

    payload = data.get("data")
    if data.get("code") != 0 or not isinstance(payload, dict):
        message = str(data.get("message") or "B 站拒绝生成二维码")
        raise AuthError(ErrorCode.AUTH_QR_FAILED, f"获取二维码失败：{message}")

    url = payload.get("url")
    key = payload.get("qrcode_key")
    if not isinstance(url, str) or not url or not isinstance(key, str) or not key:
        raise AuthError(ErrorCode.AUTH_QR_FAILED, "B 站未返回可用的二维码")
    if not _valid_login_url(url, key):
        raise AuthError(ErrorCode.AUTH_QR_FAILED, "B 站返回的登录网址格式异常")
    return QrSession(url=url, key=key)


def _poll_qr_once(http: BiliHttpClient, key: str) -> tuple[str, Optional[QrLoginPayload]]:
    """Query Bilibili's stateless QR poll endpoint once and classify its status."""
    data = http.get_json(
        QR_POLL_API,
        params={"qrcode_key": key},
        timeout=QR_TIMEOUT,
    )
    payload = data.get("data")
    if data.get("code") != 0 or not isinstance(payload, dict):
        message = str(data.get("message") or "B 站返回异常状态")
        raise AuthError(ErrorCode.AUTH_QR_FAILED, f"查询扫码状态失败：{message}")

    status = payload.get("code")
    if status == 0:
        try:
            credential = Credential.from_cookie_jar(http.cookies)
        except AuthError:
            fallback = _fallback_credential_from_url(payload)
            if fallback is None:
                raise AuthError(ErrorCode.AUTH_QR_FAILED, "扫码成功，但未收到 SESSDATA") from None
            credential = fallback
        token = payload.get("refresh_token")
        refresh_token = token if isinstance(token, str) and token else None
        return "confirmed", QrLoginPayload(credential=credential, refresh_token=refresh_token)

    if status == 86038:
        raise QrExpiredError()

    if status == 86090:
        return "scanned", None

    if status == 86101:
        return "pending", None

    message = str(payload.get("message") or f"未知状态 {status}")
    raise AuthError(ErrorCode.AUTH_QR_FAILED, f"扫码失败：{message}")


def poll_qr_login(
    session_or_key: QrSession | str,
    *,
    proxy: str = "",
    transport: Optional[httpx.BaseTransport] = None,
    cancel: Optional[CancelToken] = None,
    on_scanned: Optional[Callable[[], None]] = None,
    poll_interval: float = QR_POLL_INTERVAL,
    wait_seconds: Optional[float] = None,
    max_polls: Optional[int] = None,
) -> QrLoginPayload:
    """Poll a Bilibili QR challenge in a fresh isolated HTTP session.

    - Bounded time window (``wait_seconds`` in ``[0, 180]``): performs at least one
      immediate check, then retries until confirmed, expired, cancelled, or the
      window elapses (raising :class:`QrPendingError` when still valid).
    - Full interactive login (default when ``wait_seconds is None``): polls up to
      ``max_polls`` (default 180) and raises :class:`QrExpiredError` on exhaustion.
    """
    raw_key = session_or_key.key if isinstance(session_or_key, QrSession) else session_or_key
    key = validate_qrcode_key(raw_key)

    if wait_seconds is not None:
        if (
            isinstance(wait_seconds, bool)
            or not math.isfinite(wait_seconds)
            or wait_seconds < 0.0
            or wait_seconds > float(QR_MAX_POLLS)
        ):
            raise ConfigError(ErrorCode.CONFIG_INVALID, f"等待秒数必须在 0 到 {QR_MAX_POLLS} 之间")

    scanned_notified = False
    last_state = "pending"
    deadline = (time.monotonic() + wait_seconds) if wait_seconds is not None else None
    poll_limit = QR_MAX_POLLS if max_polls is None else max_polls

    with BiliHttpClient(proxy=proxy, timeout=QR_TIMEOUT, transport=transport) as http:
        polls = 0
        while True:
            if cancel is not None:
                cancel.raise_if_cancelled("登录已取消")
            state, result = _poll_qr_once(http, key)
            polls += 1
            if state == "confirmed" and result is not None:
                return result
            last_state = state
            if state == "scanned" and not scanned_notified:
                scanned_notified = True
                if on_scanned is not None:
                    on_scanned()

            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise QrPendingError(scanned=(last_state == "scanned"))
                sleep_or_cancel(min(poll_interval, remaining), cancel, message="登录已取消")
            else:
                if polls >= poll_limit:
                    raise QrExpiredError("等待扫码超时，请重新发起登录")
                sleep_or_cancel(poll_interval, cancel, message="登录已取消")
