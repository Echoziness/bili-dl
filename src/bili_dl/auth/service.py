"""Authentication domain service: QR login, online validation, status, and renewal transactions."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

import httpx

from ..core.errors import (
    AuthError,
    AuthLockError,
    BiliError,
    ErrorCode,
    NetworkError,
    NotLoggedInError,
    SessionExpiredError,
)
from ..core.events import CancelToken
from ..core.http import AUTH_TIMEOUT, BiliHttpClient
from ..core.models import WarningInfo
from ..core.wbi import NAV_API
from . import qr, refresh
from .credential import Credential
from .store import RenewalState, SessionSnapshot, SessionStore


def _utc_today_default() -> str:
    return datetime.now(UTC).date().isoformat()


@dataclass(frozen=True)
class ValidationInfo:
    """Result of probing ``nav`` for one credential."""

    valid: bool
    online_verified: bool
    uname: Optional[str] = None
    mid: Optional[int] = None
    degraded_reason: Optional[str] = None


@dataclass(frozen=True)
class LoginResult:
    """Outcome of a verified, durably stored QR login."""

    uname: str
    auto_renewal_enabled: bool
    warnings: tuple[WarningInfo, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "uname": self.uname,
            "auto_renewal_enabled": self.auto_renewal_enabled,
            "warnings": [item.to_dict() for item in self.warnings],
        }


@dataclass(frozen=True)
class LogoutResult:
    """Outcome of revoking and clearing the local Bilibili session."""

    had_session: bool
    remote_revoked: bool
    warnings: tuple[WarningInfo, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "had_session": self.had_session,
            "remote_revoked": self.remote_revoked,
            "warnings": [item.to_dict() for item in self.warnings],
        }


@dataclass(frozen=True)
class AuthStatus:
    """Read-only account & renewal status (never triggers renewal or QR login)."""

    logged_in: bool
    online_verified: bool
    uname: Optional[str] = None
    renewal_required: Optional[bool] = None
    renewal_check_error: Optional[str] = None
    auto_renewal_enabled: bool = False
    pending_confirmation: bool = False
    warnings: tuple[WarningInfo, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "logged_in": self.logged_in,
            "online_verified": self.online_verified,
            "uname": self.uname,
            "renewal_required": self.renewal_required,
            "renewal_check_error": self.renewal_check_error,
            "auto_renewal_enabled": self.auto_renewal_enabled,
            "pending_confirmation": self.pending_confirmation,
            "warnings": [item.to_dict() for item in self.warnings],
        }


class AuthService:
    """Coordinate Bilibili QR login, status checks, and atomic daily renewal."""

    def __init__(
        self,
        store: SessionStore,
        *,
        proxy: str = "",
        transport: Optional[httpx.BaseTransport] = None,
        utc_today: Optional[Callable[[], str]] = None,
    ) -> None:
        self.store = store
        self.proxy = proxy
        self._transport = transport
        self._utc_today = utc_today or _utc_today_default

    def _client(self, credential: Optional[Credential] = None) -> BiliHttpClient:
        cookies = credential.to_httpx_cookies() if credential is not None else None
        return BiliHttpClient(
            proxy=self.proxy,
            timeout=AUTH_TIMEOUT,
            cookies=cookies,
            transport=self._transport,
        )

    def validate_credential(
        self,
        credential: Credential,
        *,
        allow_degrade: bool = True,
    ) -> ValidationInfo:
        """Probe ``nav``; optionally degrade on transient transport/risk errors."""
        try:
            with self._client(credential) as http:
                payload = http.get_json(NAV_API, timeout=AUTH_TIMEOUT)
        except NetworkError as exc:
            if allow_degrade:
                return ValidationInfo(
                    valid=True,
                    online_verified=False,
                    degraded_reason=exc.message,
                )
            raise AuthError(
                ErrorCode.AUTH_EXPIRED,
                f"无法在线验证新会话（{exc.message}），未改动现有会话",
            ) from exc

        data = payload.get("data")
        if payload.get("code") == 0 and isinstance(data, dict) and data.get("isLogin") is True:
            uname = str(data.get("uname") or "?")
            mid_raw = data.get("mid")
            mid = mid_raw if type(mid_raw) is int else None
            return ValidationInfo(valid=True, online_verified=True, uname=uname, mid=mid)
        return ValidationInfo(valid=False, online_verified=True)

    def start_qr_login(self) -> qr.QrSession:
        """Phase 1 of stateless QR login: issue a QR session and close its socket immediately."""
        return qr.start_qr_login(proxy=self.proxy, transport=self._transport)

    def complete_qr_login(
        self,
        qrcode_key: str,
        *,
        wait_seconds: Optional[float] = qr.DEFAULT_QR_COMPLETE_WAIT,
        on_scanned: Optional[Callable[[], None]] = None,
        cancel: Optional[CancelToken] = None,
        poll_interval: float = qr.QR_POLL_INTERVAL,
        max_polls: Optional[int] = None,
    ) -> LoginResult:
        """Phase 2 of stateless QR login: exchange a confirmed ``qrcode_key``, validate, and persist."""
        polled = qr.poll_qr_login(
            qrcode_key,
            proxy=self.proxy,
            transport=self._transport,
            cancel=cancel,
            on_scanned=on_scanned,
            poll_interval=poll_interval,
            wait_seconds=wait_seconds,
            max_polls=max_polls,
        )
        validation = self.validate_credential(polled.credential, allow_degrade=False)
        if not validation.valid:
            raise AuthError(ErrorCode.AUTH_QR_FAILED, "新会话未通过登录验证，未改动现有会话")

        warnings: list[WarningInfo] = []
        renewal: Optional[RenewalState] = None
        if not polled.refresh_token:
            warnings.append(
                WarningInfo(
                    "renewal_unavailable",
                    "B 站未返回续期凭证，会话失效后需重新扫码登录",
                )
            )
        elif not polled.credential.can_renew:
            warnings.append(
                WarningInfo(
                    "renewal_unavailable",
                    "新会话缺少 bili_jct，自动续期未启用",
                )
            )
        else:
            renewal = RenewalState(
                refresh_token=polled.refresh_token,
                session_fingerprint=polled.credential.fingerprint,
            )

        snapshot = SessionSnapshot(credential=polled.credential, renewal=renewal)
        with self.store.lock():
            self.store.save(snapshot)

        return LoginResult(
            uname=validation.uname or "?",
            auto_renewal_enabled=renewal is not None,
            warnings=tuple(warnings),
        )

    def login_qr(
        self,
        *,
        on_session: Callable[[qr.QrSession], None],
        on_scanned: Optional[Callable[[], None]] = None,
        cancel: Optional[CancelToken] = None,
        poll_interval: float = qr.QR_POLL_INTERVAL,
        max_polls: int = qr.QR_MAX_POLLS,
    ) -> LoginResult:
        """Interactive single-call QR login composed directly from ``start_qr_login`` + ``complete_qr_login``."""
        session = self.start_qr_login()
        on_session(session)
        return self.complete_qr_login(
            session.key,
            wait_seconds=None,
            on_scanned=on_scanned,
            cancel=cancel,
            poll_interval=poll_interval,
            max_polls=max_polls,
        )

    def ensure_session(
        self,
        *,
        on_warning: Optional[Callable[[WarningInfo], None]] = None,
    ) -> Credential:
        """Load, validate, and opportunistically renew the stored session.

        Raises :class:`NotLoggedInError` when no session exists or
        :class:`SessionExpiredError` when Bilibili explicitly rejects it.
        Renewal failures never block an otherwise valid credential.
        """
        snapshot = self.store.load()
        if snapshot is None:
            raise NotLoggedInError()

        validation = self.validate_credential(snapshot.credential, allow_degrade=True)
        if not validation.valid:
            raise SessionExpiredError()
        if not validation.online_verified and validation.degraded_reason and on_warning:
            on_warning(
                WarningInfo(
                    "nav_degraded",
                    f"无法在线验证会话（{validation.degraded_reason}），降级使用本地会话",
                )
            )

        return self._renew_if_due(snapshot.credential, on_warning=on_warning)

    def _renew_if_due(
        self,
        fallback_credential: Credential,
        *,
        on_warning: Optional[Callable[[WarningInfo], None]] = None,
    ) -> Credential:
        def warn(code: str, message: str) -> None:
            if on_warning is not None:
                on_warning(WarningInfo(code, message))

        try:
            with self.store.lock():
                return self._renew_if_due_locked(fallback_credential, warn)
        except AuthLockError:
            warn("renewal_skipped_locked", "另一项登录或续期操作正在进行，本次跳过自动续期")
            with contextlib.suppress(AuthError):
                latest = self.store.load()
                if latest is not None:
                    return latest.credential
            return fallback_credential
        except AuthError as exc:
            warn(str(exc.code), f"自动续期失败，继续使用当前会话：{exc.message}")
            return fallback_credential

    def _reconcile_pending_confirm(
        self,
        credential: Credential,
        renewal: RenewalState,
        warn: Callable[[str, str], None],
    ) -> Optional[RenewalState]:
        if renewal.pending_confirm_token is None:
            return renewal
        try:
            with self._client(credential) as http:
                refresh.confirm_refresh(http, credential, renewal.pending_confirm_token)
        except NetworkError as exc:
            warn("renewal_confirm_pending", f"网络异常，暂未完成上次会话续期确认：{exc.message}")
            return None
        except AuthError as exc:
            # Server deterministically rejected the stale token (e.g. already confirmed or
            # retired); clear pending_confirm_token so daily renewal is not permanently wedged.
            warn(
                "renewal_confirm_pending_cleared",
                f"上次待确认续期凭证已失效，已自动清理标记：{exc.message}",
            )
        except BiliError as exc:
            warn("renewal_confirm_pending", f"无法完成上次会话续期确认：{exc.message}")
            return None

        cleared = RenewalState(
            refresh_token=renewal.refresh_token,
            session_fingerprint=renewal.session_fingerprint,
            last_check_utc=renewal.last_check_utc,
            pending_confirm_token=None,
        )
        try:
            self.store.save(SessionSnapshot(credential=credential, renewal=cleared))
        except AuthError as exc:
            warn("renewal_state_save", f"已处理上次续期确认，但更新本地状态失败：{exc.message}")
            return None
        return cleared

    def _fetch_renewed_candidate(
        self,
        credential: Credential,
        renewal: RenewalState,
        today: str,
        warn: Callable[[str, str], None],
    ) -> Optional[refresh.RefreshCandidate]:
        with self._client(credential) as http:
            try:
                requirement = refresh.check_requirement(http, credential)
            except BiliError as exc:
                warn("renewal_check_failed", f"无法检查会话续期：{exc.message}")
                return None

            if not requirement.required:
                updated = SessionSnapshot(
                    credential=credential,
                    renewal=RenewalState(
                        refresh_token=renewal.refresh_token,
                        session_fingerprint=renewal.session_fingerprint,
                        last_check_utc=today,
                    ),
                )
                try:
                    self.store.save(updated)
                except AuthError as exc:
                    warn("renewal_state_save", f"无法记录每日续期检查：{exc.message}")
                return None

            if requirement.timestamp is None:
                warn("renewal_missing_timestamp", "会话续期检查缺少时间戳")
                return None

            try:
                candidate = refresh.refresh_session(
                    http, credential, renewal.refresh_token, requirement.timestamp
                )
            except BiliError as exc:
                warn("renewal_refresh_failed", f"无法刷新会话：{exc.message}")
                return None

        try:
            verified = self.validate_credential(candidate.credential, allow_degrade=False)
        except AuthError as exc:
            warn("renewal_verify_failed", exc.message)
            return None
        if not verified.valid:
            warn("renewal_verify_failed", "刷新后的新会话未通过验证，保留原会话")
            return None
        return candidate

    def _commit_renewed_session(
        self,
        candidate: refresh.RefreshCandidate,
        today: str,
        warn: Callable[[str, str], None],
    ) -> Optional[Credential]:
        pending_snapshot = SessionSnapshot(
            credential=candidate.credential,
            renewal=RenewalState(
                refresh_token=candidate.new_refresh_token,
                session_fingerprint=candidate.credential.fingerprint,
                last_check_utc=today,
                pending_confirm_token=candidate.old_refresh_token,
            ),
        )
        try:
            self.store.save(pending_snapshot)
        except AuthError as exc:
            warn("renewal_save_failed", f"无法保存刷新后的会话：{exc.message}")
            return None

        try:
            with self._client(candidate.credential) as confirm_http:
                refresh.confirm_refresh(
                    confirm_http, candidate.credential, candidate.old_refresh_token
                )
        except BiliError as exc:
            warn("renewal_confirm_failed", f"新会话已保存，但无法确认旧续期凭证：{exc.message}")
            return candidate.credential

        final_snapshot = SessionSnapshot(
            credential=candidate.credential,
            renewal=RenewalState(
                refresh_token=candidate.new_refresh_token,
                session_fingerprint=candidate.credential.fingerprint,
                last_check_utc=today,
                pending_confirm_token=None,
            ),
        )
        try:
            self.store.save(final_snapshot)
        except AuthError as exc:
            warn("renewal_state_save", f"续期已确认，但无法清除待确认标记：{exc.message}")
        return candidate.credential

    def _renew_if_due_locked(
        self,
        fallback_credential: Credential,
        warn: Callable[[str, str], None],
    ) -> Credential:
        snapshot = self.store.load()
        if snapshot is None:
            return fallback_credential
        credential = snapshot.credential
        renewal = snapshot.renewal
        if renewal is None:
            return credential
        if renewal.session_fingerprint != credential.fingerprint:
            warn("renewal_fingerprint_mismatch", "续期凭证与当前会话不匹配，自动续期不可用")
            return credential
        if not credential.can_renew:
            warn("renewal_missing_csrf", "当前会话缺少 bili_jct，无法自动续期")
            return credential

        reconciled = self._reconcile_pending_confirm(credential, renewal, warn)
        if reconciled is None:
            return credential

        today = self._utc_today()
        if reconciled.last_check_utc == today:
            return credential

        candidate = self._fetch_renewed_candidate(credential, reconciled, today, warn)
        if candidate is None:
            return credential

        committed = self._commit_renewed_session(candidate, today, warn)
        return committed if committed is not None else credential

    def status(self) -> AuthStatus:
        """Read-only status probe: never renews, never mutates store, never starts QR."""
        warnings: list[WarningInfo] = []
        try:
            snapshot = self.store.load()
        except AuthError as exc:
            return AuthStatus(
                logged_in=False,
                online_verified=False,
                warnings=(WarningInfo(str(exc.code), exc.message),),
            )
        if snapshot is None:
            return AuthStatus(logged_in=False, online_verified=False)

        validation = self.validate_credential(snapshot.credential, allow_degrade=True)
        if not validation.online_verified and validation.degraded_reason:
            warnings.append(
                WarningInfo(
                    "nav_degraded",
                    f"无法在线确认登录状态（{validation.degraded_reason}）",
                )
            )

        renewal_required: Optional[bool] = None
        renewal_check_error: Optional[str] = None
        if validation.valid and snapshot.credential.can_renew:
            try:
                with self._client(snapshot.credential) as http:
                    req = refresh.check_requirement(http, snapshot.credential)
                renewal_required = req.required
            except BiliError as exc:
                renewal_check_error = exc.message

        renewal = snapshot.renewal
        auto_enabled = snapshot.renewal_eligible
        pending = bool(auto_enabled and renewal is not None and renewal.pending_confirm_token)
        if renewal is not None and not auto_enabled:
            warnings.append(
                WarningInfo("renewal_unavailable", "本地续期凭证与当前会话不匹配或缺少 bili_jct")
            )

        return AuthStatus(
            logged_in=validation.valid,
            online_verified=validation.online_verified,
            uname=validation.uname,
            renewal_required=renewal_required,
            renewal_check_error=renewal_check_error,
            auto_renewal_enabled=auto_enabled,
            pending_confirmation=pending,
            warnings=tuple(warnings),
        )

    def logout(self) -> LogoutResult:
        """Best-effort revoke remote Bilibili session, then always clear local state."""
        warnings: list[WarningInfo] = []
        had_session = False
        remote_revoked = False

        with self.store.lock():
            snapshot: Optional[SessionSnapshot] = None
            try:
                snapshot = self.store.load()
            except AuthError as exc:
                had_session = True
                warnings.append(
                    WarningInfo(
                        "remote_logout_skipped",
                        f"本地会话无法读取，已直接清除本地文件（{exc.message}）",
                    )
                )

            if snapshot is not None:
                had_session = True
                if snapshot.credential.bili_jct:
                    try:
                        with self._client(snapshot.credential) as http:
                            refresh.revoke_session(http, snapshot.credential)
                        remote_revoked = True
                    except BiliError as exc:
                        warnings.append(
                            WarningInfo(
                                "remote_logout_failed",
                                f"本地会话已清除，但未能在线吊销远端会话：{exc.message}",
                            )
                        )
                else:
                    warnings.append(
                        WarningInfo(
                            "remote_logout_missing_csrf",
                            "本地会话已清除，但缺少 bili_jct，无法在线吊销远端会话",
                        )
                    )

            self.store.clear()

        return LogoutResult(
            had_session=had_session,
            remote_revoked=remote_revoked,
            warnings=tuple(warnings),
        )
