"""Global pytest fixtures: isolate tests from real host user directories and proxies."""

from __future__ import annotations

import sys
from pathlib import Path

import platformdirs
import pytest

_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
)


@pytest.fixture(autouse=True)
def isolate_host_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Prevent unit tests from reading or writing real host config/session/proxy state."""
    host_root = tmp_path / "_isolated_host"
    appdata = host_root / "appdata"
    local_appdata = host_root / "localappdata"
    xdg_config = host_root / "xdg_config"
    xdg_state = host_root / "xdg_state"
    xdg_download = host_root / "downloads"
    videos = host_root / "videos"
    music = host_root / "music"
    documents = host_root / "documents"

    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    monkeypatch.setenv("XDG_DOWNLOAD_DIR", str(xdg_download))
    if sys.platform != "win32":
        monkeypatch.setenv("HOME", str(host_root))

    for var in _PROXY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    # platformdirs calls Win32 Known Folders directly on Windows, bypassing env vars.
    monkeypatch.setattr(
        platformdirs,
        "user_config_dir",
        lambda appname=None, *_a, **_kw: str(appdata / appname if appname else appdata),
    )
    monkeypatch.setattr(
        platformdirs,
        "user_state_dir",
        lambda appname=None, *_a, **_kw: str(local_appdata / appname if appname else local_appdata),
    )
    monkeypatch.setattr(platformdirs, "user_videos_dir", lambda *_a, **_kw: str(videos))
    monkeypatch.setattr(platformdirs, "user_music_dir", lambda *_a, **_kw: str(music))
    monkeypatch.setattr(platformdirs, "user_documents_dir", lambda *_a, **_kw: str(documents))
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda *_a, **_kw: str(xdg_download))
