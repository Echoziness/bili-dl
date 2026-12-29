"""Cross-platform path resolution backed by platformdirs.

Honours Windows Known Folders redirection, macOS standard directories, and
Linux XDG base/user-dirs conventions without hand-coded OS assumptions.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import platformdirs

from .errors import ErrorCode, MediaError

APP_NAME = "bili-dl"
CONFIG_FILENAME = "config.toml"
SESSION_FILENAME = "session.json"
SESSION_LOCK_FILENAME = ".session.lock"


def expand_path(raw: str | Path) -> Path:
    """Expand environment variables and ``~`` consistently across CLI, config, and TUI."""
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    return Path(os.path.expandvars(text)).expanduser()


def config_dir() -> Path:
    """Per-user config directory.

    Windows : %APPDATA%\\bili-dl
    macOS   : ~/Library/Application Support/bili-dl
    Linux   : $XDG_CONFIG_HOME/bili-dl (fallback ~/.config/bili-dl)
    """
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False, roaming=True))


def default_config_file() -> Path:
    """Default TOML configuration path."""
    return config_dir() / CONFIG_FILENAME


def default_session_dir() -> Path:
    """Default local-only directory storing session.json and its lock file.

    Kept separate from ``config_dir()`` so credentials are never synced via
    Windows Roaming profiles or accidentally committed with dotfiles.

    Windows : %LOCALAPPDATA%\\bili-dl
    macOS   : ~/Library/Application Support/bili-dl
    Linux   : $XDG_STATE_HOME/bili-dl (fallback ~/.local/state/bili-dl)
    """
    return Path(platformdirs.user_state_dir(APP_NAME, appauthor=False, roaming=False))


def default_video_dir() -> Path:
    """Default directory for video, subtitle, and cover outputs."""
    if sys.platform in {"win32", "darwin"}:
        return Path(platformdirs.user_videos_dir()) / "bili_videos"
    return Path(platformdirs.user_downloads_dir()) / "bili_videos"


def default_audio_dir() -> Path:
    """Default directory for standalone audio outputs."""
    if sys.platform in {"win32", "darwin"}:
        return Path(platformdirs.user_music_dir()) / "bili_audio"
    return Path(platformdirs.user_downloads_dir()) / "bili_audio"


def default_doc_dir() -> Path:
    """Default directory for text documents (digests, comments JSON, and batch manifests)."""
    if sys.platform in {"win32", "darwin"}:
        return Path(platformdirs.user_documents_dir()) / "bili_docs"
    docs = Path(platformdirs.user_documents_dir())
    if docs == Path.home():
        return Path(platformdirs.user_downloads_dir()) / "bili_docs"
    return docs / "bili_docs"


def ensure_dir(path: Path) -> Path:
    """Ensure *path* exists, mapping OS failures to a structured MediaError."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MediaError(
            ErrorCode.FILESYSTEM_ERROR,
            f"无法创建目录 {path}: {exc}",
        ) from exc
    return path
