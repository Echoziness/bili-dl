"""End-to-end ASGI tests for the thin Starlette Web UI, SSE stream, and CLI entrypoint."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from click.testing import CliRunner
from starlette.testclient import TestClient

from bili_dl.auth.qr import QrSession
from bili_dl.auth.service import AuthStatus, LoginResult, LogoutResult
from bili_dl.cli.app import cli
from bili_dl.client import VideoInspection
from bili_dl.content.digest import VideoDigest
from bili_dl.content.search import SearchResult, VideoItem
from bili_dl.content.subtitles import SubtitleTrack
from bili_dl.core.config import AppConfig, PathsConfig
from bili_dl.core.events import CancelToken, EventSink, ProgressEvent, StageEvent
from bili_dl.core.models import (
    Artifact,
    ArtifactKind,
    BatchResult,
    DigestRequest,
    ScopeKind,
    SearchSort,
    SearchType,
    TaskResult,
    TaskStatus,
)
from bili_dl.targets.query import GLOBAL_SCOPE, QueryScope
from bili_dl.targets.resolver import PageMeta, VideoMeta, VideoStats, parse_batch_text
from bili_dl.web.app import create_app
from bili_dl.web.runtime import render_qr_svg_data_uri
from bili_dl.web.security import MAX_JSON_BODY_BYTES, SecurityManager


class _FakeClient:
    def __init__(
        self,
        *,
        out_dir: Path,
        block_event: Optional[threading.Event] = None,
        qr_gate: Optional[threading.Event] = None,
    ) -> None:
        self.out_dir = out_dir
        self.block_event = block_event
        self.qr_gate = qr_gate
        self.build_digest_calls = 0
        self.saved_digest_calls = 0
        self.saved_search_calls = 0
        self.run_targets: list[str] = []
        self.run_requests: list[Any] = []

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        return

    def close(self) -> None:
        return None

    def auth_status(self) -> AuthStatus:
        return AuthStatus(
            logged_in=True, online_verified=True, uname="tester", auto_renewal_enabled=True
        )

    def logout(self) -> LogoutResult:
        return LogoutResult(had_session=True, remote_revoked=True)

    def login_qr(
        self, *, on_session: Any, on_scanned: Any = None, cancel: Optional[CancelToken] = None
    ) -> LoginResult:
        sess = QrSession(
            url="https://passport.bilibili.com/h5-app/passport/login/scan?qrcode_key=abc",
            key="abc",
        )
        on_session(sess)
        if self.qr_gate is not None:
            self.qr_gate.wait(timeout=2.0)
        if cancel is not None:
            cancel.raise_if_cancelled("登录已取消")
        if on_scanned is not None:
            on_scanned()
        return LoginResult(uname="qr_user", auto_renewal_enabled=True)

    def resolve_video(self, target: str, *, parts: Optional[str] = None) -> VideoMeta:
        p1 = PageMeta(part=1, cid=101, title="P1", duration_seconds=241)
        p2 = PageMeta(part=2, cid=102, title="P2", duration_seconds=120)
        return VideoMeta(
            aid=12345,
            bvid="BV1ra411d7xU",
            title="Test Video",
            owner_name="UP",
            pages=(p1, p2),
            selected_parts=(p1,),
            cover_url="https://i0.hdslb.com/bfs/archive/test.jpg",
            duration_seconds=241,
            stats=VideoStats(view=1000, like=100),
        )

    def list_subtitles(
        self, target: str, *, parts: Optional[str] = None
    ) -> list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]:
        p1 = PageMeta(part=1, cid=101, title="P1", duration_seconds=241)
        return [(p1, (SubtitleTrack(lan="ai-zh", lan_doc="中文", url="https://sub", is_ai=True),))]

    def inspect_video(
        self, target: str, *, parts: Optional[str] = None, probe_subtitles: bool = True
    ) -> VideoInspection:
        meta = self.resolve_video(target, parts=parts)
        subs = (
            tuple(self.list_subtitles(meta.canonical_url, parts=parts)) if probe_subtitles else ()
        )
        return VideoInspection(meta=meta, subtitles=subs, subtitle_probed=probe_subtitles)

    def build_digest(
        self,
        target: str,
        request: Optional[DigestRequest] = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> VideoDigest:
        self.build_digest_calls += 1
        if on_event:
            on_event(StageEvent(task_id="d1", stage="resolving", detail=target))
        return VideoDigest(
            payload={
                "schema_version": 1,
                "video": {
                    "bvid": "BV1ra411d7xU",
                    "aid": 12345,
                    "url": "https://www.bilibili.com/video/BV1ra411d7xU",
                    "title": "Test Video",
                    "owner": {"name": "UP"},
                    "parts": [{"part": 1, "cid": 101, "title": "P1"}],
                },
                "subtitles": {
                    "status": "ok",
                    "tracks": [{"part": 1, "lan": "ai-zh", "is_ai": True, "lines": ["00:01 hi"]}],
                },
                "comments": {
                    "status": "ok",
                    "depth": "standard",
                    "sort": "hot",
                    "fetched": 1,
                    "items": [],
                },
            }
        )

    def save_digest(
        self,
        digest: VideoDigest,
        request: Optional[DigestRequest] = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        self.saved_digest_calls += 1
        dest = self.out_dir / "Test Video [BV1ra411d7xU].md"
        dest.write_text("# Test Video\n", encoding="utf-8")
        return TaskResult(
            target=target or "BV1ra411d7xU",
            status=TaskStatus.SUCCEEDED,
            artifacts=(Artifact(ArtifactKind.DIGEST, dest),),
        )

    def download_media(
        self,
        target: str,
        request: Any = None,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        if on_event:
            on_event(StageEvent(task_id="m1", stage="downloading", detail=target))
            on_event(ProgressEvent(task_id="m1", label="video", completed=50, total=100))
        if self.block_event is not None:
            while not self.block_event.is_set():
                if cancel is not None and cancel.is_cancelled:
                    cancel.raise_if_cancelled()
                time.sleep(0.01)
        return TaskResult(
            target=target,
            status=TaskStatus.SUCCEEDED,
            artifacts=(Artifact(ArtifactKind.VIDEO, self.out_dir / "v.mp4"),),
        )

    def search(
        self,
        request: Any,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> SearchResult:
        scope = (
            QueryScope(ScopeKind.SPACE, request.scope, mid=14710405)
            if request.scope
            else GLOBAL_SCOPE
        )
        return SearchResult(
            scope=scope,
            result_kind=request.search_type or SearchType.VIDEO,
            keyword=request.keyword,
            sort=request.sort or SearchSort.DEFAULT,
            title="UP 主投稿" if request.scope else f"全站搜索：{request.keyword}",
            owner_name="UP",
            items=(VideoItem(bvid="BV1ra411d7xU", title="Test Video", duration_seconds=241),),
        )

    def save_search(
        self,
        result: SearchResult,
        request: Any = None,
        *,
        target: Optional[str] = None,
        on_event: Optional[EventSink] = None,
    ) -> TaskResult:
        self.saved_search_calls += 1
        dest = self.out_dir / "list.txt"
        dest.write_text("BV1ra411d7xU\n", encoding="utf-8")
        return TaskResult(
            target=target or result.scope.canonical_url,
            status=TaskStatus.SUCCEEDED,
            artifacts=(Artifact(ArtifactKind.MANIFEST, dest),),
        )

    def run(
        self,
        target: str,
        request: Any,
        *,
        on_event: Optional[EventSink] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TaskResult:
        self.run_targets.append(target)
        self.run_requests.append(request)
        return self.download_media(target, request, on_event=on_event, cancel=cancel)


def _make_client(
    tmp_path: Path,
    *,
    host: str = "127.0.0.1",
    password: Optional[str] = None,
    block_event: Optional[threading.Event] = None,
    qr_gate: Optional[threading.Event] = None,
) -> tuple[TestClient, Any, _FakeClient, SecurityManager]:
    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path, audio_dir=tmp_path))
    sec = SecurityManager.for_bind(host, password=password)
    fake = _FakeClient(out_dir=tmp_path, block_event=block_event, qr_gate=qr_gate)
    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        proxy="",
        security=sec,
        client_factory=lambda: fake,  # type: ignore[arg-type,return-value]
    )
    tc = TestClient(app, base_url="http://127.0.0.1")
    return tc, app, fake, sec


def _wait_idle(app: Any, timeout: float = 2.0) -> None:
    if not app.state.runtime.queue.wait_idle(timeout=timeout):
        raise AssertionError("Background task did not complete in time")


def test_parse_batch_text_shared_helper() -> None:
    assert parse_batch_text("# comment\n\n  BV1ra411d7xU  \n# skip\nav170001\n") == [
        "BV1ra411d7xU",
        "av170001",
    ]


def test_render_qr_svg_data_uri() -> None:
    uri = render_qr_svg_data_uri("https://passport.bilibili.com/test")
    assert uri.startswith("data:image/svg+xml;base64,")
    assert len(uri) > 100


def test_auth_csrf_host_static_and_csp_guards(tmp_path: Path) -> None:
    tc, _app, _fake, sec = _make_client(tmp_path)
    with tc:
        assert tc.get("/api/state").status_code == 401

        # Token exchange sets HttpOnly cookie and strips query token via 302.
        redir = tc.get(f"/?token={sec.policy.launch_token}", follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == "/"
        assert "httponly" in redir.headers["set-cookie"].lower()

        st = tc.get("/api/state")
        assert st.status_code == 200
        assert "downloading" in st.json()["stage_labels"]

        # CSRF & DNS rebinding & payload limit guards.
        assert (
            tc.post(
                "/api/tasks/cancel", json={}, headers={"Origin": "https://evil.example"}
            ).status_code
            == 403
        )
        assert tc.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
        assert (
            tc.post(
                "/api/resolve",
                content=b"x" * (MAX_JSON_BODY_BYTES + 16),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/resolve", content=b"raw", headers={"Content-Type": "text/plain"}
            ).status_code
            == 400
        )

        # Static assets served with strict CSP and zero unsafe DOM sinks.
        for path in ("/", "/static/style.css", "/static/api.js", "/static/app.js"):
            r = tc.get(path)
            assert r.status_code == 200
            assert "script-src 'self'" in r.headers["content-security-policy"]
            if path.endswith(".js") or path == "/":
                assert ".innerHTML" not in r.text
                assert ".outerHTML" not in r.text
                assert "insertAdjacentHTML" not in r.text


def test_resolve_digest_cache_list_and_unified_batch_run(tmp_path: Path) -> None:
    tc, app, fake, sec = _make_client(tmp_path)
    with tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        assert tc.get("/api/auth/status").json()["auth"]["uname"] == "tester"
        res = tc.post("/api/resolve", json={"target": "BV1ra411d7xU"})
        assert res.status_code == 200
        assert res.json()["video"]["bvid"] == "BV1ra411d7xU"
        assert res.json()["subtitles"][0]["tracks"][0]["lan"] == "ai-zh"

        # Digest preview + cached save are non-blocking and invoke build_digest only once.
        preview = tc.post("/api/digest/preview", json={"target": "BV1ra411d7xU"})
        assert preview.status_code == 200
        cache_id = preview.json()["digest_preview"]["cache_id"]
        save = tc.post("/api/digest/save", json={"cache_id": cache_id})
        assert save.status_code == 200
        assert fake.build_digest_calls == 1
        assert fake.saved_digest_calls == 1

        # Unified /api/search + /api/search/save are non-blocking.
        search_resp = tc.post(
            "/api/search",
            json={"scope": "https://space.bilibili.com/14710405/video", "max_items": 30},
        )
        assert search_resp.status_code == 200
        search_id = search_resp.json()["search"]["cache_id"]
        assert tc.post("/api/search/save", json={"cache_id": search_id}).status_code == 200
        assert fake.saved_search_calls == 1

        # /api/classify delegates to Core targets.parse_user_input (no hand-rolled JS regex).
        assert tc.post("/api/classify", json={"text": ""}).json()["kind"] == "empty"
        share_cls = tc.post(
            "/api/classify", json={"text": "【分享标题】\nhttps://b23.tv/abc123"}
        ).json()
        assert share_cls["kind"] == "video" and share_cls["target"] == "https://b23.tv/abc123"
        manifest_cls = tc.post(
            "/api/classify",
            json={"text": "# 来源: https://www.bilibili.com/list/ml123456\nBV1ra411d7xU\n"},
        ).json()
        assert manifest_cls["kind"] == "video" and manifest_cls["target"] == "BV1ra411d7xU"
        # Seam check: cleaned target from /api/classify passes directly into /api/resolve.
        assert tc.post("/api/resolve", json={"target": manifest_cls["target"]}).status_code == 200
        assert tc.post("/api/classify", json={"text": "ml123456"}).json()["kind"] == "scope"
        batch_cls = tc.post(
            "/api/classify", json={"text": "# head\nBV1ra411d7xU\nBV1Got26ZE5K\n"}
        ).json()
        assert batch_cls["kind"] == "batch" and batch_cls["count"] == 2
        assert tc.post("/api/classify", json={"text": "生成式软件工程"}).json()["kind"] == "query"
        assert (
            tc.post("/api/classify", json={"text": "https://evil.example/bad"}).json()["kind"]
            == "invalid"
        )

        # Unified /api/tasks/run queues both batch text (ignoring # comments) and single target.
        run_res = tc.post(
            "/api/tasks/run",
            json={"action": "media", "mode": "audio", "text": "# head\nBV1ra411d7xU\n"},
        )
        assert run_res.status_code == 202
        assert len(run_res.json()["tasks"]) == 1
        _wait_idle(app)
        assert fake.run_targets == ["BV1ra411d7xU"]


def test_fifo_queue_multi_submit_selective_cancel_and_qr(tmp_path: Path) -> None:
    gate = threading.Event()
    qr_gate = threading.Event()
    tc, app, _fake, sec = _make_client(tmp_path, block_event=gate, qr_gate=qr_gate)
    with tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        first = tc.post("/api/tasks/run", json={"action": "media", "target": "BV1ra411d7xU"})
        assert first.status_code == 202
        first_id = first.json()["tasks"][0]["id"]

        # Wait until the first task is actively running.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if app.state.runtime.queue.snapshot().active_count == 1:
                break
            time.sleep(0.01)

        # Submitting a second task succeeds with 202 and queues cleanly behind the first (no 409).
        second = tc.post("/api/tasks/run", json={"action": "cover", "target": "BV1Got26ZE5K"})
        assert second.status_code == 202
        second_id = second.json()["tasks"][0]["id"]

        snap = tc.get("/api/tasks").json()["queue"]
        assert [t["id"] for t in snap["running"]] == [first_id]
        assert [t["id"] for t in snap["queued"]] == [second_id]

        # Preview remains non-blocking even while the download queue is busy.
        assert tc.post("/api/digest/preview", json={"target": "BV1ra411d7xU"}).status_code == 200

        # Cancel only the queued second task while keeping the first running.
        c2 = tc.post("/api/tasks/cancel", json={"task_id": second_id}).json()
        assert c2["cancelled"] is True and c2["count"] == 1
        assert tc.get("/api/tasks").json()["queue"]["queued"] == []

        # Cancel active first task and clear history.
        assert tc.post("/api/tasks/cancel", json={}).json()["cancelled"] is True
        _wait_idle(app)
        gate.set()
        cleared = tc.post("/api/tasks/history/clear").json()["queue"]
        assert cleared["history"] == []

        # QR login transitions to ready (with SVG) then succeeded.
        assert tc.post("/api/auth/qr/start", json={}).status_code == 202
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            qr = app.state.runtime.snapshot()["qr"]
            if qr.get("status") == "ready":
                assert qr["qr_svg"].startswith("data:image/svg+xml;base64,")
                qr_gate.set()
            if qr.get("status") == "succeeded":
                assert qr["login"]["uname"] == "qr_user"
                break
            time.sleep(0.01)
        assert app.state.runtime.snapshot()["qr"]["status"] == "succeeded"

        # Logout resets QR state back to idle so stale "succeeded" banner never lingers.
        assert tc.post("/api/auth/logout", json={}).status_code == 200
        assert app.state.runtime.snapshot()["qr"]["status"] == "idle"


def test_lan_password_sandbox_and_cli_validation(tmp_path: Path) -> None:
    tc, _app, _fake, _sec = _make_client(tmp_path, host="0.0.0.0", password="lan-password")
    with tc:
        assert tc.get("/api/state").status_code == 401
        assert tc.post("/api/session", json={"password": "wrong"}).status_code == 401
        assert tc.post("/api/session", json={"password": "lan-password"}).status_code == 200
        assert tc.post("/api/shutdown", json={}).status_code == 403

        escape = tc.post(
            "/api/tasks/run",
            json={
                "action": "cover",
                "target": "BV1ra411d7xU",
                "output_dir": str(tmp_path / "other"),
            },
        )
        assert escape.status_code == 400
        assert "局域网模式已锁定" in escape.json()["error"]["message"]

    runner = CliRunner()
    assert runner.invoke(cli, ["web", "--host", "0.0.0.0", "--no-open"]).exit_code == 2
    assert runner.invoke(cli, ["web", "--port", "70000", "--no-open"]).exit_code == 2


def test_strict_short_link_validation_batch_status_and_prepare_server(tmp_path: Path) -> None:
    from bili_dl.targets import classify_input, is_short_link
    from bili_dl.web.app import prepare_web_server

    assert is_short_link("https://b23.tv/abc123") is True
    assert is_short_link("https://evil.example/?q=b23.tv") is False
    assert classify_input("https://evil.example/?q=b23.tv") == "invalid"

    assert BatchResult(items=(TaskResult("a", TaskStatus.SKIPPED),)).status is TaskStatus.SKIPPED
    assert (
        BatchResult(
            items=(TaskResult("a", TaskStatus.SUCCEEDED), TaskResult("b", TaskStatus.FAILED))
        ).status
        is TaskStatus.PARTIAL
    )
    assert (
        BatchResult(items=(TaskResult("a", TaskStatus.CANCELLED),)).status is TaskStatus.CANCELLED
    )

    tc, app, _fake, sec = _make_client(tmp_path)
    with tc:
        tc.get(f"/?token={sec.policy.launch_token}")
        assert (
            tc.post("/api/resolve", json={"target": "https://evil.example/?q=b23.tv"}).status_code
            == 400
        )
        assert (
            tc.post("/api/search", json={"scope": "https://evil.example/?q=b23.tv"}).status_code
            == 400
        )
        # Comment limit is no longer artificially capped at 5000 in Web.
        res = tc.post(
            "/api/tasks/run",
            json={"action": "comments", "target": "BV1ra411d7xU", "limit": 10000},
        )
        assert res.status_code == 202
        _wait_idle(app)

    prepared = prepare_web_server(
        config=AppConfig(paths=PathsConfig(output_dir=tmp_path, audio_dir=tmp_path)),
        config_path=tmp_path / "config.toml",
    )
    try:
        assert prepared.port > 0
        assert prepared.launch_url.startswith(f"http://127.0.0.1:{prepared.port}/?token=")
    finally:
        prepared.sock.close()


def test_event_bus_handles_closing_loop_race_without_blocking_other_subscribers() -> None:
    import asyncio

    from bili_dl.web.runtime import EventBus

    class _ClosingLoop:
        def is_closed(self) -> bool:
            return False

        def call_soon_threadsafe(self, *_args: object) -> None:
            raise RuntimeError("Event loop is closed")

    async def scenario() -> None:
        bus = EventBus()
        broken_q: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]] = asyncio.Queue()
        with bus._lock:
            bus._subs.add((_ClosingLoop(), broken_q))  # type: ignore[arg-type]
        healthy_q = bus.subscribe()

        bus.publish("task_queued", {"id": "t1"})
        await asyncio.sleep(0)
        assert healthy_q.get_nowait() == ("task_queued", {"id": "t1"})

        bus.close_all()
        await asyncio.sleep(0)
        assert healthy_q.get_nowait() is None

    asyncio.run(scenario())


def test_event_bus_slow_consumer_drops_oldest_events_without_blocking() -> None:
    import asyncio

    from bili_dl.web.runtime import _SSE_QUEUE_SIZE, EventBus

    async def scenario() -> None:
        bus = EventBus()
        slow_q = bus.subscribe()
        total = _SSE_QUEUE_SIZE + 72
        for i in range(total):
            bus.publish("sdk_event", {"seq": i})
        await asyncio.sleep(0)

        assert slow_q.qsize() == _SSE_QUEUE_SIZE
        drained: list[int] = []
        while not slow_q.empty():
            item = slow_q.get_nowait()
            assert item is not None
            drained.append(item[1]["seq"])
        assert drained == list(range(total - _SSE_QUEUE_SIZE, total))
        bus.unsubscribe(slow_q)
        assert len(bus._subs) == 0

    asyncio.run(scenario())


def test_web_api_validates_strict_booleans_and_preserves_explicit_subdir_on_text_batch(
    tmp_path: Path,
) -> None:
    tc, app, fake, sec = _make_client(tmp_path)
    with tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        # Non-boolean flag payloads like "false" must return HTTP 400 (never coerced to True).
        for endpoint, payload in (
            (
                "/api/tasks/run",
                {"action": "cover", "text": "BV1ra411d7xU\n", "flat": "false"},
            ),
            (
                "/api/tasks/run",
                {"action": "subtitle", "target": "BV1ra411d7xU", "all_tracks": "false"},
            ),
            (
                "/api/tasks/run",
                {"action": "comments", "target": "BV1ra411d7xU", "with_replies": "false"},
            ),
            ("/api/tasks/cancel", {"all": "false"}),
        ):
            bad = tc.post(endpoint, json=payload)
            assert bad.status_code == 400, f"{endpoint} {payload} -> {bad.status_code} {bad.text}"
            assert bad.json()["error"]["code"] == "usage_error"

        # Explicit subdir is preserved when text manifest has no # @dir: header.
        ok = tc.post(
            "/api/tasks/run",
            json={
                "action": "cover",
                "text": "BV1ra411d7xU\nBV1Got26ZE5K\n",
                "subdir": "手动合集",
            },
        )
        assert ok.status_code == 202
        _wait_idle(app)
        assert len(fake.run_requests) == 2
        assert all(req.subdir == "手动合集" for req in fake.run_requests)
