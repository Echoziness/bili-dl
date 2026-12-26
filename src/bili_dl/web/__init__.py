"""Thin local Web UI frontend for bili-dl backed by Starlette + Uvicorn."""

from __future__ import annotations

from .app import create_app, run_web

__all__ = ["create_app", "run_web"]
