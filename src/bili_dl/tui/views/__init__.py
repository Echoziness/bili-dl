"""Five primary workspace tab views for bili-dl Textual TUI."""

from __future__ import annotations

from .account import AccountView
from .batch import BatchView
from .comments import CommentsView
from .download import DownloadView
from .settings import SettingsView

__all__ = [
    "AccountView",
    "BatchView",
    "CommentsView",
    "DownloadView",
    "SettingsView",
]
