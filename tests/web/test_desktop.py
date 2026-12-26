"""Unit tests for desktop shell bridge, preference persistence, and frozen FFmpeg lookup."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import pytest
from click.testing import CliRunner
from starlette.testclient import TestClient

from bili_dl.cli.app import cli
from bili_dl.core.config import AppConfig, load_config
from bili_dl.core.models import ConflictPolicy, QualityPreference
from bili_dl.media import ffmpeg as ffmpeg_mod
from bili_dl.web.app import create_app
from bili_dl.web.security import SecurityManager


class _FakeDesktopBridge:
    def __init__(self, picked: Optional[Path] = None, reveal_ok: bool = True) -> None:
        self.picked = picked
        self.reveal_ok = reveal_ok
        self.last_initial_dir: Optional[Path] = None
        self.revealed_paths: list[Path] = []
        self.closed = False

    def pick_directory(self, initial_dir: Optional[Path] = None) -> Optional[Path]:
        self.last_initial_dir = initial_dir
        return self.picked

    def reveal_path(self, path: Path) -> bool:
        self.revealed_paths.append(path)
        return self.reveal_ok

    def close_window(self) -> None:
        self.closed = True


def _make_local_client(
    tmp_path: Path,
    *,
    desktop: Optional[_FakeDesktopBridge] = None,
    host: str = "127.0.0.1",
    password: Optional[str] = None,
) -> tuple[TestClient, dict[str, str], Path]:
    cfg_path = tmp_path / "config.toml"
    sec = SecurityManager.for_bind(host, password=password)
    app = create_app(
        config=AppConfig(),
        config_path=cfg_path,
        security=sec,
        client_factory=lambda: None,  # type: ignore[arg-type, return-value]
        desktop=desktop,
    )
    client = TestClient(app, base_url=f"http://{host}")
    headers: dict[str, str] = {}
    if sec.policy.launch_token:
        headers["X-Bili-Token"] = sec.policy.launch_token
    else:
        resp = client.post("/api/session", json={"password": password})
        assert resp.status_code == 200
    return client, headers, cfg_path


def test_preferences_persist_and_reset_output_dir(tmp_path: Path) -> None:
    client, headers, cfg_path = _make_local_client(tmp_path)
    custom_dir = tmp_path / "downloads"

    resp = client.post(
        "/api/preferences",
        headers=headers,
        json={"quality": "1080p", "conflict": "rename", "output_dir": str(custom_dir)},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["saved"] is True
    assert data["custom_output_dir"] == str(custom_dir)
    assert data["defaults"] == {"quality": "1080p", "conflict": "rename"}

    reloaded = load_config(cfg_path)
    assert reloaded.download.quality == QualityPreference("1080p")
    assert reloaded.download.conflict is ConflictPolicy.RENAME
    assert reloaded.paths.output_dir == custom_dir

    # Clearing output_dir restores default directory without clobbering quality/conflict.
    resp2 = client.post("/api/preferences", headers=headers, json={"output_dir": ""})
    assert resp2.status_code == 200
    assert resp2.json()["custom_output_dir"] == ""
    reloaded2 = load_config(cfg_path)
    assert reloaded2.paths.output_dir is None
    assert reloaded2.download.quality == QualityPreference("1080p")


def test_preferences_blocked_in_lan_mode(tmp_path: Path) -> None:
    client, headers, _ = _make_local_client(tmp_path, host="0.0.0.0", password="secret")
    resp = client.post("/api/preferences", headers=headers, json={"quality": "720p"})
    assert resp.status_code == 403


def test_desktop_endpoints_require_desktop_bridge(tmp_path: Path) -> None:
    client, headers, _ = _make_local_client(tmp_path, desktop=None)
    assert client.get("/api/state", headers=headers).json()["mode"]["desktop_shell"] is False
    assert client.post("/api/desktop/pick-dir", headers=headers, json={}).status_code == 404
    assert (
        client.post(
            "/api/desktop/reveal", headers=headers, json={"path": str(tmp_path)}
        ).status_code
        == 404
    )


def test_desktop_endpoints_delegate_to_bridge_and_shutdown_closes_window(tmp_path: Path) -> None:
    picked = tmp_path / "picked"
    bridge = _FakeDesktopBridge(picked=picked, reveal_ok=True)
    client, headers, _ = _make_local_client(tmp_path, desktop=bridge)

    state = client.get("/api/state", headers=headers).json()
    assert state["mode"]["desktop_shell"] is True

    pick_resp = client.post(
        "/api/desktop/pick-dir", headers=headers, json={"initial_dir": str(tmp_path)}
    )
    assert pick_resp.status_code == 200
    assert pick_resp.json()["path"] == str(picked)
    assert bridge.last_initial_dir == tmp_path

    rev_resp = client.post("/api/desktop/reveal", headers=headers, json={"path": str(tmp_path)})
    assert rev_resp.status_code == 200
    assert bridge.revealed_paths == [tmp_path]

    bridge.reveal_ok = False
    miss_resp = client.post("/api/desktop/reveal", headers=headers, json={"path": str(tmp_path)})
    assert miss_resp.status_code == 404
    assert miss_resp.json()["error"]["code"] == "PATH_NOT_FOUND"

    shut_resp = client.post("/api/shutdown", headers=headers)
    assert shut_resp.status_code == 200
    assert bridge.closed is True


def test_find_ffmpeg_prefers_frozen_bundled_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    bundled = tmp_path / "bin" / exe_name
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"fake")

    monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    assert ffmpeg_mod.find_ffmpeg() == str(bundled)


def test_reveal_in_file_manager_win32_quoting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bili_dl.web import desktop as desktop_mod

    video_dir = tmp_path / "folder with spaces"
    video_dir.mkdir()
    video_file = video_dir / "demo [BV1ra411d7xU].mp4"
    video_file.write_bytes(b"ok")

    captured: list[tuple[object, bool]] = []

    def fake_popen(args: object, *, shell: bool = False) -> None:
        captured.append((args, shell))

    started: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(desktop_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(desktop_mod.os, "startfile", started.append, raising=False)

    assert desktop_mod.reveal_in_file_manager(video_file) is True
    assert captured == [(f'explorer.exe /select,"{video_file.resolve()}"', False)]

    assert desktop_mod.reveal_in_file_manager(video_dir) is True
    assert started == [str(video_dir.resolve())]


def test_cli_web_app_rejects_incompatible_flags() -> None:
    runner = CliRunner()
    for extra in (
        ["--host", "0.0.0.0"],
        ["--port", "8765"],
        ["--password", "abc"],
        ["--no-open"],
    ):
        result = runner.invoke(cli, ["web", "--app", *extra])
        assert result.exit_code == 2, extra
