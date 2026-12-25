"""Unit tests for bili_dl.auth (Credential, SessionStore, QR, Refresh, AuthService)."""

from __future__ import annotations

import http.cookiejar
import json
from pathlib import Path

import httpx
import pytest

from bili_dl.auth import (
    AuthService,
    Credential,
    FileSessionStore,
    MemorySessionStore,
    RenewalState,
    SessionSnapshot,
    correspond_path,
    is_bili_domain,
    poll_qr_login,
    start_qr_login,
)
from bili_dl.core import (
    AuthError,
    AuthLockError,
    CancelledError,
    CancelToken,
    ErrorCode,
    NotLoggedInError,
    QrExpiredError,
    SessionExpiredError,
    WarningInfo,
)

# ─── Credential & Domain Privacy ───────────────────────────────────────────


def test_credential_domain_strictness_repr_and_cookiejar_bridge(tmp_path: Path) -> None:
    assert is_bili_domain(".bilibili.com")
    assert is_bili_domain("www.bilibili.com")
    assert is_bili_domain("bilibili.com")
    assert not is_bili_domain("notbilibili.com")
    assert not is_bili_domain("evil.com")

    cred = Credential(sessdata="super_secret_sess", bili_jct="super_secret_csrf", dedeuserid="42")
    text_repr = repr(cred)
    assert "super_secret_sess" not in text_repr
    assert "super_secret_csrf" not in text_repr
    assert cred.can_renew is True

    # CookieJar bridge (used by httpx and yt-dlp in-process)
    jar = cred.to_cookie_jar()
    names = {c.name: (c.domain, c.value) for c in jar}
    assert names["SESSDATA"] == (".bilibili.com", "super_secret_sess")
    assert names["bili_jct"] == (".bilibili.com", "super_secret_csrf")

    # Roundtrip from CookieJar drops non-Bilibili domains
    jar.set_cookie(
        http.cookiejar.Cookie(
            0,
            "evil_token",
            "leak",
            None,
            False,
            ".evil.com",
            True,
            True,
            "/",
            True,
            True,
            None,
            True,
            None,
            None,
            {},
        )
    )
    extracted = Credential.from_cookie_jar(jar)
    assert extracted.cookie_value("evil_token") is None
    assert extracted.sessdata == "super_secret_sess"

    # Programmatic Netscape helper rejects non-Bilibili lines even when value mentions "bilibili"
    netscape = tmp_path / "export.txt"
    netscape.write_text(
        "# Netscape HTTP Cookie File\n"
        ".evil.com\tTRUE\t/bilibili\tFALSE\t0\tOTHER\tbilibili_trap\n"
        "notbilibili.com\tFALSE\t/\tFALSE\t0\tSESSDATA\tfake\n"
        "#HttpOnly_.bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\treal_sess\n"
        "www.bilibili.com\tFALSE\t/\tFALSE\t0\tbili_jct\treal_csrf\n",
        encoding="utf-8",
    )
    parsed = Credential.from_netscape(netscape)
    assert parsed.sessdata == "real_sess"
    assert parsed.bili_jct == "real_csrf"
    assert parsed.cookie_value("OTHER") is None


# ─── SessionStore (File & Memory) ──────────────────────────────────────────


def test_file_session_store_roundtrip_corruption_and_locking(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "session")
    assert store.load() is None

    cred = Credential(sessdata="sess_a", bili_jct="csrf_a", dedeuserid="100")
    snap = SessionSnapshot(
        credential=cred,
        renewal=RenewalState(refresh_token="rt_1", session_fingerprint=cred.fingerprint),
    )
    with store.lock():
        store.save(snap)

    assert store.session_path.is_file()
    loaded = store.load()
    assert loaded == snap
    assert loaded is not None and loaded.renewal_eligible
    assert "rt_1" not in repr(loaded.renewal)

    # Lock contention raises AuthLockError
    store2 = FileSessionStore(tmp_path / "session")
    with store.lock(), pytest.raises(AuthLockError), store2.lock(timeout=0.05):
        pass

    # Corrupt file raises display-safe AuthError without leaking contents
    store.session_path.write_text("{corrupt_secret_xyz", encoding="utf-8")
    with pytest.raises(AuthError) as exc_info:
        store.load()
    assert exc_info.value.code == ErrorCode.AUTH_STORE_IO
    assert "corrupt_secret_xyz" not in exc_info.value.message

    store.clear()
    assert store.load() is None


def test_file_session_store_lock_separates_io_errors_and_body_exceptions(tmp_path: Path) -> None:
    # Directory creation / lock-file OSError must report AUTH_STORE_IO, not AUTH_LOCKED.
    blocking_file = tmp_path / "not_a_dir"
    blocking_file.write_text("occupied", encoding="utf-8")
    broken_store = FileSessionStore(blocking_file)
    with pytest.raises(AuthError) as exc_info, broken_store.lock():
        pass
    assert not isinstance(exc_info.value, AuthLockError)
    assert exc_info.value.code == ErrorCode.AUTH_STORE_IO

    # OSError raised inside the critical section must propagate untouched and still release lock.
    store = FileSessionStore(tmp_path / "valid_session")
    with pytest.raises(PermissionError, match="inner io boom"), store.lock():
        raise PermissionError("inner io boom")

    # Lock must be released cleanly so another acquisition succeeds immediately.
    with store.lock(timeout=0.05):
        pass


# ─── QR Protocol ───────────────────────────────────────────────────────────


def test_qr_login_protocol_states_cancel_and_validation() -> None:
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.url.path.endswith("/qrcode/generate"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "url": "https://passport.bilibili.com/h5-app/passport/login/scan?qrcode_key=k123",
                        "qrcode_key": "k123",
                    },
                },
            )
        poll_count += 1
        if poll_count == 1:
            return httpx.Response(200, json={"code": 0, "data": {"code": 86101}})
        if poll_count in {2, 3}:
            return httpx.Response(200, json={"code": 0, "data": {"code": 86090}})
        return httpx.Response(
            200,
            headers=[
                ("set-cookie", "SESSDATA=qr_sess; Domain=.bilibili.com; Path=/; Secure"),
                ("set-cookie", "bili_jct=qr_csrf; Domain=.bilibili.com; Path=/; Secure"),
            ],
            json={"code": 0, "data": {"code": 0, "refresh_token": "qr_rt"}},
        )

    scanned_events: list[int] = []
    with start_qr_login(transport=httpx.MockTransport(handler)) as session:
        payload = poll_qr_login(
            session,
            on_scanned=lambda: scanned_events.append(1),
            poll_interval=0.0,
        )
    assert scanned_events == [1]
    assert payload.credential.sessdata == "qr_sess"
    assert payload.credential.bili_jct == "qr_csrf"
    assert payload.refresh_token == "qr_rt"

    # Expired QR raises QrExpiredError
    def expired_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/qrcode/generate"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "url": "https://passport.bilibili.com/scan?qrcode_key=exp",
                        "qrcode_key": "exp",
                    },
                },
            )
        return httpx.Response(200, json={"code": 0, "data": {"code": 86038}})

    with (
        start_qr_login(transport=httpx.MockTransport(expired_handler)) as exp_session,
        pytest.raises(QrExpiredError),
    ):
        poll_qr_login(exp_session, poll_interval=0.0)

    # CancelToken aborts immediately
    token = CancelToken()
    token.cancel()
    with (
        start_qr_login(transport=httpx.MockTransport(expired_handler)) as cancel_session,
        pytest.raises(CancelledError),
    ):
        poll_qr_login(cancel_session, cancel=token, poll_interval=1.0)


def test_correspond_path_produces_rsa_oaep_hex() -> None:
    hex_val = correspond_path(1700000000000)
    assert len(hex_val) == 256
    int(hex_val, 16)


# ─── AuthService Transactions (Login, Ensure, Renewal, Status, Logout) ─────


def test_auth_service_qr_login_requires_online_verification() -> None:
    old_cred = Credential(sessdata="old_sess", bili_jct="old_csrf")
    store = MemorySessionStore(SessionSnapshot(credential=old_cred))

    def nav_fails(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/qrcode/generate"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "url": "https://passport.bilibili.com/scan?qrcode_key=k1",
                        "qrcode_key": "k1",
                    },
                },
            )
        if request.url.path.endswith("/qrcode/poll"):
            return httpx.Response(
                200,
                headers=[("set-cookie", "SESSDATA=new_sess; Domain=.bilibili.com; Path=/")],
                json={"code": 0, "data": {"code": 0, "refresh_token": "rt_new"}},
            )
        raise httpx.ConnectError("offline")

    svc = AuthService(store, transport=httpx.MockTransport(nav_fails))
    with pytest.raises(AuthError):
        svc.login_qr(on_session=lambda s: None, poll_interval=0.0)
    # Previous session must remain untouched!
    loaded = store.load()
    assert loaded is not None and loaded.credential.sessdata == "old_sess"


def test_auth_service_full_daily_renewal_transaction_and_pending_confirm_retry() -> None:
    initial_cred = Credential(sessdata="sess_v1", bili_jct="csrf_v1")
    store = MemorySessionStore(
        SessionSnapshot(
            credential=initial_cred,
            renewal=RenewalState(
                refresh_token="rt_v1",
                session_fingerprint=initial_cred.fingerprint,
            ),
        )
    )
    confirm_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal confirm_attempts
        path = request.url.path
        if path == "/x/web-interface/nav":
            cookie_hdr = request.headers.get("cookie", "")
            uname = "alice_v2" if "sess_v2" in cookie_hdr else "alice_v1"
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "uname": uname}})
        if path == "/x/passport-login/web/cookie/info":
            return httpx.Response(
                200, json={"code": 0, "data": {"refresh": True, "timestamp": 1700000000000}}
            )
        if path.startswith("/correspond/1/"):
            return httpx.Response(200, text='<html><div id="1-name">csrf_token_xyz</div></html>')
        if path == "/x/passport-login/web/cookie/refresh":
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "SESSDATA=sess_v2; Domain=.bilibili.com; Path=/"),
                    ("set-cookie", "bili_jct=csrf_v2; Domain=.bilibili.com; Path=/"),
                ],
                json={"code": 0, "data": {"refresh_token": "rt_v2"}},
            )
        if path == "/x/passport-login/web/confirm/refresh":
            confirm_attempts += 1
            if confirm_attempts == 1:
                raise httpx.ReadTimeout("confirm transient fail")
            return httpx.Response(200, json={"code": 0})
        return httpx.Response(404)

    warnings: list[WarningInfo] = []
    svc = AuthService(
        store,
        transport=httpx.MockTransport(handler),
        utc_today=lambda: "2026-12-25",
    )

    # First ensure_session refreshes session, persists new session + pending_confirm_token,
    # warns on confirm failure without losing the new session!
    active = svc.ensure_session(on_warning=warnings.append)
    assert active.sessdata == "sess_v2"
    assert any(w.code == "renewal_confirm_failed" for w in warnings)
    snap = store.load()
    assert snap is not None and snap.renewal is not None
    assert snap.renewal.refresh_token == "rt_v2"
    assert snap.renewal.pending_confirm_token == "rt_v1"

    # Read-only status reports pending confirmation without retrying it
    status = svc.status()
    assert status.logged_in and status.uname == "alice_v2"
    assert status.pending_confirmation is True
    assert confirm_attempts == 1
    assert json.dumps(status.to_dict())

    # Next ensure_session retries pending confirmation and clears it, respecting same-day throttle
    active2 = svc.ensure_session()
    assert active2.sessdata == "sess_v2"
    assert confirm_attempts == 2
    snap2 = store.load()
    assert snap2 is not None and snap2.renewal is not None
    assert snap2.renewal.pending_confirm_token is None


def test_auth_service_not_logged_in_expired_degrade_and_logout() -> None:
    empty_store = MemorySessionStore()
    svc_empty = AuthService(empty_store)
    with pytest.raises(NotLoggedInError):
        svc_empty.ensure_session()
    assert svc_empty.status().logged_in is False

    # Server says -101 -> SessionExpiredError
    cred = Credential(sessdata="dead_sess", bili_jct="csrf")
    store = MemorySessionStore(SessionSnapshot(credential=cred))
    svc_dead = AuthService(
        store,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"code": -101})),
    )
    with pytest.raises(SessionExpiredError):
        svc_dead.ensure_session()

    # Transport 412 -> degrades gracefully with warning
    degrade_warnings: list[WarningInfo] = []
    svc_412 = AuthService(
        store,
        transport=httpx.MockTransport(lambda req: httpx.Response(412)),
    )
    returned = svc_412.ensure_session(on_warning=degrade_warnings.append)
    assert returned.sessdata == "dead_sess"
    assert any(w.code == "nav_degraded" for w in degrade_warnings)

    svc_412.logout()
    assert store.load() is None
