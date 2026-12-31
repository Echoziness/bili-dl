"""Unit tests for Credential domain privacy and SessionStore persistence/locking."""

from __future__ import annotations

import http.cookiejar
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from bili_dl.auth import (
    Credential,
    FileSessionStore,
    RenewalState,
    SessionSnapshot,
    _dpapi,
    is_bili_domain,
)
from bili_dl.core import AuthError, AuthLockError, ErrorCode, config_dir, default_session_dir


@pytest.mark.parametrize(
    ("domain", "expected"),
    [
        (".bilibili.com", True),
        ("www.bilibili.com", True),
        ("bilibili.com", True),
        ("notbilibili.com", False),
        ("evil.com", False),
    ],
)
def test_is_bili_domain_strictness(domain: str, expected: bool) -> None:
    assert is_bili_domain(domain) is expected


def test_credential_repr_redacts_secrets_and_bridges_cookiejar() -> None:
    cred = Credential(sessdata="super_secret_sess", bili_jct="super_secret_csrf", dedeuserid="42")
    text_repr = repr(cred)
    assert "super_secret_sess" not in text_repr
    assert "super_secret_csrf" not in text_repr
    assert cred.can_renew is True

    jar = cred.to_cookie_jar()
    names = {c.name: (c.domain, c.value) for c in jar}
    assert names["SESSDATA"] == (".bilibili.com", "super_secret_sess")
    assert names["bili_jct"] == (".bilibili.com", "super_secret_csrf")

    # Roundtrip from CookieJar drops non-Bilibili domains.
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


def test_credential_from_netscape_rejects_non_bilibili_domains(tmp_path: Path) -> None:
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
    raw_disk = store.session_path.read_text(encoding="utf-8")
    parsed_disk = json.loads(raw_disk)
    assert parsed_disk["schema_version"] == 2
    if _dpapi.is_available():
        assert parsed_disk["protection"] == "dpapi"
        assert "sess_a" not in raw_disk
        assert "csrf_a" not in raw_disk
        assert "rt_1" not in raw_disk
        assert "SESSDATA" not in raw_disk
    else:
        assert parsed_disk["protection"] == "posix_0600"
        if sys.platform != "win32":
            assert stat.S_IMODE(os.stat(store.directory).st_mode) == 0o700
            assert stat.S_IMODE(os.stat(store.session_path).st_mode) == 0o600
            assert stat.S_IMODE(os.stat(store.lock_path).st_mode) == 0o600

    loaded = store.load()
    assert loaded == snap
    assert loaded is not None and loaded.renewal_eligible
    assert "rt_1" not in repr(loaded.renewal)

    # Lock contention raises AuthLockError.
    store2 = FileSessionStore(tmp_path / "session")
    with store.lock(), pytest.raises(AuthLockError), store2.lock(timeout=0.05):
        pass

    # Tampered DPAPI payload raises display-safe AuthError without leaking data.
    if _dpapi.is_available():
        store.session_path.write_text(
            json.dumps({"schema_version": 2, "protection": "dpapi", "payload": "AAAA"}),
            encoding="utf-8",
        )
        with pytest.raises(AuthError) as exc_dpapi:
            store.load()
        assert exc_dpapi.value.code == ErrorCode.AUTH_STORE_IO

    # Unsupported v1 schema is rejected cleanly.
    store.session_path.write_text(
        json.dumps({"schema_version": 1, "credential": cred.to_dict()}),
        encoding="utf-8",
    )
    with pytest.raises(AuthError) as exc_v1:
        store.load()
    assert exc_v1.value.code == ErrorCode.AUTH_STORE_IO

    # Corrupt file raises display-safe AuthError without leaking contents.
    store.session_path.write_text("{corrupt_secret_xyz", encoding="utf-8")
    with pytest.raises(AuthError) as exc_info:
        store.load()
    assert exc_info.value.code == ErrorCode.AUTH_STORE_IO
    assert "corrupt_secret_xyz" not in exc_info.value.message

    store.clear()
    assert store.load() is None


def test_file_session_store_posix_envelope_and_session_dir_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert default_session_dir() != config_dir()

    monkeypatch.setattr(_dpapi, "is_available", lambda: False)
    store = FileSessionStore(tmp_path / "posix_session")
    cred = Credential(sessdata="sess_posix", bili_jct="csrf_posix")
    snap = SessionSnapshot(credential=cred)
    with store.lock():
        store.save(snap)

    envelope = json.loads(store.session_path.read_text(encoding="utf-8"))
    assert envelope["schema_version"] == 2
    assert envelope["protection"] == "posix_0600"
    assert store.load() == snap


def test_file_session_store_lock_separates_io_errors_and_body_exceptions(tmp_path: Path) -> None:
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

    with store.lock(timeout=0.05):
        pass


def test_file_session_store_rejects_non_utf8_bytes_as_auth_error(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "bad_utf8_session")
    store.directory.mkdir(parents=True)
    store.session_path.write_bytes(b"\xff\xfe\x80\x81not-utf8-session")

    with pytest.raises(AuthError) as exc_info:
        store.load()
    assert exc_info.value.code == ErrorCode.AUTH_STORE_IO
