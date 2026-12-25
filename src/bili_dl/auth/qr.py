"""Pure Bilibili Web QR-login protocol (zero terminal or QR-image rendering)."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Optional

import httpx

from ..core.errors import AuthError, ErrorCode, QrExpiredError
from ..core.events import CancelToken
from ..core.http import BiliHttpClient
from .credential import CookieRecord, Credential, is_bili_domain

QR_GENERATE_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
QR_POLL_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
QR_TIMEOUT = 10.0
QR_POLL_INTERVAL = 1.0
QR_MAX_POLLS = 180


@dataclass(frozen=True)
class QrSession:
    """In-memory QR login challenge and its isolated HTTP session."""

    url: str
    key: str
    http: BiliHttpClient

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> QrSession:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        self.close()


@dataclass(frozen=True)
class QrLoginPayload:
    """Credentials returned by Bilibili upon successful QR confirmation."""

    credential: Credential
    refresh_token: Optional[str]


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
    """Request a new isolated Bilibili Web QR login session."""
    http = BiliHttpClient(proxy=proxy, timeout=QR_TIMEOUT, transport=transport)
    try:
        data = http.get_json(QR_GENERATE_API, timeout=QR_TIMEOUT)
    except Exception:
        http.close()
        raise

    payload = data.get("data")
    if data.get("code") != 0 or not isinstance(payload, dict):
        http.close()
        message = str(data.get("message") or "B 站拒绝生成二维码")
        raise AuthError(ErrorCode.AUTH_QR_FAILED, f"获取二维码失败：{message}")

    url = payload.get("url")
    key = payload.get("qrcode_key")
    if not isinstance(url, str) or not url or not isinstance(key, str) or not key:
        http.close()
        raise AuthError(ErrorCode.AUTH_QR_FAILED, "B 站未返回可用的二维码")
    if not _valid_login_url(url, key):
        http.close()
        raise AuthError(ErrorCode.AUTH_QR_FAILED, "B 站返回的登录网址格式异常")
    return QrSession(url=url, key=key, http=http)


def poll_qr_login(
    session: QrSession,
    *,
    cancel: Optional[CancelToken] = None,
    on_scanned: Optional[Callable[[], None]] = None,
    poll_interval: float = QR_POLL_INTERVAL,
    max_polls: int = QR_MAX_POLLS,
) -> QrLoginPayload:
    """Poll until confirmation, expiration, error, or cooperative cancellation."""
    scanned_notified = False
    for _ in range(max_polls):
        if cancel is not None:
            cancel.raise_if_cancelled("登录已取消")
        data = session.http.get_json(
            QR_POLL_API,
            params={"qrcode_key": session.key},
            timeout=QR_TIMEOUT,
        )
        payload = data.get("data")
        if data.get("code") != 0 or not isinstance(payload, dict):
            message = str(data.get("message") or "B 站返回异常状态")
            raise AuthError(ErrorCode.AUTH_QR_FAILED, f"查询扫码状态失败：{message}")

        status = payload.get("code")
        if status == 0:
            try:
                credential = Credential.from_cookie_jar(session.http.cookies)
            except AuthError:
                fallback = _fallback_credential_from_url(payload)
                if fallback is None:
                    raise AuthError(
                        ErrorCode.AUTH_QR_FAILED, "扫码成功，但未收到 SESSDATA"
                    ) from None
                credential = fallback
            token = payload.get("refresh_token")
            refresh_token = token if isinstance(token, str) and token else None
            return QrLoginPayload(credential=credential, refresh_token=refresh_token)

        if status == 86038:
            raise QrExpiredError()

        if status not in {86101, 86090}:
            message = str(payload.get("message") or f"未知状态 {status}")
            raise AuthError(ErrorCode.AUTH_QR_FAILED, f"扫码失败：{message}")

        if status == 86090 and not scanned_notified:
            scanned_notified = True
            if on_scanned is not None:
                on_scanned()

        if poll_interval > 0:
            if cancel is not None:
                if cancel.wait(poll_interval):
                    cancel.raise_if_cancelled("登录已取消")
            else:
                import time

                time.sleep(poll_interval)

    raise QrExpiredError("等待扫码超时，请重新发起登录")
