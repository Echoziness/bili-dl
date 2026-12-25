"""Pluggable SessionStore protocol and atomic single-file session storage.

Default disk storage consolidates credentials and renewal metadata into one
restricted ``session.json`` (POSIX ``0o600``) protected by a cross-process
``filelock``. SDK callers may inject :class:`MemorySessionStore` or any custom
implementation (e.g. OS keyring, encrypted database, multi-account manager).
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from ..core.errors import AuthError, AuthLockError, ErrorCode
from ..core.paths import SESSION_FILENAME, SESSION_LOCK_FILENAME, default_session_dir
from .credential import Credential

SESSION_SCHEMA_VERSION = 1
DEFAULT_LOCK_TIMEOUT = 5.0


@dataclass(frozen=True)
class RenewalState:
    """Refresh credential and daily check throttle state bound to one session."""

    refresh_token: str
    session_fingerprint: str
    last_check_utc: Optional[str] = None
    pending_confirm_token: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.refresh_token or not self.session_fingerprint:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "续期状态缺少必要字段")

    def __repr__(self) -> str:
        return (
            f"RenewalState(fingerprint={self.session_fingerprint[:12]!r}, "
            f"last_check_utc={self.last_check_utc!r}, "
            f"has_pending_confirm={self.pending_confirm_token is not None})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "refresh_token": self.refresh_token,
            "session_fingerprint": self.session_fingerprint,
            "last_check_utc": self.last_check_utc,
            "pending_confirm_token": self.pending_confirm_token,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> RenewalState:
        token = raw.get("refresh_token")
        fingerprint = raw.get("session_fingerprint")
        last_check = raw.get("last_check_utc")
        pending = raw.get("pending_confirm_token")
        if (
            not isinstance(token, str)
            or not token
            or not isinstance(fingerprint, str)
            or not fingerprint
        ):
            raise AuthError(ErrorCode.AUTH_STORE_IO, "续期状态格式无效")
        if last_check is not None and not isinstance(last_check, str):
            raise AuthError(ErrorCode.AUTH_STORE_IO, "续期状态日期格式无效")
        if pending is not None and (not isinstance(pending, str) or not pending):
            raise AuthError(ErrorCode.AUTH_STORE_IO, "待确认续期凭证格式无效")
        return cls(
            refresh_token=token,
            session_fingerprint=fingerprint,
            last_check_utc=last_check,
            pending_confirm_token=pending,
        )


@dataclass(frozen=True)
class SessionSnapshot:
    """Complete durable state of one Bilibili Web session."""

    credential: Credential
    renewal: Optional[RenewalState] = None

    @property
    def renewal_eligible(self) -> bool:
        return (
            self.renewal is not None
            and self.credential.can_renew
            and self.renewal.session_fingerprint == self.credential.fingerprint
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SESSION_SCHEMA_VERSION,
            "credential": self.credential.to_dict(),
            "renewal": self.renewal.to_dict() if self.renewal is not None else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SessionSnapshot:
        version = raw.get("schema_version")
        if isinstance(version, bool) or version != SESSION_SCHEMA_VERSION:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "会话文件版本不受支持")
        cred_raw = raw.get("credential")
        if not isinstance(cred_raw, dict):
            raise AuthError(ErrorCode.AUTH_STORE_IO, "会话文件缺少 credential")
        credential = Credential.from_dict(cred_raw)
        renewal_raw = raw.get("renewal")
        renewal: Optional[RenewalState] = None
        if renewal_raw is not None:
            if not isinstance(renewal_raw, dict):
                raise AuthError(ErrorCode.AUTH_STORE_IO, "会话文件 renewal 格式无效")
            renewal = RenewalState.from_dict(renewal_raw)
        return cls(credential=credential, renewal=renewal)


class SessionStore(Protocol):
    """Storage protocol for loading, persisting, clearing, and locking sessions."""

    def load(self) -> Optional[SessionSnapshot]: ...

    def save(self, snapshot: SessionSnapshot) -> None: ...

    def clear(self) -> None: ...

    @contextlib.contextmanager
    def lock(self, timeout: float = DEFAULT_LOCK_TIMEOUT) -> Iterator[None]: ...


class MemorySessionStore:
    """In-memory SessionStore for stateless SDK callers, multi-account setups, and tests."""

    def __init__(self, initial: Optional[SessionSnapshot] = None) -> None:
        self._snapshot: Optional[SessionSnapshot] = initial
        self._mutex = threading.RLock()

    def load(self) -> Optional[SessionSnapshot]:
        with self._mutex:
            return self._snapshot

    def save(self, snapshot: SessionSnapshot) -> None:
        with self._mutex:
            self._snapshot = snapshot

    def clear(self) -> None:
        with self._mutex:
            self._snapshot = None

    @contextlib.contextmanager
    def lock(self, timeout: float = DEFAULT_LOCK_TIMEOUT) -> Iterator[None]:
        acquired = self._mutex.acquire(timeout=timeout)
        if not acquired:
            raise AuthLockError()
        try:
            yield
        finally:
            self._mutex.release()


class FileSessionStore:
    """Atomic, 0600-restricted JSON session store with cross-process locking."""

    def __init__(self, directory: Optional[Path] = None) -> None:
        self.directory = directory or default_session_dir()

    @property
    def session_path(self) -> Path:
        return self.directory / SESSION_FILENAME

    @property
    def lock_path(self) -> Path:
        return self.directory / SESSION_LOCK_FILENAME

    def load(self) -> Optional[SessionSnapshot]:
        path = self.session_path
        try:
            if not path.is_file():
                return None
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "会话文件无法读取或已损坏") from exc
        if not isinstance(raw, dict):
            raise AuthError(ErrorCode.AUTH_STORE_IO, "会话文件格式无效")
        return SessionSnapshot.from_dict(raw)

    def save(self, snapshot: SessionSnapshot) -> None:
        destination = self.session_path
        temp_path: Optional[Path] = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, raw_path = tempfile.mkstemp(
                prefix=f".{SESSION_FILENAME}.", suffix=".tmp", dir=destination.parent
            )
            temp_path = Path(raw_path)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                with contextlib.suppress(OSError):
                    os.chmod(temp_path, 0o600)
                json.dump(snapshot.to_dict(), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(temp_path, destination)
            temp_path = None
        except OSError as exc:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "无法保存会话文件") from exc
        finally:
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    temp_path.unlink(missing_ok=True)

    def clear(self) -> None:
        try:
            self.session_path.unlink(missing_ok=True)
        except OSError as exc:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "无法删除本地会话文件") from exc

    @contextlib.contextmanager
    def lock(self, timeout: float = DEFAULT_LOCK_TIMEOUT) -> Iterator[None]:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            file_lock = FileLock(self.lock_path, timeout=timeout)
            file_lock.acquire()
        except FileLockTimeout as exc:
            raise AuthLockError() from exc
        except OSError as exc:
            raise AuthError(ErrorCode.AUTH_STORE_IO, "无法创建或打开会话锁文件") from exc
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                file_lock.release()
