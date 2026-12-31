"""Unit tests for QR login protocol, RSA correspond_path, and AuthService transactions."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from bili_dl.auth import (
    AuthService,
    Credential,
    MemorySessionStore,
    RenewalState,
    SessionSnapshot,
    correspond_path,
    poll_qr_login,
    start_qr_login,
)
from bili_dl.core import (
    AuthError,
    AuthLockError,
    BiliHttpClient,
    CancelledError,
    CancelToken,
    NotLoggedInError,
    QrExpiredError,
    QrPendingError,
    SessionExpiredError,
    UsageError,
    WarningInfo,
)


def test_qr_login_polls_through_scanned_to_success() -> None:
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
    transport = httpx.MockTransport(handler)
    session = start_qr_login(transport=transport)
    assert "<redacted>" in repr(session) and "k123" not in repr(session)
    payload = poll_qr_login(
        session,
        transport=transport,
        on_scanned=lambda: scanned_events.append(1),
        poll_interval=0.0,
    )
    assert scanned_events == [1]
    assert payload.credential.sessdata == "qr_sess"
    assert payload.credential.bili_jct == "qr_csrf"
    assert payload.refresh_token == "qr_rt"


def test_qr_login_handles_expired_pending_validation_and_cancel() -> None:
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

    exp_transport = httpx.MockTransport(expired_handler)
    exp_session = start_qr_login(transport=exp_transport)
    with pytest.raises(QrExpiredError):
        poll_qr_login(exp_session, transport=exp_transport, poll_interval=0.0)

    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        poll_qr_login(exp_session, transport=exp_transport, cancel=token, poll_interval=1.0)

    # Stateless two-phase: bounded wait_seconds distinguishes unscanned vs scanned pending
    pending_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"code": 0, "data": {"code": 86101}})
    )
    with pytest.raises(QrPendingError) as exc_unscanned:
        poll_qr_login("k123", transport=pending_transport, wait_seconds=0.0)
    assert exc_unscanned.value.scanned is False
    assert exc_unscanned.value.details == {"scanned": False}

    scanned_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"code": 0, "data": {"code": 86090}})
    )
    with pytest.raises(QrPendingError) as exc_scanned:
        poll_qr_login("k123", transport=scanned_transport, wait_seconds=0.0)
    assert exc_scanned.value.scanned is True
    assert exc_scanned.value.details == {"scanned": True}

    # Invalid qrcode_key and out-of-range wait_seconds fail fast before network
    with pytest.raises(AuthError):
        poll_qr_login("bad key!\n", transport=pending_transport, wait_seconds=0.0)
    with pytest.raises(UsageError):
        poll_qr_login("k123", transport=pending_transport, wait_seconds=-1.0)
    with pytest.raises(UsageError):
        poll_qr_login("k123", transport=pending_transport, wait_seconds=999.0)


def test_auth_service_stateless_two_phase_qr_login() -> None:
    store = MemorySessionStore()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/qrcode/generate"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "url": "https://passport.bilibili.com/scan?qrcode_key=two_phase_key",
                        "qrcode_key": "two_phase_key",
                    },
                },
            )
        if request.url.path.endswith("/qrcode/poll"):
            assert request.url.params.get("qrcode_key") == "two_phase_key"
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "SESSDATA=s2; Domain=.bilibili.com; Path=/; Secure"),
                    ("set-cookie", "bili_jct=j2; Domain=.bilibili.com; Path=/; Secure"),
                ],
                json={"code": 0, "data": {"code": 0, "refresh_token": "rt2"}},
            )
        return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "uname": "cloud_u"}})

    svc = AuthService(store, transport=httpx.MockTransport(handler))
    session = svc.start_qr_login()
    assert session.key == "two_phase_key"
    result = svc.complete_qr_login(session.key, wait_seconds=0.0)
    assert result.uname == "cloud_u" and result.auto_renewal_enabled is True
    saved = store.load()
    assert saved is not None and saved.credential.sessdata == "s2"


def test_correspond_path_produces_rsa_oaep_hex() -> None:
    hex_val = correspond_path(1700000000000)
    assert len(hex_val) == 256
    int(hex_val, 16)


def test_auth_service_qr_login_requires_online_verification_and_preserves_old_session() -> None:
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
    loaded = store.load()
    assert loaded is not None and loaded.credential.sessdata == "old_sess"


def test_auth_service_daily_renewal_transaction_and_readonly_status() -> None:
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

    active = svc.ensure_session(on_warning=warnings.append)
    assert active.sessdata == "sess_v2"
    assert any(w.code == "renewal_confirm_failed" for w in warnings)
    snap = store.load()
    assert snap is not None and snap.renewal is not None
    assert snap.renewal.refresh_token == "rt_v2"
    assert snap.renewal.pending_confirm_token == "rt_v1"

    # Read-only status reports pending confirmation without retrying or writing disk.
    status = svc.status()
    assert status.logged_in and status.uname == "alice_v2"
    assert status.pending_confirmation is True
    assert confirm_attempts == 1
    assert json.dumps(status.to_dict())

    # Next ensure_session retries pending confirmation and clears it.
    active2 = svc.ensure_session()
    assert active2.sessdata == "sess_v2"
    assert confirm_attempts == 2
    snap2 = store.load()
    assert snap2 is not None and snap2.renewal is not None
    assert snap2.renewal.pending_confirm_token is None


def test_auth_service_degrades_gracefully_on_lock_contention() -> None:
    cred = Credential(sessdata="sess_live", bili_jct="csrf_live")

    class _ContendedStore(MemorySessionStore):
        @contextlib.contextmanager
        def lock(self, timeout: float = 10.0) -> Iterator[None]:
            del timeout
            raise AuthLockError()
            yield

    store = _ContendedStore(
        SessionSnapshot(
            credential=cred,
            renewal=RenewalState(refresh_token="rt_live", session_fingerprint=cred.fingerprint),
        )
    )

    def nav_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "uname": "bob"}})
        raise AssertionError(f"Unexpected call while lock is held: {request.url.path}")

    warnings: list[WarningInfo] = []
    svc = AuthService(
        store,
        transport=httpx.MockTransport(nav_ok),
        utc_today=lambda: "2026-12-25",
    )
    active = svc.ensure_session(on_warning=warnings.append)
    assert active.sessdata == "sess_live"
    assert any(w.code == "renewal_skipped_locked" for w in warnings)


def test_auth_service_not_logged_in_expired_degrade_and_logout() -> None:
    empty_store = MemorySessionStore()
    svc_empty = AuthService(empty_store)
    with pytest.raises(NotLoggedInError):
        svc_empty.ensure_session()
    assert svc_empty.status().logged_in is False

    cred = Credential(sessdata="dead_sess", bili_jct="csrf")
    store = MemorySessionStore(SessionSnapshot(credential=cred))
    svc_dead = AuthService(
        store,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"code": -101})),
    )
    with pytest.raises(SessionExpiredError):
        svc_dead.ensure_session()

    degrade_warnings: list[WarningInfo] = []
    svc_412 = AuthService(
        store,
        transport=httpx.MockTransport(lambda req: httpx.Response(412)),
    )
    returned = svc_412.ensure_session(on_warning=degrade_warnings.append)
    assert returned.sessdata == "dead_sess"
    assert any(w.code == "nav_degraded" for w in degrade_warnings)

    # Offline / 412 remote logout still clears local state and reports a warning.
    logout_degraded = svc_412.logout()
    assert logout_degraded.had_session is True
    assert logout_degraded.remote_revoked is False
    assert any(w.code == "remote_logout_failed" for w in logout_degraded.warnings)
    assert store.load() is None


def test_auth_service_logout_revokes_remote_session_and_cleans_corrupt_store(
    tmp_path: Path,
) -> None:
    from bili_dl.auth import FileSessionStore

    revoked_requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        revoked_requests.append(
            (
                request.url.path,
                request.headers.get("cookie", ""),
                request.content.decode("utf-8"),
            )
        )
        return httpx.Response(200, json={"code": 0})

    cred = Credential(sessdata="live_sess", bili_jct="live_csrf")
    mem_store = MemorySessionStore(SessionSnapshot(credential=cred))
    svc = AuthService(mem_store, transport=httpx.MockTransport(handler))
    res = svc.logout()
    assert res.had_session is True
    assert res.remote_revoked is True
    assert res.warnings == ()
    assert mem_store.load() is None
    assert len(revoked_requests) == 1
    path, cookie_hdr, body = revoked_requests[0]
    assert path == "/login/exit/v2"
    assert "SESSDATA=live_sess" in cookie_hdr
    assert "biliCSRF=live_csrf" in body

    # Corrupt session file on disk is still removed cleanly by logout().
    corrupt_dir = tmp_path / "corrupt_logout"
    corrupt_dir.mkdir()
    file_store = FileSessionStore(corrupt_dir)
    file_store.session_path.write_text("{corrupt", encoding="utf-8")
    file_svc = AuthService(file_store, transport=httpx.MockTransport(handler))
    res_corrupt = file_svc.logout()
    assert res_corrupt.had_session is True
    assert res_corrupt.remote_revoked is False
    assert any(w.code == "remote_logout_skipped" for w in res_corrupt.warnings)
    assert not file_store.session_path.exists()


def test_refresh_session_rejects_unchanged_credential_fingerprint() -> None:
    from bili_dl.auth import refresh
    from bili_dl.core.errors import AuthError

    cred = Credential(sessdata="same_sess", bili_jct="same_csrf")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/correspond/1/"):
            return httpx.Response(200, text='<div id="1-name">csrf123</div>')
        if request.url.path == "/x/passport-login/web/cookie/refresh":
            # Server returns code=0 and new refresh_token, but omits Set-Cookie.
            return httpx.Response(200, json={"code": 0, "data": {"refresh_token": "new_rt"}})
        return httpx.Response(404)

    with (
        BiliHttpClient(
            cookies=cred.to_httpx_cookies(), transport=httpx.MockTransport(handler)
        ) as http,
        pytest.raises(AuthError) as exc_info,
    ):
        refresh.refresh_session(http, cred, "old_rt", 1700000000000)
    assert "未返回新的登录凭证" in exc_info.value.message


def test_renewal_clears_pending_confirm_on_business_rejection_but_keeps_on_network_error() -> None:
    cred = Credential(sessdata="live_sess", bili_jct="live_csrf")
    initial = SessionSnapshot(
        credential=cred,
        renewal=RenewalState(
            refresh_token="rt_new",
            session_fingerprint=cred.fingerprint,
            last_check_utc="2026-01-01",
            pending_confirm_token="rt_stale",
        ),
    )

    # 1) Transient network error keeps pending_confirm_token for next retry.
    store_net = MemorySessionStore(initial)

    def net_fail(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 1}})
        raise httpx.ConnectError("offline")

    warnings_net: list[WarningInfo] = []
    svc_net = AuthService(
        store_net, transport=httpx.MockTransport(net_fail), utc_today=lambda: "2026-01-02"
    )
    svc_net.ensure_session(on_warning=warnings_net.append)
    snap_net = store_net.load()
    assert snap_net is not None and snap_net.renewal is not None
    assert snap_net.renewal.pending_confirm_token == "rt_stale"

    # 2) Deterministic business rejection (code != 0) clears pending_confirm_token and proceeds.
    store_biz = MemorySessionStore(initial)

    def biz_reject(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 1}})
        if request.url.path == "/x/passport-login/web/confirm/refresh":
            return httpx.Response(200, json={"code": 86095, "message": "already retired"})
        if request.url.path == "/x/passport-login/web/cookie/info":
            return httpx.Response(200, json={"code": 0, "data": {"refresh": False}})
        return httpx.Response(404)

    warnings_biz: list[WarningInfo] = []
    svc_biz = AuthService(
        store_biz, transport=httpx.MockTransport(biz_reject), utc_today=lambda: "2026-01-02"
    )
    svc_biz.ensure_session(on_warning=warnings_biz.append)
    snap_biz = store_biz.load()
    assert snap_biz is not None and snap_biz.renewal is not None
    assert snap_biz.renewal.pending_confirm_token is None
    assert snap_biz.renewal.last_check_utc == "2026-01-02"
    assert any(w.code == "renewal_confirm_pending_cleared" for w in warnings_biz)


def test_qr_login_url_validation_fallback_credential_and_multi_poll_window() -> None:
    # 1) Reject untrusted/malformed confirmation URLs returned by upstream
    bad_urls = [
        "http://passport.bilibili.com/scan?qrcode_key=k1",  # plaintext HTTP
        "https://evil.example/scan?qrcode_key=k1",  # non-Bilibili host
        "https://passport.bilibili.com:8443/scan?qrcode_key=k1",  # non-443 port
        "https://passport.bilibili.com/scan?qrcode_key=wrong_key",  # mismatched key
        "https://passport.bilibili.com/scan?qrcode_key=k1\r\n",  # control chars
    ]
    for bad_url in bad_urls:
        tr = httpx.MockTransport(
            lambda _r, u=bad_url: httpx.Response(
                200, json={"code": 0, "data": {"url": u, "qrcode_key": "k1"}}
            )
        )
        with pytest.raises(AuthError):
            start_qr_login(transport=tr)

    # 2) Reject non-zero generate response or unknown poll status
    bad_gen = httpx.MockTransport(
        lambda _r: httpx.Response(200, json={"code": -400, "message": "bad req"})
    )
    with pytest.raises(AuthError):
        start_qr_login(transport=bad_gen)

    bad_poll = httpx.MockTransport(
        lambda _r: httpx.Response(
            200, json={"code": 0, "data": {"code": 99999, "message": "weird"}}
        )
    )
    with pytest.raises(AuthError):
        poll_qr_login("k1", transport=bad_poll, wait_seconds=0.0)

    # 3) Fallback credential extraction from callback URL query when Set-Cookie is absent
    url_fallback_tr = httpx.MockTransport(
        lambda _r: httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "code": 0,
                    "url": "https://passport.biligame.com/x/passport-login/web/crossDomain?SESSDATA=fb_s&bili_jct=fb_j&DedeUserID=99",
                    "refresh_token": "fb_rt",
                },
            },
        )
    )
    payload = poll_qr_login("k1", transport=url_fallback_tr, wait_seconds=0.0)
    assert payload.credential.sessdata == "fb_s"
    assert payload.credential.bili_jct == "fb_j"
    assert payload.credential.dedeuserid == "99"

    # Missing both Set-Cookie and URL SESSDATA fails cleanly
    no_cookie_tr = httpx.MockTransport(
        lambda _r: httpx.Response(200, json={"code": 0, "data": {"code": 0, "url": ""}})
    )
    with pytest.raises(AuthError):
        poll_qr_login("k1", transport=no_cookie_tr, wait_seconds=0.0)

    # 4) Multi-poll bounded wait_seconds > 0 transitions 86101 -> 86090 and fires on_scanned once
    calls = 0

    def multi_poll(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        code = 86101 if calls == 1 else 86090
        return httpx.Response(200, json={"code": 0, "data": {"code": code}})

    scanned_hits: list[int] = []
    with pytest.raises(QrPendingError) as exc_info:
        poll_qr_login(
            "k1",
            transport=httpx.MockTransport(multi_poll),
            on_scanned=lambda: scanned_hits.append(1),
            poll_interval=0.01,
            wait_seconds=0.05,
        )
    assert calls >= 2
    assert scanned_hits == [1]
    assert exc_info.value.scanned is True


def test_renewal_preserves_old_session_on_failed_verify_and_handles_edge_guards() -> None:
    # 1) Refreshed session fails nav verification -> old session stays intact on disk
    old_cred = Credential(sessdata="old_s", bili_jct="old_j")
    store = MemorySessionStore(
        SessionSnapshot(
            credential=old_cred,
            renewal=RenewalState(refresh_token="rt_1", session_fingerprint=old_cred.fingerprint),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/x/web-interface/nav":
            cookie_hdr = request.headers.get("cookie", "")
            if "new_s" in cookie_hdr:
                return httpx.Response(200, json={"code": -101, "data": {"isLogin": False}})
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "uname": "old"}})
        if path == "/x/passport-login/web/cookie/info":
            return httpx.Response(
                200, json={"code": 0, "data": {"refresh": True, "timestamp": 1700000000000}}
            )
        if path.startswith("/correspond/1/"):
            return httpx.Response(200, text='<div id="1-name">c123</div>')
        if path == "/x/passport-login/web/cookie/refresh":
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "SESSDATA=new_s; Domain=.bilibili.com; Path=/"),
                    ("set-cookie", "bili_jct=new_j; Domain=.bilibili.com; Path=/"),
                ],
                json={"code": 0, "data": {"refresh_token": "rt_2"}},
            )
        raise AssertionError(f"Unexpected path: {path}")

    warnings: list[WarningInfo] = []
    svc = AuthService(store, transport=httpx.MockTransport(handler), utc_today=lambda: "2026-12-30")
    active = svc.ensure_session(on_warning=warnings.append)
    assert active.sessdata == "old_s"
    assert any(w.code == "renewal_verify_failed" for w in warnings)
    loaded = store.load()
    assert loaded is not None and loaded.credential.sessdata == "old_s"

    # 2) Fingerprint mismatch emits warning and skips renewal without network calls
    mismatch_store = MemorySessionStore(
        SessionSnapshot(
            credential=old_cred,
            renewal=RenewalState(refresh_token="rt_1", session_fingerprint="wrong_fp"),
        )
    )
    mismatch_warnings: list[WarningInfo] = []
    svc_mm = AuthService(
        mismatch_store,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200, json={"code": 0, "data": {"isLogin": True, "uname": "ok"}}
            )
        ),
        utc_today=lambda: "2026-12-30",
    )
    svc_mm.ensure_session(on_warning=mismatch_warnings.append)
    assert any(w.code == "renewal_fingerprint_mismatch" for w in mismatch_warnings)

    # 3) Missing bili_jct (can_renew=False) emits renewal_missing_csrf warning
    no_csrf_cred = Credential(sessdata="only_s")
    no_csrf_store = MemorySessionStore(
        SessionSnapshot(
            credential=no_csrf_cred,
            renewal=RenewalState(
                refresh_token="rt_1", session_fingerprint=no_csrf_cred.fingerprint
            ),
        )
    )
    csrf_warnings: list[WarningInfo] = []
    svc_nc = AuthService(
        no_csrf_store,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200, json={"code": 0, "data": {"isLogin": True, "uname": "ok"}}
            )
        ),
        utc_today=lambda: "2026-12-30",
    )
    svc_nc.ensure_session(on_warning=csrf_warnings.append)
    assert any(w.code == "renewal_missing_csrf" for w in csrf_warnings)


def test_refresh_protocol_fault_branches_and_revoke_status_codes() -> None:
    from bili_dl.auth import refresh
    from bili_dl.core.errors import ErrorCode

    cred = Credential(sessdata="s", bili_jct="j")
    no_csrf = Credential(sessdata="s")

    # 1) check_requirement validation & fault branches
    with (
        BiliHttpClient(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"code": 0, "data": {}})
            )
        ) as http,
        pytest.raises(AuthError),
    ):
        refresh.check_requirement(http, no_csrf)

    for bad_payload in (
        {"code": -101, "message": "expired"},
        {"code": 0, "data": "not-a-dict"},
        {"code": 0, "data": {"refresh": "yes"}},
        {"code": 0, "data": {"refresh": True, "timestamp": True}},
        {"code": 0, "data": {"refresh": True}},
    ):
        with (
            BiliHttpClient(
                transport=httpx.MockTransport(lambda _r, p=bad_payload: httpx.Response(200, json=p))
            ) as http,
            pytest.raises(AuthError) as exc_info,
        ):
            refresh.check_requirement(http, cred)
        assert exc_info.value.code == ErrorCode.AUTH_RENEWAL_FAILED

    with BiliHttpClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"code": 0, "data": {"refresh": False}})
        )
    ) as http:
        req = refresh.check_requirement(http, cred)
        assert req.required is False and req.timestamp is None

    # 2) fetch_refresh_csrf missing or empty #1-name
    for html in ("<html><body>no div</body></html>", '<div id="1-name">   </div>'):
        with (
            BiliHttpClient(
                transport=httpx.MockTransport(lambda _r, h=html: httpx.Response(200, text=h))
            ) as http,
            pytest.raises(AuthError) as exc_info,
        ):
            refresh.fetch_refresh_csrf(http, 1700000000000)
        assert exc_info.value.code == ErrorCode.AUTH_RENEWAL_FAILED

    # 3) refresh_session missing csrf and non-0 / missing-token API failures
    with (
        BiliHttpClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"code": 0}))
        ) as http,
        pytest.raises(AuthError),
    ):
        refresh.refresh_session(http, no_csrf, "rt", 1700000000000)

    def bad_refresh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/correspond/1/"):
            return httpx.Response(200, text='<div id="1-name">csrf_tok</div>')
        return httpx.Response(200, json={"code": 86095, "message": "refresh rejected"})

    with (
        BiliHttpClient(
            cookies=cred.to_httpx_cookies(),
            transport=httpx.MockTransport(bad_refresh_handler),
        ) as http,
        pytest.raises(AuthError) as exc_info,
    ):
        refresh.refresh_session(http, cred, "rt", 1700000000000)
    assert exc_info.value.code == ErrorCode.AUTH_RENEWAL_FAILED

    # 4) confirm_refresh missing csrf and non-0 rejection
    with (
        BiliHttpClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"code": 0}))
        ) as http,
        pytest.raises(AuthError),
    ):
        refresh.confirm_refresh(http, no_csrf, "old_rt")

    with (
        BiliHttpClient(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"code": -400, "message": "bad"})
            )
        ) as http,
        pytest.raises(AuthError) as exc_info,
    ):
        refresh.confirm_refresh(http, cred, "old_rt")
    assert exc_info.value.code == ErrorCode.AUTH_RENEWAL_FAILED

    # 5) revoke_session missing csrf, tolerates 0/-101/2202, rejects unknown codes
    with (
        BiliHttpClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"code": 0}))
        ) as http,
        pytest.raises(AuthError) as exc_info,
    ):
        refresh.revoke_session(http, no_csrf)
    assert exc_info.value.code == ErrorCode.AUTH_INVALID_CREDENTIAL

    for ok_code in (0, -101, 2202):
        with BiliHttpClient(
            transport=httpx.MockTransport(
                lambda _r, c=ok_code: httpx.Response(200, json={"code": c})
            )
        ) as http:
            refresh.revoke_session(http, cred)

    with (
        BiliHttpClient(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"code": -500, "message": "fail"})
            )
        ) as http,
        pytest.raises(AuthError) as exc_info,
    ):
        refresh.revoke_session(http, cred)
    assert exc_info.value.code == ErrorCode.AUTH_EXPIRED
