"""Thin Windows WebView2 desktop shell wrapping ``prepare_web_server()``."""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
import threading
import traceback
import webbrowser
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Protocol

from ..core.config import AppConfig, load_config
from ..core.errors import DependencyMissingError, ErrorCode, NetworkError
from ..core.paths import default_config_file, default_session_dir
from .app import PreparedWebServer, prepare_web_server
from .security import is_unc_path

_WINDOW_TITLE = "bili-dl"
_MUTEX_NAME = "Local\\bili-dl-desktop-single-instance"
_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9
_MB_OK = 0x00000000
_MB_YESNO = 0x00000004
_MB_ICONERROR = 0x00000010
_MB_ICONWARNING = 0x00000030
_MB_ICONQUESTION = 0x00000020
_IDYES = 6
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20

_DARK_BG = "#0f1115"
_LIGHT_BG = "#f6f7f9"


class DesktopBridge(Protocol):
    """Native desktop capabilities injected into ``web.app`` without coupling to pywebview."""

    def pick_directory(self, initial_dir: Optional[Path] = None) -> Optional[Path]: ...

    def reveal_path(self, path: Path) -> bool: ...

    def close_window(self) -> None: ...


class _PyWebViewBridge:
    """``DesktopBridge`` implementation backed by an active pywebview window."""

    def __init__(self, webview_mod: Any) -> None:
        self._webview = webview_mod
        self._window: Any = None

    def attach(self, window: Any) -> None:
        self._window = window

    def pick_directory(self, initial_dir: Optional[Path] = None) -> Optional[Path]:
        if self._window is None:
            return None
        folder_mode = getattr(getattr(self._webview, "FileDialog", None), "FOLDER", None)
        if folder_mode is None:
            folder_mode = self._webview.FOLDER_DIALOG
        kwargs: dict[str, Any] = {}
        if initial_dir is not None and initial_dir.exists():
            kwargs["directory"] = str(initial_dir)
        result = self._window.create_file_dialog(folder_mode, **kwargs)
        if not result:
            return None
        selected = result[0] if isinstance(result, (list, tuple)) else result
        return Path(selected) if isinstance(selected, str) and selected.strip() else None

    def reveal_path(self, path: Path) -> bool:
        return reveal_in_file_manager(path)

    def close_window(self) -> None:
        if self._window is not None:
            with contextlib.suppress(Exception):
                self._window.destroy()


def _windows_explorer_exe() -> Optional[Path]:
    system_root = os.environ.get("SYSTEMROOT") or r"C:\Windows"
    candidate = Path(system_root) / "explorer.exe"
    return candidate if candidate.is_file() else None


def reveal_in_file_manager(path: Path) -> bool:
    """Highlight *path* in the OS file manager without ever executing the target or probing UNC."""
    if is_unc_path(path):
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if is_unc_path(resolved) or not resolved.exists():
        return False
    try:
        if sys.platform == "win32":
            if resolved.is_dir():
                os.startfile(str(resolved))
            else:
                explorer = _windows_explorer_exe()
                if explorer is None:
                    return False
                # Windows explorer.exe expects /select, OUTSIDE quotes; passing a list lets
                # subprocess.list2cmdline quote the whole "/select,..." arg and fall back to Documents.
                subprocess.Popen(f'"{explorer}" /select,"{resolved}"', shell=False)
        elif sys.platform == "darwin":
            args = ["open", str(resolved)] if resolved.is_dir() else ["open", "-R", str(resolved)]
            subprocess.Popen(args, shell=False)
        else:
            target = resolved if resolved.is_dir() else resolved.parent
            subprocess.Popen(["xdg-open", str(target)], shell=False)
    except OSError:
        return False
    return True


def _load_windll(name: str) -> Any:
    if sys.platform != "win32":
        raise RuntimeError("Windows DLL loader is only available on win32")
    return ctypes.WinDLL(name, use_last_error=True)


@lru_cache(maxsize=1)
def _win_kernel32() -> Any:
    from ctypes import wintypes

    dll = _load_windll("kernel32")
    dll.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    dll.CreateMutexW.restype = wintypes.HANDLE
    dll.CloseHandle.argtypes = [wintypes.HANDLE]
    dll.CloseHandle.restype = wintypes.BOOL
    return dll


@lru_cache(maxsize=1)
def _win_user32() -> Any:
    from ctypes import wintypes

    dll = _load_windll("user32")
    dll.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    dll.FindWindowW.restype = wintypes.HWND
    dll.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    dll.ShowWindow.restype = wintypes.BOOL
    dll.SetForegroundWindow.argtypes = [wintypes.HWND]
    dll.SetForegroundWindow.restype = wintypes.BOOL
    dll.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    dll.MessageBoxW.restype = ctypes.c_int
    return dll


@lru_cache(maxsize=1)
def _win_dwmapi() -> Any:
    from ctypes import wintypes

    dll = _load_windll("dwmapi")
    dll.DwmSetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        wintypes.LPCVOID,
        wintypes.DWORD,
    ]
    dll.DwmSetWindowAttribute.restype = ctypes.c_long
    return dll


def _detect_system_dark_mode() -> bool:
    """Best-effort Windows theme check to match initial window background and avoid white flash."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
        finally:
            winreg.CloseKey(key)
    except OSError:
        return False


def _apply_win_dark_titlebar(is_dark: bool) -> None:
    """Apply Windows 11/10 immersive dark titlebar to the bili-dl window on best-effort basis."""
    if sys.platform != "win32" or not is_dark:
        return
    try:
        hwnd = _win_user32().FindWindowW(None, _WINDOW_TITLE)
        if not hwnd:
            return
        enabled = ctypes.c_int(1)
        _win_dwmapi().DwmSetWindowAttribute(
            hwnd,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(enabled),
            ctypes.sizeof(enabled),
        )
    except Exception:
        return


def _focus_existing_window() -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = _win_user32()
        hwnd = user32.FindWindowW(None, _WINDOW_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, _SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        return


def _acquire_single_instance() -> Optional[int]:
    """Acquire a per-user Windows named mutex; return None if another instance is already open."""
    if sys.platform != "win32":
        return 0
    try:
        kernel32 = _win_kernel32()
        handle = int(kernel32.CreateMutexW(None, False, _MUTEX_NAME) or 0)
        if not handle:
            return 0
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            _focus_existing_window()
            return None
        return handle
    except Exception:
        return 0


def _release_single_instance(handle: Optional[int]) -> None:
    if sys.platform != "win32" or not handle:
        return
    with contextlib.suppress(Exception):
        _win_kernel32().CloseHandle(handle)


def _message_box(title: str, text: str, *, flags: int) -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(_win_user32().MessageBoxW(None, text, title, flags))
    except Exception:
        return 0


def _confirm_close_if_busy(prepared: PreparedWebServer) -> bool:
    """Block window close unless the user confirms cancelling an active task."""
    active = prepared.app.state.runtime.snapshot().get("active_task")
    if not active:
        return True
    if sys.platform != "win32":
        return True
    answer = _message_box(
        _WINDOW_TITLE,
        "当前有任务正在进行，确定要退出并取消该任务吗？",
        flags=_MB_YESNO | _MB_ICONQUESTION,
    )
    return answer == _IDYES


def _write_crash_log(detail: str) -> Path:
    log_path = default_session_dir() / "desktop-crash.log"
    with contextlib.suppress(OSError):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(detail, encoding="utf-8")
    return log_path


def _fallback_to_browser(
    *,
    config: AppConfig,
    config_path: Optional[Path],
    session_dir: Optional[Path],
    proxy: Optional[str],
    preferred_port: Optional[int],
) -> int:
    """Offer opening the local Web UI in the default browser if WebView2 cannot start."""
    choice = _message_box(
        _WINDOW_TITLE,
        "当前系统无法初始化桌面窗口（可能缺少 Microsoft Edge WebView2 运行组件或受系统策略限制）。\n\n"
        "是否立即改用系统默认浏览器打开 bili-dl？（功能完全一致）",
        flags=_MB_YESNO | _MB_ICONWARNING,
    )
    if choice != _IDYES:
        return 1
    try:
        fresh = prepare_web_server(
            config=config,
            config_path=config_path,
            session_dir=session_dir,
            proxy=proxy,
            host="127.0.0.1",
            port=preferred_port,
            password=None,
        )
    except OSError:
        fresh = prepare_web_server(
            config=config,
            config_path=config_path,
            session_dir=session_dir,
            proxy=proxy,
            host="127.0.0.1",
            port=None,
            password=None,
        )
    webbrowser.open(fresh.launch_url)
    with contextlib.suppress(KeyboardInterrupt):
        fresh.serve()
    return 0


class _WebViewStartError(RuntimeError):
    """Raised exclusively when ``webview.start()`` fails to initialize the native GUI."""


def _webview_exception_types(webview_mod: Any) -> tuple[type[BaseException], ...]:
    errors_mod = getattr(webview_mod, "errors", None)
    exc_cls = getattr(errors_mod, "WebViewException", None)
    if isinstance(exc_cls, type) and issubclass(exc_cls, BaseException):
        return (exc_cls, RuntimeError)
    return (RuntimeError,)


def _import_webview() -> Any:
    try:
        import webview
    except ImportError as exc:
        raise DependencyMissingError(
            '桌面窗口模式需要可选依赖 pywebview。请执行 uv tool install --force "bili-dl[desktop]"（或 pip install "bili-dl[desktop]"），或改用 bili-dl web。',
        ) from exc
    return webview


def _run_webview_loop(
    webview_mod: Any,
    prepared: PreparedWebServer,
    bridge: _PyWebViewBridge,
    storage_dir: Path,
) -> None:
    is_dark = _detect_system_dark_mode()
    server_thread = threading.Thread(target=prepared.serve, daemon=True, name="bili-dl-web")
    server_thread.start()

    if not prepared.wait_until_ready(timeout=10.0):
        prepared.request_shutdown()
        server_thread.join(timeout=3.0)
        raise NetworkError(ErrorCode.NETWORK_ERROR, "本地服务启动超时，请重试。")

    window = webview_mod.create_window(
        _WINDOW_TITLE,
        prepared.launch_url,
        width=1060,
        height=760,
        min_size=(760, 560),
        background_color=_DARK_BG if is_dark else _LIGHT_BG,
    )
    bridge.attach(window)
    window.events.closing += lambda: _confirm_close_if_busy(prepared)
    window.events.closed += prepared.request_shutdown
    window.events.shown += lambda: _apply_win_dark_titlebar(is_dark)

    start_errors = _webview_exception_types(webview_mod)
    try:
        try:
            webview_mod.start(
                gui="edgechromium" if sys.platform == "win32" else None,
                private_mode=False,
                storage_path=str(storage_dir),
            )
        except start_errors as exc:
            raise _WebViewStartError(str(exc)) from exc
    finally:
        prepared.request_shutdown()
        server_thread.join(timeout=5.0)


def run_desktop(
    *,
    config: AppConfig,
    config_path: Optional[Path] = None,
    session_dir: Optional[Path] = None,
    proxy: Optional[str] = None,
    single_instance: bool = True,
) -> int:
    """Launch the native WebView2 desktop window backed by ``prepare_web_server()``."""
    webview_mod = _import_webview()
    mutex_handle: Optional[int] = 0
    if single_instance:
        mutex_handle = _acquire_single_instance()
        if mutex_handle is None:
            return 0

    try:
        bridge = _PyWebViewBridge(webview_mod)
        prepared = prepare_web_server(
            config=config,
            config_path=config_path,
            session_dir=session_dir,
            proxy=proxy,
            host="127.0.0.1",
            port=None,
            password=None,
            desktop=bridge,
        )
        storage_dir = (session_dir or default_session_dir()) / "webview2"
        with contextlib.suppress(OSError):
            storage_dir.mkdir(parents=True, exist_ok=True)

        try:
            _run_webview_loop(webview_mod, prepared, bridge, storage_dir)
        except _WebViewStartError:
            _write_crash_log(traceback.format_exc())
            return _fallback_to_browser(
                config=config,
                config_path=config_path,
                session_dir=session_dir,
                proxy=proxy,
                preferred_port=prepared.port,
            )
    finally:
        _release_single_instance(mutex_handle)
    return 0


def launch_gui() -> int:
    """Standalone frozen entrypoint for the Windows portable ``bili-dl.exe``."""
    try:
        cfg_path = default_config_file()
        cfg = load_config(cfg_path)
        return run_desktop(config=cfg, config_path=cfg_path, single_instance=True)
    except Exception:
        log_path = _write_crash_log(traceback.format_exc())
        _message_box(
            _WINDOW_TITLE,
            f"启动失败，已将诊断日志保存至：\n{log_path}\n\n请检查配置或尝试重新解压软件。",
            flags=_MB_OK | _MB_ICONERROR,
        )
        return 1
