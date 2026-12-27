"""Bilibili Web Cookie-renewal protocol (pure protocol, zero disk I/O)."""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Optional

from ..core.errors import AuthError, ErrorCode
from ..core.http import AUTH_TIMEOUT, BiliHttpClient
from .credential import Credential

COOKIE_INFO_API = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
COOKIE_REFRESH_API = "https://passport.bilibili.com/x/passport-login/web/cookie/refresh"
COOKIE_CONFIRM_REFRESH_API = "https://passport.bilibili.com/x/passport-login/web/confirm/refresh"
LOGOUT_API = "https://passport.bilibili.com/login/exit/v2"
CORRESPOND_URL_PREFIX = "https://www.bilibili.com/correspond/1/"

_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----
"""


@dataclass(frozen=True)
class RenewalRequirement:
    """Server verdict on whether this Web session currently needs renewal."""

    required: bool
    timestamp: Optional[int] = None


@dataclass(frozen=True)
class RefreshCandidate:
    """Candidate refreshed session returned before online verification & persistence."""

    credential: Credential
    new_refresh_token: str
    old_refresh_token: str


class _RefreshCsrfParser(HTMLParser):
    """Extract the server-rendered refresh_csrf from Bilibili's correspond page."""

    def __init__(self) -> None:
        super().__init__()
        self._in_target = False
        self.value: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        self._in_target = tag == "div" and dict(attrs).get("id") == "1-name"

    def handle_endtag(self, tag: str) -> None:
        if tag == "div":
            self._in_target = False

    def handle_data(self, data: str) -> None:
        if self._in_target and self.value is None:
            value = data.strip()
            if value:
                self.value = value


def correspond_path(timestamp: int) -> str:
    """RSA-OAEP encrypt ``refresh_<timestamp>`` using Bilibili's Web public key."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
    except ImportError as exc:
        raise AuthError(
            ErrorCode.DEPENDENCY_MISSING,
            "未安装会话续期加密组件（请重新安装 bili-dl）",
        ) from exc

    try:
        public_key = load_pem_public_key(_PUBLIC_KEY_PEM)
        if not isinstance(public_key, RSAPublicKey):
            raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "会话续期公钥类型无效")
        encrypted = public_key.encrypt(
            f"refresh_{timestamp}".encode(),
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except AuthError:
        raise
    except (TypeError, ValueError) as exc:
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "无法生成会话续期口令") from exc
    return encrypted.hex()


def check_requirement(http: BiliHttpClient, credential: Credential) -> RenewalRequirement:
    """Query Bilibili's ``cookie/info`` endpoint without mutating session state."""
    csrf = credential.bili_jct
    if not csrf:
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "当前会话缺少 bili_jct")
    payload = http.get_json(COOKIE_INFO_API, params={"csrf": csrf}, timeout=AUTH_TIMEOUT)
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict):
        message = str(payload.get("message") or "B 站拒绝检查会话续期")
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, message)
    required = data.get("refresh")
    if not isinstance(required, bool):
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "B 站未返回会话续期状态")
    timestamp = data.get("timestamp")
    if required and (isinstance(timestamp, bool) or not isinstance(timestamp, int)):
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "B 站未返回会话续期时间戳")
    return RenewalRequirement(
        required=required,
        timestamp=timestamp
        if isinstance(timestamp, int) and not isinstance(timestamp, bool)
        else None,
    )


def fetch_refresh_csrf(http: BiliHttpClient, timestamp: int) -> str:
    """Fetch and parse ``refresh_csrf`` from Bilibili's correspond page."""
    path_hex = correspond_path(timestamp)
    page = http.get_text(f"{CORRESPOND_URL_PREFIX}{path_hex}", timeout=AUTH_TIMEOUT)
    parser = _RefreshCsrfParser()
    parser.feed(page)
    if not parser.value:
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "B 站未返回会话续期口令")
    return parser.value


def refresh_session(
    http: BiliHttpClient,
    credential: Credential,
    refresh_token: str,
    timestamp: int,
) -> RefreshCandidate:
    """Perform ``correspond → cookie/refresh`` and return the candidate session."""
    csrf = credential.bili_jct
    if not csrf:
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "刷新前会话缺少 bili_jct")
    refresh_csrf = fetch_refresh_csrf(http, timestamp)
    payload = http.post_form_json(
        COOKIE_REFRESH_API,
        data={
            "csrf": csrf,
            "refresh_csrf": refresh_csrf,
            "source": "main_web",
            "refresh_token": refresh_token,
        },
        timeout=AUTH_TIMEOUT,
    )
    data = payload.get("data")
    new_token = data.get("refresh_token") if isinstance(data, dict) else None
    if payload.get("code") != 0 or not isinstance(new_token, str) or not new_token:
        message = str(payload.get("message") or "B 站拒绝刷新会话")
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, message)
    new_credential = Credential.from_cookie_jar(http.cookies)
    if new_credential.fingerprint == credential.fingerprint:
        raise AuthError(
            ErrorCode.AUTH_RENEWAL_FAILED,
            "B 站未返回新的登录凭证，已保留原会话",
        )
    return RefreshCandidate(
        credential=new_credential,
        new_refresh_token=new_token,
        old_refresh_token=refresh_token,
    )


def confirm_refresh(
    http: BiliHttpClient,
    credential: Credential,
    old_refresh_token: str,
) -> None:
    """Retire the old refresh token after the new session is durably stored."""
    csrf = credential.bili_jct
    if not csrf:
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, "确认续期时会话缺少 bili_jct")
    payload = http.post_form_json(
        COOKIE_CONFIRM_REFRESH_API,
        data={"csrf": csrf, "refresh_token": old_refresh_token},
        timeout=AUTH_TIMEOUT,
    )
    if payload.get("code") != 0:
        message = str(payload.get("message") or "B 站拒绝确认会话续期")
        raise AuthError(ErrorCode.AUTH_RENEWAL_FAILED, message)


def revoke_session(http: BiliHttpClient, credential: Credential) -> None:
    """Best-effort remote session revocation via Bilibili's Web logout endpoint."""
    csrf = credential.bili_jct
    if not csrf:
        raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "当前会话缺少 bili_jct")
    payload = http.post_form_json(
        LOGOUT_API,
        data={"biliCSRF": csrf},
        timeout=AUTH_TIMEOUT,
    )
    code = payload.get("code")
    if code in {0, -101, 2202}:
        return
    message = str(payload.get("message") or "B 站拒绝注销会话")
    raise AuthError(ErrorCode.AUTH_EXPIRED, message)
