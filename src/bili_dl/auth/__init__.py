"""Authentication and Web-session domain package."""

from __future__ import annotations

from .credential import CookieRecord, Credential, is_bili_domain
from .qr import (
    DEFAULT_QR_COMPLETE_WAIT,
    QrLoginPayload,
    QrSession,
    poll_qr_login,
    start_qr_login,
    validate_qrcode_key,
)
from .refresh import (
    RefreshCandidate,
    RenewalRequirement,
    check_requirement,
    confirm_refresh,
    correspond_path,
    fetch_refresh_csrf,
    refresh_session,
    revoke_session,
)
from .service import AuthService, AuthStatus, LoginResult, LogoutResult, ValidationInfo
from .store import (
    DEFAULT_LOCK_TIMEOUT,
    SESSION_SCHEMA_VERSION,
    FileSessionStore,
    MemorySessionStore,
    RenewalState,
    SessionSnapshot,
    SessionStore,
)

__all__ = [
    "DEFAULT_LOCK_TIMEOUT",
    "DEFAULT_QR_COMPLETE_WAIT",
    "SESSION_SCHEMA_VERSION",
    "AuthService",
    "AuthStatus",
    "CookieRecord",
    "Credential",
    "FileSessionStore",
    "LoginResult",
    "LogoutResult",
    "MemorySessionStore",
    "QrLoginPayload",
    "QrSession",
    "RefreshCandidate",
    "RenewalRequirement",
    "RenewalState",
    "SessionSnapshot",
    "SessionStore",
    "ValidationInfo",
    "check_requirement",
    "confirm_refresh",
    "correspond_path",
    "fetch_refresh_csrf",
    "is_bili_domain",
    "poll_qr_login",
    "refresh_session",
    "revoke_session",
    "start_qr_login",
    "validate_qrcode_key",
]
