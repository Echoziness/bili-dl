"""Unified HTTP transport backed by httpx[socks].

All Bilibili authentication and content APIs share this boundary for browser
headers, connection pooling, explicit proxy semantics (including SOCKS5/5h),
decompression, system TLS verification, and display-safe error classification.
"""

from __future__ import annotations

import http.cookiejar
import json
import ssl
import threading
import time
import urllib.parse
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Optional

import httpx

from .errors import (
    ConfigError,
    ErrorCode,
    HttpStatusError,
    InvalidReferenceError,
    NetworkError,
    RateLimitedError,
    SessionExpiredError,
)

REFERER = "https://www.bilibili.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 15.0
AUTH_TIMEOUT = 5.0
FINGER_SPI_API = "https://api.bilibili.com/x/frontend/finger/spi"
_MAX_REDIRECT_HOPS = 5
DEFAULT_REDIRECT_DOMAINS: tuple[str, ...] = ("bilibili.com", "b23.tv", "bili2233.cn")
DEFAULT_REDIRECT_STOP_DOMAINS: tuple[str, ...] = ("bilibili.com",)


def host_matches_domain(host: str, domain: str) -> bool:
    """Strictly match *host* against *domain* or any of its subdomains."""
    normalized = host.strip().lstrip(".").rstrip(".").lower()
    target = domain.strip().lstrip(".").rstrip(".").lower()
    if not normalized or not target:
        return False
    return normalized == target or normalized.endswith(f".{target}")


def is_bili_domain(domain: str) -> bool:
    """Strictly match ``bilibili.com`` or any subdomain such as ``.bilibili.com``."""
    return host_matches_domain(domain, "bilibili.com")


def default_ssl_context() -> ssl.SSLContext:
    """Use the host OS trust store via stdlib SSLContext."""
    return ssl.create_default_context()


class BiliHttpClient:
    """Reusable, display-safe HTTP client with explicit proxy and cookie isolation."""

    def __init__(
        self,
        *,
        proxy: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        cookies: Optional[http.cookiejar.CookieJar | httpx.Cookies] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.proxy = proxy
        self.timeout = timeout
        self._transport = transport
        self._headers = {"User-Agent": USER_AGENT, "Referer": REFERER}
        self._lock = threading.RLock()
        self._client = self._build_client(cookies=cookies)
        self._public_client: Optional[BiliHttpClient] = None
        self._device_cookie_lock = threading.Lock()

    def _build_client(
        self,
        *,
        cookies: Optional[http.cookiejar.CookieJar | httpx.Cookies],
    ) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "headers": dict(self._headers),
            "timeout": self.timeout,
            "follow_redirects": False,
            "trust_env": False,
        }
        if cookies is not None:
            kwargs["cookies"] = cookies
        if self._transport is not None:
            kwargs["transport"] = self._transport
        else:
            kwargs["verify"] = default_ssl_context()
            if self.proxy:
                kwargs["proxy"] = self.proxy
        try:
            return httpx.Client(**kwargs)
        except (ValueError, httpx.InvalidURL) as exc:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID, "代理地址无效，无法初始化 HTTP 客户端"
            ) from exc

    @property
    def cookies(self) -> httpx.Cookies:
        return self._client.cookies

    def ensure_device_cookies(self) -> None:
        """Lazily hydrate in-memory ``buvid3``/``buvid4``/``b_nut`` cookies via ``finger/spi``.

        Bilibili's WBI search endpoints silently return HTTP 200 + ``v_voucher`` when
        device cookies are missing. Hydration is serialized across concurrent callers,
        strictly in-memory (never mutating ``session.json``), and retries on transient
        failures instead of latching permanently.
        """
        with self._lock:
            has_b3 = bool(self._client.cookies.get("buvid3"))
            has_b4 = bool(self._client.cookies.get("buvid4"))
            has_bnut = bool(self._client.cookies.get("b_nut"))
            if has_b3 and has_b4 and has_bnut:
                return

        with self._device_cookie_lock:
            with self._lock:
                has_b3 = bool(self._client.cookies.get("buvid3"))
                has_b4 = bool(self._client.cookies.get("buvid4"))
                has_bnut = bool(self._client.cookies.get("b_nut"))
                if has_b3 and has_b4 and has_bnut:
                    return

            if not (has_b3 and has_b4):
                try:
                    payload = self.public().get_json(FINGER_SPI_API, timeout=DEFAULT_TIMEOUT)
                    data = unwrap_api_data(payload, stage="获取设备指纹")
                except RateLimitedError:
                    raise
                except (HttpStatusError, NetworkError):
                    data = {}
                b3 = data.get("b_3")
                b4 = data.get("b_4")
                with self._lock:
                    if not has_b3 and isinstance(b3, str) and b3.strip():
                        self._client.cookies.set(
                            "buvid3", b3.strip(), domain=".bilibili.com", path="/"
                        )
                    if not has_b4 and isinstance(b4, str) and b4.strip():
                        self._client.cookies.set(
                            "buvid4", b4.strip(), domain=".bilibili.com", path="/"
                        )
            if not has_bnut:
                with self._lock:
                    self._client.cookies.set(
                        "b_nut", str(int(time.time())), domain=".bilibili.com", path="/"
                    )

    def public(self) -> BiliHttpClient:
        """Return a cookie-less sibling client for share redirects and CDN fetches."""
        with self._lock:
            if self._public_client is None:
                self._public_client = BiliHttpClient(
                    proxy=self.proxy,
                    timeout=self.timeout,
                    cookies=None,
                    transport=self._transport,
                )
            return self._public_client

    def close(self) -> None:
        with self._lock:
            public_client = self._public_client
            self._public_client = None
        if public_client is not None:
            public_client.close()
        self._client.close()

    def __enter__(self) -> BiliHttpClient:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        self.close()

    def _check_status(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in {412, 429}:
            raise RateLimitedError(
                f"B 站返回 HTTP {status}（可能触发限流或风控）",
                status=status,
            )
        if status >= 400:
            raise HttpStatusError(status)
        if 300 <= status < 400:
            raise NetworkError(
                ErrorCode.BAD_RESPONSE,
                f"接口返回了未预期的重定向（HTTP {status}）",
                status=status,
            )

    @contextmanager
    def _map_httpx_errors(
        self,
        *,
        timeout_msg: str = "网络请求超时",
        generic_msg: str = "网络连接失败",
    ) -> Iterator[None]:
        try:
            yield
        except httpx.TimeoutException as exc:
            raise NetworkError(ErrorCode.NETWORK_ERROR, timeout_msg) from exc
        except httpx.ProxyError as exc:
            raise NetworkError(ErrorCode.NETWORK_ERROR, "代理连接失败，请检查代理配置") from exc
        except httpx.DecodingError as exc:
            raise NetworkError(ErrorCode.BAD_RESPONSE, "B 站响应解压失败") from exc
        except httpx.RemoteProtocolError as exc:
            raise NetworkError(ErrorCode.BAD_RESPONSE, "B 站响应协议格式异常") from exc
        except httpx.HTTPError as exc:
            raise NetworkError(ErrorCode.NETWORK_ERROR, generic_msg) from exc

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        data: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        with self._map_httpx_errors():
            response = self._client.request(
                method,
                url,
                params=params,
                data=data,
                headers=headers,
                timeout=self.timeout if timeout is None else timeout,
            )
        self._check_status(response)
        return response

    def _decode_text(self, response: httpx.Response) -> str:
        try:
            return response.content.decode("utf-8")
        except (UnicodeDecodeError, httpx.DecodingError) as exc:
            raise NetworkError(ErrorCode.BAD_RESPONSE, "B 站返回了无法解码的响应内容") from exc

    def _decode_json_dict(self, response: httpx.Response) -> dict[str, Any]:
        body = self._decode_text(response)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise NetworkError(ErrorCode.BAD_RESPONSE, "B 站返回非 JSON 内容") from exc
        if not isinstance(payload, dict):
            raise NetworkError(ErrorCode.BAD_RESPONSE, "B 站返回了异常数据结构")
        return payload

    def get_json(
        self,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        response = self._send("GET", url, params=params, headers=headers, timeout=timeout)
        return self._decode_json_dict(response)

    def post_form_json(
        self,
        url: str,
        *,
        data: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        response = self._send("POST", url, data=data, headers=headers, timeout=timeout)
        return self._decode_json_dict(response)

    def get_text(
        self,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        response = self._send("GET", url, params=params, headers=headers, timeout=timeout)
        return self._decode_text(response)

    def get_bytes(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
        max_bytes: int = 32 * 1024 * 1024,
    ) -> tuple[bytes, str]:
        """Download binary content safely up to *max_bytes* and return ``(payload, content_type)``."""
        effective_timeout = self.timeout if timeout is None else timeout
        buf = bytearray()
        with (
            self._map_httpx_errors(),
            self._client.stream("GET", url, headers=headers, timeout=effective_timeout) as response,
        ):
            self._check_status(response)
            raw_len = response.headers.get("content-length", "")
            if raw_len.isdigit() and int(raw_len) > max_bytes:
                raise NetworkError(ErrorCode.BAD_RESPONSE, "下载资源体积超过安全上限")
            content_type = response.headers.get("content-type", "")
            for chunk in response.iter_bytes():
                if not chunk:
                    continue
                if len(buf) + len(chunk) > max_bytes:
                    raise NetworkError(ErrorCode.BAD_RESPONSE, "下载资源体积超过安全上限")
                buf.extend(chunk)
        return bytes(buf), content_type

    @contextmanager
    def stream_get(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Iterator[httpx.Response]:
        """Open a streaming HTTP GET response with unified proxy/TLS/timeout settings."""
        effective_timeout = self.timeout if timeout is None else timeout
        with self._client.stream(
            "GET",
            url,
            headers=headers,
            timeout=effective_timeout,
            follow_redirects=True,
        ) as response:
            yield response

    def resolve_redirect(
        self,
        url: str,
        *,
        timeout: Optional[float] = None,
        max_hops: int = _MAX_REDIRECT_HOPS,
        allowed_domains: Sequence[str] = DEFAULT_REDIRECT_DOMAINS,
        stop_domains: Sequence[str] = DEFAULT_REDIRECT_STOP_DOMAINS,
    ) -> str:
        """Resolve a share-link redirect chain without reading large response bodies."""
        current = url
        effective_timeout = self.timeout if timeout is None else timeout
        for _ in range(max_hops):
            with self._map_httpx_errors(
                timeout_msg="短链接解析超时",
                generic_msg="短链接网络连接失败",
            ):
                with self._client.stream("HEAD", current, timeout=effective_timeout) as response:
                    status = response.status_code
                    location = response.headers.get("location")
                if status in {405, 501}:
                    with self._client.stream("GET", current, timeout=effective_timeout) as response:
                        status = response.status_code
                        location = response.headers.get("location")

            if 300 <= status < 400 and isinstance(location, str) and location:
                next_url = urllib.parse.urljoin(current, location.strip())
                try:
                    parsed = urllib.parse.urlsplit(next_url)
                    port = parsed.port
                except ValueError as exc:
                    raise NetworkError(ErrorCode.BAD_RESPONSE, "短链接重定向目标格式异常") from exc
                host = parsed.hostname or ""
                if (
                    parsed.scheme not in {"http", "https"}
                    or not host
                    or port not in {None, 80, 443}
                    or (
                        allowed_domains
                        and not any(host_matches_domain(host, d) for d in allowed_domains)
                    )
                ):
                    raise InvalidReferenceError("短链接重定向目标不受信任")
                if any(host_matches_domain(host, d) for d in stop_domains):
                    return next_url
                current = next_url
                continue
            if status in {412, 429}:
                raise RateLimitedError(f"短链接返回 HTTP {status}", status=status)
            if status >= 400:
                raise HttpStatusError(status)
            return current
        raise NetworkError(ErrorCode.BAD_RESPONSE, "短链接重定向次数过多")


def unwrap_api_data(payload: dict[str, Any], *, stage: str) -> dict[str, Any]:
    """Validate Bilibili's standard ``{code, data, message}`` JSON envelope."""
    code = payload.get("code")
    if type(code) is not int or code != 0:
        if code == -101:
            raise SessionExpiredError("登录已失效，请重新执行 bili-dl auth login")
        if code in {-352, -401}:
            raise RateLimitedError(f"请求被 B 站风控拒绝（错误码 {code}），请稍后重试")
        detail = f"错误码 {code}" if type(code) is int else "异常响应"
        raise NetworkError(ErrorCode.BAD_RESPONSE, f"{stage}失败：{detail}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise NetworkError(ErrorCode.BAD_RESPONSE, f"{stage}失败：返回数据格式异常")
    return data
