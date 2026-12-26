"""Zero-dependency Windows DPAPI wrapper for current-user session encryption.

Uses stdlib ``ctypes`` against ``crypt32.dll`` (``CryptProtectData`` /
``CryptUnprotectData``) with ``CRYPTPROTECT_UI_FORBIDDEN`` so CLI, TUI, Web,
and headless/AI-agent callers never trigger interactive OS dialogs.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

from ..core.errors import AuthError, ErrorCode

_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_ENTROPY = b"bili-dl:session:v2"
_DESCRIPTION = "bili-dl session"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _load_win32_apis() -> tuple[Any, Any]:
    windll = getattr(ctypes, "windll", None)
    if sys.platform != "win32" or windll is None:
        raise AuthError(
            ErrorCode.AUTH_STORE_IO,
            "当前系统不支持 Windows DPAPI 会话加解密",
        )
    crypt32 = windll.crypt32
    kernel32 = windll.kernel32

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int

    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def is_available() -> bool:
    """Return True on Windows hosts where DPAPI is natively available."""
    return sys.platform == "win32" and getattr(ctypes, "windll", None) is not None


def protect(plaintext: bytes) -> bytes:
    """Encrypt *plaintext* bound to the current Windows login user via DPAPI."""
    crypt32, kernel32 = _load_win32_apis()
    in_blob, _in_buf = _make_blob(plaintext)
    entropy_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        _DESCRIPTION,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise AuthError(ErrorCode.AUTH_STORE_IO, "Windows DPAPI 加密本地会话失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def unprotect(ciphertext: bytes) -> bytes:
    """Decrypt a Windows DPAPI blob produced by :func:`protect` for the current user."""
    crypt32, kernel32 = _load_win32_apis()
    in_blob, _in_buf = _make_blob(ciphertext)
    entropy_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise AuthError(
            ErrorCode.AUTH_STORE_IO,
            "无法解密本地会话文件（可能来自其他 Windows 用户或已损坏），请重新登录",
        )
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)
