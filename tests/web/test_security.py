"""Unit tests for bili_dl.web.security (auth, anti-CSRF, Host validation, path sandboxing)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bili_dl.core.errors import ConfigError
from bili_dl.web.security import SecurityManager, is_loopback_host


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.0.0.2", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        ("LOCALHOST", True),
        ("0.0.0.0", False),
        ("192.168.1.10", False),
        ("example.com", False),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected


def test_lan_bind_requires_password() -> None:
    with pytest.raises(ConfigError, match="访问口令"):
        SecurityManager.for_bind("0.0.0.0")

    with pytest.raises(ConfigError, match="访问口令"):
        SecurityManager.for_bind("192.168.1.5", password="   ")


def test_loopback_token_exchange_and_session_cookie() -> None:
    sec = SecurityManager.for_bind("127.0.0.1")
    assert sec.policy.loopback_only is True
    assert sec.policy.launch_token is not None
    assert sec.policy.allow_custom_paths is True
    assert sec.policy.allow_remote_shutdown is True

    assert sec.exchange_launch_token("wrong") is None
    sid = sec.exchange_launch_token(sec.policy.launch_token)
    assert sid is not None
    assert sec.is_authenticated(cookie_sid=sid) is True
    assert sec.is_authenticated(cookie_sid=None, token_header=sec.policy.launch_token) is True
    assert sec.is_authenticated(cookie_sid="fake") is False


def test_lan_password_verify_and_backoff_lockout() -> None:
    sec = SecurityManager.for_bind("0.0.0.0", password="s3cret-pass")
    assert sec.policy.loopback_only is False
    assert sec.policy.requires_password is True
    assert sec.policy.allow_custom_paths is False
    assert sec.policy.allow_remote_shutdown is False

    for _ in range(5):
        res = sec.verify_password("bad", "192.168.1.20")
        assert res.ok is False
        assert res.rate_limited is False
        assert res.message == "访问口令不正确"

    res = sec.verify_password("s3cret-pass", "192.168.1.20")
    assert res.ok is False
    assert res.rate_limited is True
    assert res.message is not None and "频繁" in res.message

    # Different client IP is unaffected and succeeds cleanly.
    res = sec.verify_password("s3cret-pass", "192.168.1.21")
    assert res.ok is True
    assert res.rate_limited is False
    assert res.message is None


def test_host_header_guards_dns_rebinding() -> None:
    sec = SecurityManager.for_bind("127.0.0.1")
    assert sec.check_host_header("127.0.0.1:8765", 8765) is True
    assert sec.check_host_header("localhost:8765", 8765) is True
    assert sec.check_host_header("[::1]:8765", 8765) is True
    assert sec.check_host_header("evil.example:8765", 8765) is False
    assert sec.check_host_header("127.0.0.1:9999", 8765) is False
    assert sec.check_host_header(None, 8765) is False


def test_csrf_headers_block_cross_origin_writes() -> None:
    sec = SecurityManager.for_bind("127.0.0.1")
    assert (
        sec.check_csrf_headers(
            host_header="127.0.0.1:8765",
            origin_header="http://127.0.0.1:8765",
            sec_fetch_site="same-origin",
        )
        is True
    )
    assert (
        sec.check_csrf_headers(
            host_header="127.0.0.1:8765",
            origin_header="https://evil.example",
            sec_fetch_site="cross-site",
        )
        is False
    )
    assert (
        sec.check_csrf_headers(
            host_header="127.0.0.1:8765",
            origin_header=None,
            sec_fetch_site="cross-site",
        )
        is False
    )


def test_output_dir_sandbox_in_lan_mode(tmp_path: Path) -> None:
    lan_sec = SecurityManager.for_bind("0.0.0.0", password="pw")
    default_dir = tmp_path / "default"
    assert lan_sec.resolve_output_dir(None, default_dir) == default_dir
    assert lan_sec.resolve_output_dir("   ", default_dir) == default_dir
    with pytest.raises(ConfigError, match="局域网模式已锁定"):
        lan_sec.resolve_output_dir(str(tmp_path / "escape"), default_dir)

    local_sec = SecurityManager.for_bind("127.0.0.1")
    custom = tmp_path / "custom"
    assert local_sec.resolve_output_dir(str(custom), default_dir) == custom.resolve()


def test_security_headers_include_csp_and_no_store() -> None:
    sec = SecurityManager.for_bind("127.0.0.1")
    api_h = sec.response_headers(is_api=True)
    assert api_h["Cache-Control"] == "no-store"
    assert api_h["Referrer-Policy"] == "no-referrer"
    assert api_h["X-Content-Type-Options"] == "nosniff"

    page_h = sec.response_headers(is_api=False)
    assert "script-src 'self'" in page_h["Content-Security-Policy"]
    assert "https://*.hdslb.com" in page_h["Content-Security-Policy"]


def test_failed_password_tracking_is_bounded() -> None:
    sec = SecurityManager.for_bind("0.0.0.0", password="secret")
    for idx in range(1200):
        res = sec.verify_password("wrong", f"192.0.2.{idx}")
        assert res.ok is False
    assert len(sec._failed) <= 1024
