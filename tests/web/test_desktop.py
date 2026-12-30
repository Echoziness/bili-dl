"""Unit tests for desktop shell bridge, preference persistence, and frozen FFmpeg lookup."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import pytest
from click.testing import CliRunner
from starlette.testclient import TestClient

from bili_dl.cli.app import cli
from bili_dl.core.config import AppConfig, PathsConfig, load_config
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
        config=AppConfig(paths=PathsConfig(output_dir=tmp_path, audio_dir=tmp_path)),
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
    assert bridge.revealed_paths == [tmp_path.resolve()]

    # Arbitrary paths outside configured output/audio dirs or recorded artifacts are rejected.
    outside = tmp_path.parent / "outside_dir"
    assert (
        client.post("/api/desktop/reveal", headers=headers, json={"path": str(outside)}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/desktop/reveal", headers=headers, json={"path": r"\\attacker.example\share\a"}
        ).status_code
        == 403
    )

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
    fake_explorer = tmp_path / "explorer.exe"
    fake_explorer.write_bytes(b"")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(desktop_mod, "_windows_explorer_exe", lambda: fake_explorer)
    monkeypatch.setattr(desktop_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(desktop_mod.os, "startfile", started.append, raising=False)

    assert desktop_mod.reveal_in_file_manager(video_file) is True
    assert captured == [(f'"{fake_explorer}" /select,"{video_file.resolve()}"', False)]

    assert desktop_mod.reveal_in_file_manager(video_dir) is True
    assert started == [str(video_dir.resolve())]

    # UNC paths must be rejected immediately without launching explorer or probing SMB.
    assert desktop_mod.reveal_in_file_manager(Path(r"\\attacker.example\share\file.mp4")) is False
    assert len(captured) == 1 and len(started) == 1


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


def test_prepared_server_request_shutdown_wakes_sse_and_cancels_tasks(tmp_path: Path) -> None:
    import asyncio

    from bili_dl.web.app import prepare_web_server

    prepared = prepare_web_server(
        config=AppConfig(),
        config_path=tmp_path / "config.toml",
        session_dir=tmp_path,
    )
    try:

        async def check() -> None:
            q = prepared.app.state.runtime.bus.subscribe()
            prepared.request_shutdown()
            item = await asyncio.wait_for(q.get(), timeout=1.0)
            assert item is None

        asyncio.run(check())
    finally:
        prepared.sock.close()


def test_desktop_webview_exception_falls_back_with_fresh_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from bili_dl.web import desktop as desktop_mod

    class FakeWebViewError(Exception):
        pass

    class FakeEvents:
        def __init__(self) -> None:
            self.closing: list[object] = []
            self.closed: list[object] = []
            self.shown: list[object] = []

    class _EventSlot:
        def __iadd__(self, _fn: object) -> _EventSlot:
            return self

    class FakeWindow:
        def __init__(self) -> None:
            self.events = SimpleNamespace(
                closing=_EventSlot(), closed=_EventSlot(), shown=_EventSlot()
            )

    fake_wv = SimpleNamespace(
        errors=SimpleNamespace(WebViewException=FakeWebViewError),
        create_window=lambda *a, **kw: FakeWindow(),
        start=lambda **kw: (_ for _ in ()).throw(FakeWebViewError("WebView2 missing")),
    )

    served_urls: list[str] = []

    def fake_browser_open(url: str) -> bool:
        served_urls.append(url)
        return True

    original_prepare = desktop_mod.prepare_web_server
    prepared_socks_open: list[bool] = []

    def tracking_prepare(*args: object, **kwargs: object) -> object:
        srv = original_prepare(*args, **kwargs)  # type: ignore[arg-type]
        if kwargs.get("desktop") is None:
            # Verify fallback creates a fresh, open socket rather than reusing the closed one.
            prepared_socks_open.append(srv.sock.fileno() != -1)
            monkeypatch.setattr(srv, "serve", lambda **_kw: srv.sock.close())
        return srv

    monkeypatch.setattr(desktop_mod, "_import_webview", lambda: fake_wv)
    monkeypatch.setattr(desktop_mod, "prepare_web_server", tracking_prepare)
    monkeypatch.setattr(desktop_mod, "_message_box", lambda *a, **kw: desktop_mod._IDYES)
    monkeypatch.setattr(desktop_mod.webbrowser, "open", fake_browser_open)

    rc = desktop_mod.run_desktop(
        config=AppConfig(),
        config_path=tmp_path / "config.toml",
        session_dir=tmp_path,
        single_instance=False,
    )
    assert rc == 0
    assert prepared_socks_open == [True]
    assert len(served_urls) == 1 and "token=" in served_urls[0]


def test_web_runtime_publishes_partial_and_auth_short_circuit_events(tmp_path: Path) -> None:
    from bili_dl.core import CoverRequest, ErrorCode, ErrorInfo, TaskResult, TaskSpec, TaskStatus
    from bili_dl.web.runtime import WebRuntime

    class DummyClient:
        def run(self, target: str, _req: object, **_kw: object) -> TaskResult:
            if target == "BV1":
                return TaskResult(
                    target,
                    TaskStatus.PARTIAL,
                    error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "音频提取失败"),
                )
            return TaskResult(
                target,
                TaskStatus.FAILED,
                error=ErrorInfo(ErrorCode.AUTH_NOT_LOGGED_IN, "请先登录"),
            )

        def close(self) -> None:
            return None

    rt = WebRuntime(lambda: DummyClient())  # type: ignore[arg-type, return-value]
    finished: list[dict[str, object]] = []

    orig_publish = rt.bus.publish

    def capture(etype: str, data: dict[str, object]) -> None:
        if etype == "task_finished":
            finished.append(data)
        orig_publish(etype, data)

    rt.bus.publish = capture  # type: ignore[method-assign]

    req = CoverRequest(output_dir=tmp_path)
    try:
        rt.submit_tasks([TaskSpec("BV1", req), TaskSpec("BV2", req), TaskSpec("BV3", req)])
        assert rt.queue.wait_idle(timeout=2.0)
        assert [item["status"] for item in finished] == ["partial", "failed", "failed"]
        assert finished[0]["error"] == {"code": "postprocess_failed", "message": "音频提取失败"}
        assert finished[1]["error"] == {"code": "auth_not_logged_in", "message": "请先登录"}
        assert finished[2]["error"] == {"code": "auth_not_logged_in", "message": "请先登录"}
    finally:
        rt.shutdown()


def test_desktop_runtime_error_falls_back_with_fresh_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from bili_dl.web import desktop as desktop_mod

    class _EventSlot:
        def __iadd__(self, _fn: object) -> _EventSlot:
            return self

    class FakeWindow:
        def __init__(self) -> None:
            self.events = SimpleNamespace(
                closing=_EventSlot(), closed=_EventSlot(), shown=_EventSlot()
            )

    fake_wv = SimpleNamespace(
        errors=SimpleNamespace(WebViewException=Exception),
        create_window=lambda *a, **kw: FakeWindow(),
        start=lambda **kw: (_ for _ in ()).throw(
            RuntimeError("Failed to resolve Python.Runtime.Loader.Initialize")
        ),
    )

    served_urls: list[str] = []
    crash_logs: list[str] = []
    original_prepare = desktop_mod.prepare_web_server

    def tracking_prepare(*args: object, **kwargs: object) -> object:
        srv = original_prepare(*args, **kwargs)  # type: ignore[arg-type]
        if kwargs.get("desktop") is None:
            monkeypatch.setattr(srv, "serve", lambda **_kw: srv.sock.close())
        return srv

    monkeypatch.setattr(desktop_mod, "_import_webview", lambda: fake_wv)
    monkeypatch.setattr(desktop_mod, "prepare_web_server", tracking_prepare)
    monkeypatch.setattr(desktop_mod, "_message_box", lambda *a, **kw: desktop_mod._IDYES)
    monkeypatch.setattr(desktop_mod.webbrowser, "open", lambda u: (served_urls.append(u), True)[1])
    monkeypatch.setattr(
        desktop_mod, "_write_crash_log", lambda text: (crash_logs.append(text), tmp_path / "l")[1]
    )

    rc = desktop_mod.run_desktop(
        config=AppConfig(),
        config_path=tmp_path / "config.toml",
        session_dir=tmp_path,
        single_instance=False,
    )
    assert rc == 0
    assert len(served_urls) == 1
    assert len(crash_logs) == 1 and "Python.Runtime.Loader.Initialize" in crash_logs[0]


def test_packaging_writes_netfx_config_and_unrelated_runtime_error_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util
    from types import SimpleNamespace

    from bili_dl.web import desktop as desktop_mod

    spec = importlib.util.spec_from_file_location(
        "build_windows_mod", Path(__file__).resolve().parents[2] / "packaging" / "build_windows.py"
    )
    assert spec is not None and spec.loader is not None
    build_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_mod)

    cfg_path = build_mod.write_netfx_config(tmp_path)
    assert cfg_path == tmp_path / "bili-dl.exe.config"
    assert '<loadFromRemoteSources enabled="true" />' in cfg_path.read_text(encoding="utf-8")

    # Pinned immutable BtbN FFmpeg tag + SHA-256 and mandatory LGPL license check.
    assert build_mod.BTBN_LGPL_TAG != "latest"
    assert "/latest/" not in build_mod.BTBN_LGPL_URL
    assert len(build_mod.BTBN_LGPL_SHA256) == 64

    bundle = tmp_path / "bundle"
    (bundle / "_internal" / "bin").mkdir(parents=True)
    (bundle / "bili-dl.exe").write_bytes(b"exe")
    build_mod.write_netfx_config(bundle)
    (bundle / "_internal" / "bin" / "ffmpeg.exe").write_bytes(b"ff")
    with pytest.raises(RuntimeError, match="LICENSE-"):
        build_mod.verify_bundle(bundle)

    # RuntimeError raised outside webview.start() (e.g. create_window bug) must NOT be
    # misclassified as a missing WebView2 runtime fallback.
    fake_wv = SimpleNamespace(
        errors=SimpleNamespace(WebViewException=Exception),
        create_window=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("unexpected bug")),
        start=lambda **_kw: None,
    )
    monkeypatch.setattr(desktop_mod, "_import_webview", lambda: fake_wv)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        desktop_mod.run_desktop(
            config=AppConfig(),
            config_path=tmp_path / "config.toml",
            session_dir=tmp_path,
            single_instance=False,
        )


def test_import_webview_missing_suggests_end_user_install_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    from bili_dl.core.errors import DependencyMissingError
    from bili_dl.web import desktop as desktop_mod

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "webview":
            raise ImportError("No module named 'webview'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(DependencyMissingError) as exc_info:
        desktop_mod._import_webview()
    msg = exc_info.value.message
    assert 'uv tool install --force "bili-dl[desktop]"' in msg
    assert 'pip install "bili-dl[desktop]"' in msg
    assert "uv sync" not in msg
