"""Minimal frozen entrypoint for the Windows portable ``bili-dl.exe``."""

from __future__ import annotations

from bili_dl.web.desktop import launch_gui

if __name__ == "__main__":
    raise SystemExit(launch_gui())
