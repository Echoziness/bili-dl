"""Security boundary for the local Web UI: auth, CSRF/Host checks, and LAN path sandboxing."""

from __future__ import annotations

import hmac
import ipaddress
import secrets
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..core.errors import ConfigError, ErrorCode
from ..core.paths import expand_path

SESSION_COOKIE_NAME = "bili_dl_web_session"
MAX_JSON_BODY_BYTES = 256 * 1024
_MAX_SESSIONS = 16
_MAX_FAILED_TRACKED_IPS = 1024
_MAX_FAILED_ATTEMPTS = 5
_LOCKOUT_BASE_SECONDS = 2.0
_MAX_LOCKOUT_SECONDS = 30.0


def is_unc_path(raw: str | Path) -> bool:
    """Return True if *raw* looks like a Windows UNC or network share path (``\\\\server\\...``)."""
    text = str(raw).strip()
    return text.startswith("\\\\") or text.startswith("//")


def is_loopback_host(host: str) -> bool:
    """Return True if *host* strictly refers to a local loopback address."""
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _parse_host(host_header: str) -> tuple[str, Optional[int]]:
    raw = host_header.strip()
    if not raw:
        return "", None
    parsed = urllib.parse.urlsplit(f"http://{raw}")
    try:
        return (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return "", None


@dataclass(frozen=True)
class PasswordCheckResult:
    """Structured outcome of a LAN password verification attempt."""

    ok: bool
    message: Optional[str] = None
    rate_limited: bool = False


@dataclass(frozen=True)
class SecurityPolicy:
    """Immutable security rules fixed once at server startup."""

    loopback_only: bool
    launch_token: Optional[str]
    password: Optional[str]

    @property
    def requires_password(self) -> bool:
        return self.password is not None

    @property
    def allow_custom_paths(self) -> bool:
        return self.loopback_only

    @property
    def allow_remote_shutdown(self) -> bool:
        return self.loopback_only


class SecurityManager:
    """Single source of truth for Web UI authentication, anti-CSRF, and path rules."""

    def __init__(self, policy: SecurityPolicy) -> None:
        self.policy = policy
        self._lock = threading.Lock()
        self._sessions: deque[str] = deque(maxlen=_MAX_SESSIONS)
        self._failed: dict[str, tuple[int, float]] = {}

    @classmethod
    def for_bind(cls, host: str, *, password: Optional[str] = None) -> SecurityManager:
        loopback = is_loopback_host(host)
        clean_pwd = password.strip() if password is not None else None
        if not loopback and not clean_pwd:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                "非本机监听（如 --host 0.0.0.0）必须通过 --password 或 "
                "BILI_DL_WEB_PASSWORD 设置访问口令。",
            )
        token = secrets.token_urlsafe(32) if (loopback and not clean_pwd) else None
        return cls(
            SecurityPolicy(loopback_only=loopback, launch_token=token, password=clean_pwd or None)
        )

    def issue_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions.append(sid)
        return sid

    def exchange_launch_token(self, token: str) -> Optional[str]:
        expected = self.policy.launch_token
        if not expected or not token or not hmac.compare_digest(token, expected):
            return None
        return self.issue_session()

    def verify_password(self, candidate: str, client_ip: str) -> PasswordCheckResult:
        expected = self.policy.password
        if not expected:
            return PasswordCheckResult(ok=False, message="当前服务未启用口令登录")

        now = time.monotonic()
        with self._lock:
            attempts, blocked_until = self._failed.get(client_ip, (0, 0.0))
            if now < blocked_until:
                return PasswordCheckResult(
                    ok=False,
                    message=f"尝试过于频繁，请 {max(1, round(blocked_until - now))} 秒后再试",
                    rate_limited=True,
                )

        if hmac.compare_digest(candidate, expected):
            with self._lock:
                self._failed.pop(client_ip, None)
            return PasswordCheckResult(ok=True)

        with self._lock:
            if client_ip not in self._failed and len(self._failed) >= _MAX_FAILED_TRACKED_IPS:
                expired = [
                    ip for ip, (_cnt, until) in self._failed.items() if until > 0.0 and now >= until
                ]
                for ip in expired:
                    self._failed.pop(ip, None)
                if len(self._failed) >= _MAX_FAILED_TRACKED_IPS:
                    self._failed.pop(next(iter(self._failed)), None)
            attempts, _ = self._failed.get(client_ip, (0, 0.0))
            attempts += 1
            delay = 0.0
            if attempts >= _MAX_FAILED_ATTEMPTS:
                delay = min(
                    _MAX_LOCKOUT_SECONDS, _LOCKOUT_BASE_SECONDS * (2 ** min(attempts - 5, 4))
                )
            self._failed[client_ip] = (attempts, now + delay)
        return PasswordCheckResult(ok=False, message="访问口令不正确")

    def is_authenticated(
        self, *, cookie_sid: Optional[str], token_header: Optional[str] = None
    ) -> bool:
        if cookie_sid:
            with self._lock:
                if any(hmac.compare_digest(cookie_sid, active) for active in self._sessions):
                    return True
        if token_header and self.policy.launch_token:
            return hmac.compare_digest(token_header, self.policy.launch_token)
        return False

    def check_host_header(
        self, host_header: Optional[str], bound_port: Optional[int] = None
    ) -> bool:
        if not host_header:
            return False
        hostname, port = _parse_host(host_header)
        if not hostname:
            return False
        if bound_port is not None and port is not None and port != bound_port:
            return False
        return is_loopback_host(hostname) if self.policy.loopback_only else True

    def check_csrf_headers(
        self,
        *,
        host_header: Optional[str],
        origin_header: Optional[str],
        sec_fetch_site: Optional[str],
    ) -> bool:
        if sec_fetch_site and sec_fetch_site.strip().lower() not in {"same-origin", "none"}:
            return False
        if origin_header:
            try:
                parsed = urllib.parse.urlsplit(origin_header)
            except ValueError:
                return False
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return False
            if not host_header or parsed.netloc.lower() != host_header.strip().lower():
                return False
        return True

    def resolve_optional_dir(self, raw_dir: Optional[str]) -> Optional[Path]:
        if raw_dir is None or not raw_dir.strip():
            return None
        if not self.policy.allow_custom_paths:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID, "局域网模式已锁定默认输出目录，禁止自定义写入路径。"
            )
        return expand_path(raw_dir.strip())

    def resolve_output_dir(self, raw_dir: Optional[str], default_dir: Path) -> Path:
        return self.resolve_optional_dir(raw_dir) or default_dir

    def response_headers(self, *, is_api: bool) -> dict[str, str]:
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
        }
        if is_api:
            headers["Cache-Control"] = "no-store"
        else:
            headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data: https://*.hdslb.com https://*.biliimg.com; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
            )
            headers["Cache-Control"] = "no-cache"
        return headers
