"""Typed error hierarchy and stable error codes for bili-dl Core.

All error messages are display-safe by contract: they never carry cookies,
refresh tokens, signed URLs, proxy credentials, or raw HTTP response bodies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Optional


class ErrorCode(StrEnum):
    """Machine-readable error codes shared across SDK, CLI (--json), and frontends."""

    # Configuration, usage & filesystem
    CONFIG_PARSE = "config_parse"
    CONFIG_INVALID = "config_invalid"
    CONFIG_IO = "config_io"
    USAGE_ERROR = "usage_error"
    INTERACTIVE_REQUIRED = "interactive_required"
    FILESYSTEM_ERROR = "filesystem_error"
    FILE_CONFLICT = "file_conflict"

    # Authentication & session
    AUTH_NOT_LOGGED_IN = "auth_not_logged_in"
    AUTH_EXPIRED = "auth_expired"
    AUTH_LOCKED = "auth_locked"
    AUTH_QR_EXPIRED = "auth_qr_expired"
    AUTH_QR_PENDING = "auth_qr_pending"
    AUTH_QR_FAILED = "auth_qr_failed"
    AUTH_RENEWAL_FAILED = "auth_renewal_failed"
    AUTH_STORE_IO = "auth_store_io"
    AUTH_INVALID_CREDENTIAL = "auth_invalid_credential"

    # Transport & Bilibili API
    NETWORK_ERROR = "network_error"
    HTTP_STATUS = "http_status"
    RATE_LIMITED = "rate_limited"
    BAD_RESPONSE = "bad_response"
    WBI_ERROR = "wbi_error"

    # Target & video resolution
    INVALID_REFERENCE = "invalid_reference"
    UNSUPPORTED_TARGET = "unsupported_target"
    PART_NOT_FOUND = "part_not_found"
    VIDEO_META_ERROR = "video_meta_error"

    # Media & content
    DEPENDENCY_MISSING = "dependency_missing"
    DOWNLOAD_FAILED = "download_failed"
    POSTPROCESS_FAILED = "postprocess_failed"
    SUBTITLE_NOT_FOUND = "subtitle_not_found"
    SUBTITLE_ERROR = "subtitle_error"
    COMMENT_ERROR = "comment_error"

    # Lifecycle
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class ErrorInfo:
    """Serializable error representation attached to TaskResult or JSON output."""

    code: ErrorCode
    message: str
    status: Optional[int] = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": str(self.code),
            "message": self.message,
        }
        if self.status is not None:
            payload["status"] = self.status
        if self.details:
            payload["details"] = dict(self.details)
        return payload


class BiliError(Exception):
    """Base exception for all structured bili-dl failures."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        status: Optional[int] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details: dict[str, Any] = dict(details) if details else {}

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(
            code=self.code,
            message=self.message,
            status=self.status,
            details=dict(self.details),
        )


class ConfigError(BiliError):
    """Invalid, unreadable, or unparseable configuration."""


class UsageError(BiliError):
    """Invalid caller arguments, conflicting options, or unsupported execution mode."""

    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode = ErrorCode.USAGE_ERROR,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(code, message, details=details)


class AuthError(BiliError):
    """Authentication, credential, or session-store failure."""


class NotLoggedInError(AuthError):
    """Operation requires a logged-in session, but none is available."""

    def __init__(self, message: str = "尚未登录 B 站账号，请先执行登录") -> None:
        super().__init__(ErrorCode.AUTH_NOT_LOGGED_IN, message)


class SessionExpiredError(AuthError):
    """Stored session was rejected by Bilibili as expired or revoked."""

    def __init__(self, message: str = "登录会话已失效，请重新登录") -> None:
        super().__init__(ErrorCode.AUTH_EXPIRED, message)


class AuthLockError(AuthError):
    """Cross-process session lock could not be acquired in time."""

    def __init__(self, message: str = "另一项登录或续期操作正在进行，请稍后重试") -> None:
        super().__init__(ErrorCode.AUTH_LOCKED, message)


class QrExpiredError(AuthError):
    """Web QR login code expired before confirmation."""

    def __init__(self, message: str = "二维码已过期，请重新发起登录") -> None:
        super().__init__(ErrorCode.AUTH_QR_EXPIRED, message)


class QrPendingError(AuthError):
    """Web QR login challenge is still valid but not yet confirmed by the user."""

    def __init__(
        self,
        *,
        scanned: bool = False,
        message: Optional[str] = None,
    ) -> None:
        default_message = (
            "等待确认超时（已扫码，请在 B 站 App 中点击确认登录），确认后可直接重新执行 bili-dl auth qr-complete"
            if scanned
            else "等待扫码超时（尚未扫码），请扫码并在 B 站 App 中确认后重新执行 bili-dl auth qr-complete"
        )
        super().__init__(
            ErrorCode.AUTH_QR_PENDING,
            message or default_message,
            details={"scanned": scanned},
        )
        self.scanned = scanned


class NetworkError(BiliError):
    """HTTP transport, proxy, TLS, or protocol decoding failure."""


class HttpStatusError(NetworkError):
    """Non-2xx HTTP status from Bilibili or CDN."""

    def __init__(self, status: int, message: Optional[str] = None) -> None:
        super().__init__(
            ErrorCode.HTTP_STATUS,
            message or f"HTTP {status}",
            status=status,
        )


class RateLimitedError(NetworkError):
    """Request rejected by anti-bot risk control or rate limiting (e.g. 412, 429, -352)."""

    def __init__(
        self,
        message: str = "请求被 B 站限流或风控拒绝，请稍后重试",
        *,
        status: Optional[int] = None,
    ) -> None:
        super().__init__(ErrorCode.RATE_LIMITED, message, status=status)


class WbiError(BiliError):
    """WBI signing key extraction or parameter signing failure."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.WBI_ERROR, message)


class TargetError(BiliError):
    """Invalid video reference, unsupported URL, or metadata lookup failure."""


class InvalidReferenceError(TargetError):
    """Input cannot be parsed as a valid Bilibili reference or part selector."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.INVALID_REFERENCE, message)


class UnsupportedTargetError(TargetError):
    """Recognized Bilibili link that is not supported by the requested operation."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.UNSUPPORTED_TARGET, message)


class PartNotFoundError(TargetError):
    """Requested video part index does not exist on the target video."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.PART_NOT_FOUND, message)


class MediaError(BiliError):
    """Media tool discovery, download, container processing, or file conflict error."""


class DependencyMissingError(MediaError):
    """Required runtime dependency (such as yt-dlp or FFmpeg) is unavailable."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.DEPENDENCY_MISSING, message)


class PostProcessError(MediaError):
    """Audio extraction or container remux failed."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.POSTPROCESS_FAILED, message)


class FileConflictError(MediaError):
    """Destination file already exists and conflict policy forbids overwriting."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.FILE_CONFLICT, message)


class ContentError(BiliError):
    """Subtitle, comment, or archive content protocol failure."""


class SubtitleNotFoundError(ContentError):
    """No matching subtitle tracks exist for the requested video part."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.SUBTITLE_NOT_FOUND, message)


class CommentProtocolError(ContentError):
    """Comment pagination, ownership, or payload contract violated."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.COMMENT_ERROR, message)


class CancelledError(BiliError):
    """Cooperative cancellation requested by user or host frontend."""

    def __init__(self, message: str = "操作已取消") -> None:
        super().__init__(ErrorCode.CANCELLED, message)
