"""Industry-standard Bilibili Credential value object and CookieJar bridge.

Single source of truth for Bilibili domain filtering and Cookie serialization.
Never prints secret values in ``repr()`` or error messages.
"""

from __future__ import annotations

import hashlib
import http.cookiejar
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import httpx

from ..core.errors import AuthError, ErrorCode


def is_bili_domain(domain: str) -> bool:
    """Strictly match ``bilibili.com`` or any subdomain such as ``.bilibili.com``."""
    normalized = domain.strip().lstrip(".").lower()
    return normalized == "bilibili.com" or normalized.endswith(".bilibili.com")


@dataclass(frozen=True)
class CookieRecord:
    """One Bilibili-scoped HTTP cookie entry."""

    name: str
    value: str
    domain: str = ".bilibili.com"
    path: str = "/"
    secure: bool = True
    expires: int = 0

    def __post_init__(self) -> None:
        if not self.name:
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "Cookie 名称不能为空")
        if not is_bili_domain(self.domain):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "只允许存储 B 站域名 Cookie")

    def __repr__(self) -> str:
        return f"CookieRecord(name={self.name!r}, domain={self.domain!r}, path={self.path!r})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "secure": self.secure,
            "expires": self.expires,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CookieRecord:
        name = raw.get("name")
        value = raw.get("value")
        domain = raw.get("domain", ".bilibili.com")
        path = raw.get("path", "/")
        secure = raw.get("secure", True)
        expires = raw.get("expires", 0)
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not isinstance(domain, str)
            or not isinstance(path, str)
            or not isinstance(secure, bool)
            or isinstance(expires, bool)
            or not isinstance(expires, int)
        ):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "Cookie 记录格式无效")
        return cls(
            name=name,
            value=value,
            domain=domain,
            path=path or "/",
            secure=secure,
            expires=max(0, expires),
        )


def _dedupe_records(records: Iterable[CookieRecord]) -> tuple[CookieRecord, ...]:
    seen: dict[tuple[str, str, str], CookieRecord] = {}
    for record in records:
        seen[(record.domain.lower(), record.path, record.name)] = record
    return tuple(seen.values())


@dataclass(frozen=True)
class Credential:
    """Immutable Bilibili Web session credential suitable for SDK injection."""

    sessdata: str
    bili_jct: Optional[str] = None
    dedeuserid: Optional[str] = None
    cookies: tuple[CookieRecord, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.sessdata, str) or not self.sessdata.strip():
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "凭证缺少有效的 SESSDATA")
        if self.bili_jct is not None and not isinstance(self.bili_jct, str):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "bili_jct 格式无效")
        if self.dedeuserid is not None and not isinstance(self.dedeuserid, str):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "DedeUserID 格式无效")

        normalized = list(self.cookies)
        existing_names = {item.name for item in normalized}
        if "SESSDATA" not in existing_names:
            normalized.append(CookieRecord(name="SESSDATA", value=self.sessdata))
        if self.bili_jct and "bili_jct" not in existing_names:
            normalized.append(CookieRecord(name="bili_jct", value=self.bili_jct))
        if self.dedeuserid and "DedeUserID" not in existing_names:
            normalized.append(CookieRecord(name="DedeUserID", value=self.dedeuserid))
        object.__setattr__(self, "cookies", _dedupe_records(normalized))

    def __repr__(self) -> str:
        return (
            f"Credential(fingerprint={self.fingerprint[:12]!r}, "
            f"can_renew={self.can_renew}, dedeuserid={self.dedeuserid!r})"
        )

    @property
    def fingerprint(self) -> str:
        """One-way SHA-256 session identifier binding renewal state to this credential."""
        return hashlib.sha256(self.sessdata.encode("utf-8")).hexdigest()

    @property
    def can_renew(self) -> bool:
        """Whether this credential carries the CSRF token required for automatic renewal."""
        return bool(self.sessdata and self.bili_jct)

    def cookie_value(self, name: str) -> Optional[str]:
        for record in self.cookies:
            if record.name == name and record.value:
                return record.value
        return None

    def to_cookie_jar(
        self, jar: Optional[http.cookiejar.CookieJar] = None
    ) -> http.cookiejar.CookieJar:
        """Populate a domain-scoped CookieJar (used by both httpx and yt-dlp bridge)."""
        target = http.cookiejar.CookieJar() if jar is None else jar
        for record in self.cookies:
            domain_dot = record.domain.startswith(".")
            cookie = http.cookiejar.Cookie(
                version=0,
                name=record.name,
                value=record.value,
                port=None,
                port_specified=False,
                domain=record.domain,
                domain_specified=True,
                domain_initial_dot=domain_dot,
                path=record.path,
                path_specified=True,
                secure=record.secure,
                expires=record.expires if record.expires > 0 else None,
                discard=record.expires <= 0,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
            target.set_cookie(cookie)
        return target

    def to_httpx_cookies(self) -> httpx.Cookies:
        """Build domain-scoped httpx.Cookies for authenticated Bilibili requests."""
        return httpx.Cookies(self.to_cookie_jar())

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessdata": self.sessdata,
            "bili_jct": self.bili_jct,
            "dedeuserid": self.dedeuserid,
            "cookies": [item.to_dict() for item in self.cookies],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Credential:
        sessdata = raw.get("sessdata")
        bili_jct = raw.get("bili_jct")
        dedeuserid = raw.get("dedeuserid")
        cookies_raw = raw.get("cookies", [])
        if not isinstance(sessdata, str) or not sessdata:
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "会话文件缺少 SESSDATA")
        if bili_jct is not None and not isinstance(bili_jct, str):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "会话文件 bili_jct 格式无效")
        if dedeuserid is not None and not isinstance(dedeuserid, str):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "会话文件 dedeuserid 格式无效")
        if not isinstance(cookies_raw, list):
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "会话文件 cookies 格式无效")
        records: list[CookieRecord] = []
        for entry in cookies_raw:
            if not isinstance(entry, dict):
                raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "会话文件 Cookie 条目无效")
            records.append(CookieRecord.from_dict(entry))
        return cls(
            sessdata=sessdata,
            bili_jct=bili_jct or None,
            dedeuserid=dedeuserid or None,
            cookies=tuple(records),
        )

    @classmethod
    def from_cookie_jar(cls, jar: http.cookiejar.CookieJar | httpx.Cookies) -> Credential:
        """Extract strictly Bilibili-domain cookies from a CookieJar or httpx.Cookies."""
        underlying = jar.jar if isinstance(jar, httpx.Cookies) else jar
        records: list[CookieRecord] = []
        for cookie in underlying:
            if not is_bili_domain(cookie.domain):
                continue
            if not cookie.name or cookie.value is None:
                continue
            records.append(
                CookieRecord(
                    name=cookie.name,
                    value=cookie.value,
                    domain=cookie.domain,
                    path=cookie.path or "/",
                    secure=bool(cookie.secure),
                    expires=int(cookie.expires or 0),
                )
            )
        return cls._from_records(records)

    @classmethod
    def from_cookies(cls, cookies: Mapping[str, str]) -> Credential:
        """Programmatic SDK constructor from a plain name→value mapping."""
        records = [
            CookieRecord(name=name, value=value)
            for name, value in cookies.items()
            if name and value
        ]
        return cls._from_records(records)

    @classmethod
    def from_netscape(cls, path: Path) -> Credential:
        """Programmatic SDK helper to read Bilibili-only cookies from a Netscape file.

        Strictly checks the Netscape domain column (column 0) rather than
        substring-matching the whole line, preventing other-site cookie leakage.
        """
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            raise AuthError(
                ErrorCode.AUTH_STORE_IO, f"无法读取 Netscape Cookie 文件: {exc}"
            ) from exc

        records: list[CookieRecord] = []
        for raw_line in lines:
            line = raw_line.removeprefix("#HttpOnly_")
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) < 7:
                continue
            domain, _flag, cookie_path, secure_flag, expires_raw, name, value = fields[:7]
            if not is_bili_domain(domain) or not name or not value:
                continue
            try:
                expires = max(0, int(expires_raw))
            except ValueError:
                expires = 0
            records.append(
                CookieRecord(
                    name=name,
                    value=value,
                    domain=domain,
                    path=cookie_path or "/",
                    secure=secure_flag.upper() == "TRUE",
                    expires=expires,
                )
            )
        return cls._from_records(records)

    @classmethod
    def _from_records(cls, records: list[CookieRecord]) -> Credential:
        deduped = _dedupe_records(records)
        values = {item.name: item.value for item in deduped if item.value}
        sessdata = values.get("SESSDATA")
        if not sessdata:
            raise AuthError(ErrorCode.AUTH_INVALID_CREDENTIAL, "未在 B 站 Cookie 中找到 SESSDATA")
        return cls(
            sessdata=sessdata,
            bili_jct=values.get("bili_jct"),
            dedeuserid=values.get("DedeUserID"),
            cookies=deduped,
        )
