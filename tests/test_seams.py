"""Cross-layer handoff seam tests (fast, in-process, zero external network).

Unlike isolated unit tests, each test here feeds the verbatim output of one
layer directly into the next layer so format, parsing, warning, and security
boundaries can never silently drift apart.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import httpx
import pytest
from starlette.testclient import TestClient

from bili_dl import (
    AppConfig,
    BiliClient,
    CommentDepth,
    Credential,
    DigestFormat,
    MemorySessionStore,
    SessionSnapshot,
    TaskStatus,
)
from bili_dl.core.config import PathsConfig
from bili_dl.core.http import BiliHttpClient
from bili_dl.media import cdn, stream
from bili_dl.targets import read_batch_file
from bili_dl.web.app import create_app
from bili_dl.web.security import SecurityManager

BV1 = "BV1ra411d7xU"
BV2 = "BV1Got26ZE5K"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def _make_seam_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        host = request.url.host or ""

        if host == "b23.tv":
            return httpx.Response(
                302, headers={"Location": f"https://www.bilibili.com/video/{BV1}"}
            )
        if path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "isLogin": True,
                        "uname": "seam_user",
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                        },
                    },
                },
            )
        if path == "/x/web-interface/view":
            bvid = request.url.params.get("bvid", BV1)
            aid = 1001 if bvid == BV1 else 1002
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": aid,
                        "bvid": bvid,
                        "title": f"接缝视频_{bvid}",
                        "owner": {"name": "接缝UP", "mid": 77},
                        "pic": f"https://i0.hdslb.com/bfs/archive/{bvid}.jpg",
                        "duration": 120,
                        "pubdate": 1700000000,
                        "pages": [{"cid": aid * 10, "page": 1, "part": "P1", "duration": 120}],
                    },
                },
            )
        if path == "/x/player/wbi/v2":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "subtitle": {
                            "subtitles": [
                                {
                                    "lan": "zh-CN",
                                    "lan_doc": "中文",
                                    "subtitle_url": "//aisubtitle.hdslb.com/bfs/subtitle/seam.json",
                                }
                            ]
                        }
                    },
                },
            )
        if host == "aisubtitle.hdslb.com":
            return httpx.Response(
                200, json={"body": [{"from": 1.0, "to": 3.0, "content": "接缝字幕"}]}
            )
        if host == "i0.hdslb.com":
            return httpx.Response(
                200, headers={"Content-Type": "image/jpeg"}, content=b"\xff\xd8\xff\xe0seamjpg"
            )
        if path == "/x/v2/reply/wbi/main":
            return httpx.Response(200, json={"code": -352, "message": "风控拦截"})
        if path == "/x/v3/fav/resource/list":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "info": {"title": "接缝收藏夹", "media_count": 3},
                        "has_more": False,
                        "medias": [
                            {
                                "bvid": BV1,
                                "title": "有效视频1",
                                "type": 2,
                                "attr": 0,
                                "duration": 60,
                                "upper": {"name": "UP1"},
                            },
                            {
                                "bvid": "BV1dead000000",
                                "title": "已失效视频",
                                "type": 2,
                                "attr": 9,
                                "upper": {"name": "UPX"},
                            },
                            {
                                "bvid": BV2,
                                "title": "有效视频2",
                                "type": 2,
                                "attr": 0,
                                "duration": 90,
                                "upper": {"name": "UP2"},
                            },
                        ],
                    },
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _make_client(tmp_path: Path) -> BiliClient:
    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path / "out", audio_dir=tmp_path / "audio"))
    store = MemorySessionStore(
        SessionSnapshot(
            credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"),
            renewal=None,
        )
    )
    return BiliClient(
        config=cfg,
        session_store=store,
        proxy="",
        transport=_make_seam_transport(),
        page_delay=0.0,
    )


def _wait_web_idle(app: object, timeout: float = 3.0) -> None:
    runtime = app.state.runtime  # type: ignore[attr-defined]
    if not runtime.queue.wait_idle(timeout=timeout):
        raise AssertionError("WebRuntime task did not finish within timeout")


class _StubDesktop:
    def __init__(self) -> None:
        self.revealed: list[Path] = []

    def pick_directory(self, initial_dir: Optional[Path] = None) -> Optional[Path]:
        return initial_dir

    def reveal_path(self, path: Path) -> bool:
        self.revealed.append(path)
        return True


# ── Seam 1: Dirty Input -> /api/classify -> /api/resolve -> /api/tasks/run ──


@pytest.mark.parametrize(
    ("raw_input", "expected_bvid"),
    [
        (f"# 来源: https://www.bilibili.com/list/ml123456\n{BV1}\n", BV1),
        (f"【手机分享标题】\n{BV1}", BV1),
        ("【手机短链分享】\nhttps://b23.tv/abc123", BV1),
        (f"《https://www.bilibili.com/video/{BV2}》", BV2),
    ],
)
def test_seam_web_classify_to_resolve_and_run_pipeline(
    tmp_path: Path, raw_input: str, expected_bvid: str
) -> None:
    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path / "out", audio_dir=tmp_path / "audio"))
    sec = SecurityManager.for_bind("127.0.0.1")
    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        security=sec,
        client_factory=lambda: _make_client(tmp_path),
    )

    with TestClient(app, base_url="http://127.0.0.1") as tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        cls = tc.post("/api/classify", json={"text": raw_input}).json()
        assert cls["kind"] == "video" and cls["target"]

        resolved = tc.post("/api/resolve", json={"target": cls["target"]})
        assert resolved.status_code == 200, resolved.text
        resolved_url = resolved.json()["video"]["url"]
        assert expected_bvid in resolved_url

        run_resp = tc.post("/api/tasks/run", json={"action": "cover", "target": resolved_url})
        assert run_resp.status_code == 202
        _wait_web_idle(app)

    saved_covers = list((tmp_path / "out").glob(f"*{expected_bvid}*.jpg"))
    assert len(saved_covers) == 1


# ── Seam 2: search -> save_search (.txt) -> read_batch_file -> run_batch ──


def test_seam_search_export_to_batch_file_roundtrip_and_run_batch(tmp_path: Path) -> None:
    list_file = tmp_path / "fav.txt"
    cover_dir = tmp_path / "covers"
    with _make_client(tmp_path) as client:
        found = client.search(client.defaults.search(scope="ml123456", max_items=10))
        assert found.valid_count == 2 and found.invalid_count == 1

        saved = client.save_search(found, client.defaults.search(output_file=list_file))
        assert saved.status == TaskStatus.SUCCEEDED
        assert saved.artifacts[0].path == list_file

        # Round-trip the rendered manifest through read_batch_file() into run_batch().
        targets = read_batch_file(saved.artifacts[0].path)
        assert targets == [BV1, BV2]

        batch = client.run_batch(targets, client.defaults.cover(output_dir=cover_dir))
        assert batch.ok and batch.succeeded == 2
        assert len(list(cover_dir.glob("*.jpg"))) == 2


# ── Seam 3: build_digest (with warnings) -> save_digest (JSON & MD) ──


def test_seam_build_digest_warnings_propagate_without_polluting_export_schema(
    tmp_path: Path,
) -> None:
    with _make_client(tmp_path) as client:
        digest = client.build_digest(
            BV1,
            client.defaults.digest(
                comment_depth=CommentDepth.BRIEF,
                output_format=DigestFormat.JSON,
            ),
        )
        assert any(w.code == "comment_rate_limited" for w in digest.warnings)
        # Domain warnings must NOT leak into the exported JSON schema payload.
        assert "warnings" not in digest.payload

        saved = client.save_digest(
            digest,
            client.defaults.digest(output_dir=tmp_path, output_format=DigestFormat.JSON),
        )
        assert saved.status == TaskStatus.SUCCEEDED
        assert saved.warnings == digest.warnings
        exported = json.loads(saved.artifacts[0].path.read_text(encoding="utf-8"))
        assert "warnings" not in exported
        assert exported["comments"]["status"] == "rate_limited"


# ── Seam 4: WebRuntime task artifact -> /api/desktop/reveal allowlist ──


def test_seam_web_task_artifact_passes_desktop_reveal_allowlist(tmp_path: Path) -> None:
    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path / "out", audio_dir=tmp_path / "audio"))
    sec = SecurityManager.for_bind("127.0.0.1")
    desktop = _StubDesktop()
    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        security=sec,
        client_factory=lambda: _make_client(tmp_path),
        desktop=desktop,
    )

    custom_dir = tmp_path / "custom_out"
    with TestClient(app, base_url="http://127.0.0.1") as tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        resp = tc.post(
            "/api/tasks/run",
            json={"action": "cover", "target": BV1, "output_dir": str(custom_dir)},
        )
        assert resp.status_code == 202
        _wait_web_idle(app)

        produced = list(custom_dir.glob(f"*{BV1}*.jpg"))
        assert len(produced) == 1
        # Recorded artifact outside default output_dir MUST pass reveal allowlist.
        reveal_ok = tc.post("/api/desktop/reveal", json={"path": str(produced[0])})
        assert reveal_ok.status_code == 200 and reveal_ok.json()["opened"] is True
        assert desktop.revealed == [produced[0].resolve()]

        # Unrelated outside path and UNC path MUST still be blocked.
        outside = tmp_path / "secret.txt"
        outside.write_text("no", encoding="utf-8")
        assert tc.post("/api/desktop/reveal", json={"path": str(outside)}).status_code == 403
        assert (
            tc.post("/api/desktop/reveal", json={"path": r"\\evil-host\share\a.mp4"}).status_code
            == 403
        )


# ── Seam 5: rank_stream_urls -> download_stream slow failover & recovery ──


def test_seam_cdn_ranking_into_stream_slow_failover_and_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ranked = cdn.rank_stream_urls(
        "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v.m4s?os=mcdn",
        [
            "https://upos-sz-mirrorhw.bilivideo.com/v1.m4s",
            "https://upos-sz-mirrorhw.bilivideo.com/v2.m4s",
            "https://upos-sz-mirrorcos.bilivideo.com/v3.m4s",
        ],
    )
    # Interleaved distinct UPOS hosts come before PCDN.
    assert ranked[0] == "https://upos-sz-mirrorhw.bilivideo.com/v1.m4s"
    assert ranked[1] == "https://upos-sz-mirrorcos.bilivideo.com/v3.m4s"
    assert ranked[-1].startswith("https://xy27x159x98x116xy.mcdn.bilivideo.cn/")

    chunk = b"S" * (64 * 1024)
    total_size = 48 * len(chunk)  # 3 MiB
    full_payload = chunk * 48
    now = [0.0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    seen_paths: list[str] = []

    class SlowResumeStream(httpx.SyncByteStream):
        def __init__(self, start: int) -> None:
            self._start = start

        def __iter__(self):
            pos = self._start
            while pos < total_size:
                now[0] += 1.0  # 64 KiB/s (< 512 KiB/s)
                piece = full_payload[pos : pos + len(chunk)]
                pos += len(piece)
                yield piece

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(f"{request.url.host}{request.url.path}")
        if request.url.path == "/v1.m4s":
            rng = request.headers.get("range")
            if rng and rng.startswith("bytes="):
                start = int(rng.split("=", 1)[1].split("-", 1)[0])
                return httpx.Response(
                    206,
                    headers={"Content-Range": f"bytes {start}-{total_size - 1}/{total_size}"},
                    stream=SlowResumeStream(start),
                )
            return httpx.Response(
                200, headers={"Content-Length": str(total_size)}, stream=SlowResumeStream(0)
            )
        if request.url.path in {"/v2.m4s", "/v3.m4s"}:
            return httpx.Response(502)
        raise AssertionError("PCDN must never be used while healthy slow UPOS v1 can finish")

    dest = tmp_path / "seam.m4s"
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = stream.download_stream(http, ranked, dest)

    assert res.bytes_written == total_size
    assert dest.read_bytes() == full_payload
    assert seen_paths[0] == "upos-sz-mirrorhw.bilivideo.com/v1.m4s"
    assert "upos-sz-mirrorcos.bilivideo.com/v3.m4s" in seen_paths
    assert seen_paths[-1] == "upos-sz-mirrorhw.bilivideo.com/v1.m4s"


# ── Seam 6: Web FIFO queue multi-submit & bangumi rejection ──


def test_seam_web_fifo_queue_and_bangumi_rejection(tmp_path: Path) -> None:
    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path / "out", audio_dir=tmp_path / "audio"))
    sec = SecurityManager.for_bind("127.0.0.1")
    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        security=sec,
        client_factory=lambda: _make_client(tmp_path),
    )

    with TestClient(app, base_url="http://127.0.0.1") as tc:
        tc.get(f"/?token={sec.policy.launch_token}")

        # Bangumi links (both ep and ss) are cleanly rejected across classify -> resolve -> run.
        for bad in (
            "https://www.bilibili.com/bangumi/play/ep12345",
            "https://www.bilibili.com/bangumi/play/ss12345",
        ):
            assert tc.post("/api/classify", json={"text": bad}).json()["kind"] == "invalid"
            assert tc.post("/api/resolve", json={"target": bad}).status_code == 400
            assert (
                tc.post("/api/tasks/run", json={"action": "cover", "target": bad}).status_code
                == 400
            )

        # Unified batch submission queues two items into TaskQueue and saves both covers.
        resp = tc.post(
            "/api/tasks/run",
            json={"action": "cover", "text": f"{BV1}\n{BV2}\n"},
        )
        assert resp.status_code == 202
        tasks = resp.json()["tasks"]
        assert len(tasks) == 2 and tasks[0]["group_id"] == tasks[1]["group_id"]
        _wait_web_idle(app)

        history = tc.get("/api/tasks").json()["queue"]["history"]
        assert len(history) == 2
        assert all(item["status"] == "succeeded" for item in history)
        assert len(list((tmp_path / "out").glob("*.jpg"))) == 2

    # Symmetric lifecycle: calling runtime.shutdown() multiple times must be strictly idempotent.
    app.state.runtime.shutdown()
    app.state.runtime.shutdown()


# ── Seam 7: Three-bucket routing + # @dir: archive projection + Web 3-dir prefs ──


def test_seam_three_buckets_and_manifest_subdir_projection(tmp_path: Path) -> None:
    from bili_dl.targets import parse_batch_manifest, read_batch_manifest
    from bili_dl.targets.resolver import _normalize_cover_url

    # archive.biliimg.com covers from seasons_series_list must pass normalization
    assert (
        _normalize_cover_url("//archive.biliimg.com/bfs/archive/demo.jpg")
        == "https://archive.biliimg.com/bfs/archive/demo.jpg"
    )

    vdir = tmp_path / "bili_videos"
    adir = tmp_path / "bili_audio"
    ddir = tmp_path / "bili_docs"
    cfg = AppConfig(paths=PathsConfig(output_dir=vdir, audio_dir=adir, doc_dir=ddir))
    store = MemorySessionStore(
        SessionSnapshot(
            credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"),
            renewal=None,
        )
    )
    with BiliClient(
        config=cfg,
        session_store=store,
        proxy="",
        transport=_make_seam_transport(),
        page_delay=0.0,
    ) as client:
        # 1. Search manifest defaults to DOC bucket and emits # @dir: header
        found = client.search(client.defaults.search(scope="ml123456", max_items=10))
        saved_list = client.save_search(found, client.defaults.search())
        assert saved_list.status == TaskStatus.SUCCEEDED
        list_path = saved_list.artifacts[0].path
        assert list_path.parent == ddir
        manifest = read_batch_manifest(list_path)
        assert manifest.subdir == "接缝收藏夹"
        assert manifest.targets == (BV1, BV2)

        # 2. Symmetric projection: covers -> VIDEO/<subdir>, digests -> DOC/<subdir>
        cover_batch = client.run_batch(
            manifest.targets, client.defaults.cover(subdir=manifest.subdir)
        )
        assert cover_batch.ok and cover_batch.succeeded == 2
        assert len(list((vdir / "接缝收藏夹").glob("*.jpg"))) == 2

        digest_batch = client.run_batch(
            manifest.targets,
            client.defaults.digest(comment_depth=CommentDepth.NONE, subdir=manifest.subdir),
        )
        assert digest_batch.ok and digest_batch.succeeded == 2
        assert len(list((ddir / "接缝收藏夹").glob("*.md"))) == 2

    # 3. Web API: 3 independent directories in /api/preferences, CSP allows biliimg.com,
    #    default digest lands in doc_dir (NOT video output_dir), and batch text honors # @dir:
    sec = SecurityManager.for_bind("127.0.0.1")
    desktop = _StubDesktop()

    def _factory() -> BiliClient:
        return BiliClient(
            config=app.state.ctx.config,
            session_store=store,
            proxy="",
            transport=_make_seam_transport(),
            page_delay=0.0,
        )

    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        security=sec,
        client_factory=_factory,
        desktop=desktop,
    )
    new_v = tmp_path / "web_v"
    new_a = tmp_path / "web_a"
    new_d = tmp_path / "web_d"

    with TestClient(app, base_url="http://127.0.0.1") as tc:
        index_resp = tc.get(f"/?token={sec.policy.launch_token}", follow_redirects=True)
        assert "https://*.biliimg.com" in index_resp.headers["content-security-policy"]

        pref_resp = tc.post(
            "/api/preferences",
            json={"output_dir": str(new_v), "audio_dir": str(new_a), "doc_dir": str(new_d)},
        )
        assert pref_resp.status_code == 200
        pdata = pref_resp.json()
        assert pdata["output_dir"] == str(new_v)
        assert pdata["audio_dir"] == str(new_a)
        assert pdata["doc_dir"] == str(new_d)

        # Classify preserves # @dir: when routing multi-line manifest to batch queue
        raw_manifest = f"# @dir: 课程合集\n{BV1}\n{BV2}\n"
        cls = tc.post("/api/classify", json={"text": raw_manifest}).json()
        assert cls["kind"] == "batch" and cls["subdir"] == "课程合集"
        assert parse_batch_manifest(cls["text"]).subdir == "课程合集"

        # Running digest via Web without explicit output_dir routes into doc_dir/<subdir>
        run_resp = tc.post(
            "/api/tasks/run",
            json={"action": "digest", "text": cls["text"], "comment_depth": "none"},
        )
        assert run_resp.status_code == 202
        _wait_web_idle(app)

        produced_docs = list((new_d / "课程合集").glob("*.md"))
        assert len(produced_docs) == 2
        assert not list(new_v.glob("**/*.md"))

        # Desktop reveal allowlist includes doc_dir
        assert (
            tc.post("/api/desktop/reveal", json={"path": str(produced_docs[0])}).status_code == 200
        )

        # 4. End-to-end Web seam: /api/classify(scope) -> /api/search -> manifest -> /api/tasks/run
        scope_cls = tc.post("/api/classify", json={"text": "ml123456"}).json()
        assert scope_cls["kind"] == "scope" and scope_cls["scope"]["kind"] == "favorite"
        search_res = tc.post("/api/search", json={"scope": scope_cls["target"], "max_items": 10})
        assert search_res.status_code == 200
        first_cache_id = search_res.json()["search"]["cache_id"]
        manifest_text = search_res.json()["search"]["manifest"]
        assert "# @dir: 接缝收藏夹" in manifest_text

        # Second search does not immediately evict first search cache (bounded maxlen=4)
        second_res = tc.post("/api/search", json={"scope": scope_cls["target"], "max_items": 5})
        assert second_res.status_code == 200
        save_first = tc.post("/api/search/save", json={"cache_id": first_cache_id})
        assert save_first.status_code == 200
        assert save_first.json()["task_result"]["status"] == "succeeded"

        run_cov = tc.post("/api/tasks/run", json={"action": "cover", "text": manifest_text})
        assert run_cov.status_code == 202
        _wait_web_idle(app)
        assert len(list((new_v / "接缝收藏夹").glob("*.jpg"))) == 2

        # Verify Web views.js handles both collection and series item kinds cleanly
        views_js = (
            Path(__file__).resolve().parents[1] / "src" / "bili_dl" / "web" / "static" / "views.js"
        ).read_text(encoding="utf-8")
        assert 'item.kind === "collection" || item.kind === "series"' in views_js


# ── Seam 8: CLI auth qr-init -> qr-complete -> FileSessionStore -> auth status ──


def test_seam_cli_stateless_qr_init_complete_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from click.testing import CliRunner

    from bili_dl.cli.app import cli

    confirmed = {"done": False}

    def qr_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/qrcode/generate"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "url": "https://passport.bilibili.com/h5-app/passport/login/scan?qrcode_key=seamkey42",
                        "qrcode_key": "seamkey42",
                    },
                },
            )
        if request.url.path.endswith("/qrcode/poll"):
            assert request.url.params.get("qrcode_key") == "seamkey42"
            if not confirmed["done"]:
                return httpx.Response(200, json={"code": 0, "data": {"code": 86090}})
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "SESSDATA=seam_sess; Domain=.bilibili.com; Path=/; Secure"),
                    ("set-cookie", "bili_jct=seam_csrf; Domain=.bilibili.com; Path=/; Secure"),
                ],
                json={"code": 0, "data": {"code": 0, "refresh_token": "seam_rt"}},
            )
        if request.url.path.endswith("/x/web-interface/nav"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"isLogin": True, "uname": "seam_user", "mid": 42}},
            )
        if request.url.path.endswith("/cookie/info"):
            return httpx.Response(200, json={"code": 0, "data": {"refresh": False}})
        raise AssertionError(f"Unexpected URL in QR seam: {request.url}")

    transport = httpx.MockTransport(qr_handler)
    real_client_cls = BiliClient

    def _build_client_with_mock(*args: object, **kwargs: object) -> BiliClient:
        kwargs["transport"] = transport
        return real_client_cls(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", _build_client_with_mock)
    runner = CliRunner()
    session_dir = tmp_path / "state"
    qr_png = tmp_path / "qr.png"

    # Phase 1: qr-init exits immediately with PNG + single JSON object containing qrcode_key
    r1 = runner.invoke(
        cli,
        ["--session-dir", str(session_dir), "--json", "auth", "qr-init", "--qr-image", str(qr_png)],
    )
    assert r1.exit_code == 0
    init_data = json.loads(r1.stdout)
    assert init_data["qrcode_key"] == "seamkey42"
    assert qr_png.is_file() and qr_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # Phase 2a: before user taps Confirm on phone -> exit 3 with auth_qr_pending + scanned=True
    r2_pending = runner.invoke(
        cli,
        [
            "--session-dir",
            str(session_dir),
            "--json",
            "auth",
            "qr-complete",
            init_data["qrcode_key"],
            "--wait",
            "0",
        ],
    )
    assert r2_pending.exit_code == 3
    pending_lines = [json.loads(line) for line in r2_pending.stdout.strip().splitlines()]
    assert pending_lines[-1]["event"] == "error"
    assert pending_lines[-1]["code"] == "auth_qr_pending"
    assert pending_lines[-1]["details"] == {"scanned": True}

    # Phase 2b: after user taps Confirm -> same qrcode_key exchanges cleanly & persists session.json
    confirmed["done"] = True
    r2_ok = runner.invoke(
        cli,
        [
            "--session-dir",
            str(session_dir),
            "--json",
            "auth",
            "qr-complete",
            init_data["qrcode_key"],
            "--wait",
            "0",
        ],
    )
    assert r2_ok.exit_code == 0
    ok_lines = [json.loads(line) for line in r2_ok.stdout.strip().splitlines()]
    assert ok_lines[-1]["event"] == "login_result"
    assert ok_lines[-1]["uname"] == "seam_user"
    assert ok_lines[-1]["auto_renewal_enabled"] is True

    # Phase 3: fresh invocation of auth status reads persisted encrypted session.json cleanly
    r3 = runner.invoke(cli, ["--session-dir", str(session_dir), "--json", "auth", "status"])
    assert r3.exit_code == 0
    status_data = json.loads(r3.stdout)
    assert status_data["logged_in"] is True and status_data["uname"] == "seam_user"


# ── Seam 9: CLI -> RequestDefaults -> Real BiliClient + MockTransport ──


def test_seam_cli_real_client_search_save_batch_cover_and_digest_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from bili_dl.cli.app import cli
    from bili_dl.core.config import write_config

    cfg_path = tmp_path / "config.toml"
    out_dir = tmp_path / "bili_videos"
    doc_dir = tmp_path / "bili_docs"
    write_config(
        cfg_path,
        AppConfig(paths=PathsConfig(output_dir=out_dir, doc_dir=doc_dir)),
    )

    transport = _make_seam_transport()
    store = MemorySessionStore(
        SessionSnapshot(credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"))
    )
    real_client_cls = BiliClient

    def _build_real_client(*args: object, **kwargs: object) -> BiliClient:
        kwargs["transport"] = transport
        kwargs["session_store"] = store
        kwargs["page_delay"] = 0.0
        return real_client_cls(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", _build_real_client)
    runner = CliRunner()

    # 1) search --save persists manifest with # @dir: directly into default doc_dir
    r_save = runner.invoke(cli, ["--config", str(cfg_path), "search", "ml123456", "--save"])
    assert r_save.exit_code == 0, r_save.output
    manifests = list(doc_dir.glob("*.txt"))
    assert len(manifests) == 1
    assert "# @dir: 接缝收藏夹" in manifests[0].read_text(encoding="utf-8")

    # 2) cover --batch reads that exact manifest and archives covers into out_dir/接缝收藏夹/
    r_batch = runner.invoke(cli, ["--config", str(cfg_path), "cover", "--batch", str(manifests[0])])
    assert r_batch.exit_code == 0, r_batch.output
    archived = list((out_dir / "接缝收藏夹").glob("*.jpg"))
    assert len(archived) == 2

    # 3) digest --stdout --format json runs through real BiliClient without leaking warnings
    r_digest = runner.invoke(
        cli,
        [
            "--config",
            str(cfg_path),
            "digest",
            BV1,
            "--comment-depth",
            "brief",
            "--format",
            "json",
            "--stdout",
        ],
    )
    assert r_digest.exit_code == 0, r_digest.output
    payload = json.loads(r_digest.stdout)
    assert payload["video"]["bvid"] == BV1
    assert "warnings" not in payload
    assert payload["comments"]["status"] == "rate_limited"


# ── Seam 10: Real ASGI SSE Stream (/api/events) -> TaskQueue -> Clean Shutdown ──


def test_seam_web_sse_real_asgi_stream_lifecycle_and_zero_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from typing import Any

    import bili_dl.web.app as web_app_mod
    from bili_dl.web.security import SESSION_COOKIE_NAME

    monkeypatch.setattr(web_app_mod, "_SSE_KEEPALIVE_SECONDS", 0.02)

    cfg = AppConfig(paths=PathsConfig(output_dir=tmp_path / "out", audio_dir=tmp_path / "audio"))
    sec = SecurityManager.for_bind("127.0.0.1")
    app = create_app(
        config=cfg,
        config_path=tmp_path / "config.toml",
        security=sec,
        client_factory=lambda: _make_client(tmp_path),
    )
    sid = sec.issue_session()

    async def scenario() -> None:
        raw_chunks: list[bytes] = []
        parsed_events: list[tuple[str, dict[str, Any]]] = []
        got_snapshot = asyncio.Event()
        got_keepalive = asyncio.Event()
        got_finished = asyncio.Event()
        buf = ""
        response_status: list[int] = []
        response_headers: dict[str, str] = {}

        async def receive() -> dict[str, Any]:
            await asyncio.sleep(30.0)
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal buf
            if message["type"] == "http.response.start":
                response_status.append(int(message["status"]))
                for k, v in message.get("headers", []):
                    response_headers[k.decode("latin1").lower()] = v.decode("latin1")
                return
            if message["type"] != "http.response.body":
                return
            body = bytes(message.get("body", b""))
            if not body:
                return
            raw_chunks.append(body)
            buf += body.decode("utf-8")
            while "\n\n" in buf:
                frame, buf = buf.split("\n\n", 1)
                if frame.startswith(": keepalive"):
                    got_keepalive.set()
                    continue
                ev_type = ""
                ev_data = ""
                for line in frame.splitlines():
                    if line.startswith("event: "):
                        ev_type = line[7:].strip()
                    elif line.startswith("data: "):
                        ev_data = line[6:].strip()
                if ev_type and ev_data:
                    parsed_events.append((ev_type, json.loads(ev_data)))
                    if ev_type == "snapshot":
                        got_snapshot.set()
                    elif ev_type == "task_finished":
                        got_finished.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/events",
            "raw_path": b"/api/events",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1"),
                (b"cookie", f"{SESSION_COOKIE_NAME}={sid}".encode("ascii")),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80),
        }

        sse_task = asyncio.create_task(app(scope, receive, send))
        try:
            await asyncio.wait_for(got_snapshot.wait(), timeout=3.0)
            await asyncio.wait_for(got_keepalive.wait(), timeout=3.0)
            assert response_status == [200]
            assert "text/event-stream" in response_headers.get("content-type", "")
            assert len(app.state.runtime.bus._subs) == 1

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
                cookies={SESSION_COOKIE_NAME: sid},
            ) as ac:
                resp = await ac.post(
                    "/api/tasks/run",
                    json={"action": "cover", "target": BV1},
                    headers={"Origin": "http://127.0.0.1"},
                )
                assert resp.status_code == 202

            await asyncio.wait_for(got_finished.wait(), timeout=5.0)
        finally:
            app.state.runtime.shutdown()

        await asyncio.wait_for(sse_task, timeout=3.0)
        assert len(app.state.runtime.bus._subs) == 0

        event_names = [name for name, _ in parsed_events]
        assert event_names[0] == "snapshot"
        assert "task_queued" in event_names
        assert "task_started" in event_names
        assert "sdk_event" in event_names
        assert "task_finished" in event_names
        assert event_names.index("task_queued") < event_names.index("task_started")
        assert event_names.index("task_started") < event_names.index("task_finished")
        finished_payload = next(data for name, data in parsed_events if name == "task_finished")
        assert finished_payload["status"] == "succeeded"
        assert len(list((tmp_path / "out").glob(f"*{BV1}*.jpg"))) == 1

    asyncio.run(scenario())


# ── Seam 11: Real Textual Headless TUI -> Real BiliClient + MockTransport ──


def test_seam_tui_real_client_inspect_cover_and_digest_buckets(tmp_path: Path) -> None:
    import asyncio
    from typing import Any

    from textual.widgets import Button, Input

    from bili_dl.tui import BiliTuiApp
    from bili_dl.tui.widgets import PillGroup

    vdir = tmp_path / "bili_videos"
    adir = tmp_path / "bili_audio"
    ddir = tmp_path / "bili_docs"
    cfg = AppConfig(paths=PathsConfig(output_dir=vdir, audio_dir=adir, doc_dir=ddir))
    store = MemorySessionStore(
        SessionSnapshot(
            credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"),
            renewal=None,
        )
    )
    transport = _make_seam_transport()

    def _real_factory() -> BiliClient:
        return BiliClient(
            config=cfg,
            session_store=store,
            proxy="",
            transport=transport,
            page_delay=0.0,
        )

    async def _wait_until(pilot: Any, predicate: Any, *, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not predicate():
            if loop.time() >= deadline:
                raise AssertionError("Timed out waiting for real-client TUI condition")
            await pilot.pause(0.02)

    async def scenario() -> None:
        app = BiliTuiApp(
            config=cfg,
            config_path=tmp_path / "config.toml",
            client_factory=_real_factory,
        )
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            # Paste noisy mobile share text with b23.tv short link -> redirect -> inspect + WBI subtitle probe
            app.query_one("#stage-input", Input).value = "【手机分享推荐】 https://b23.tv/abc123"
            await pilot.press("enter")

            await _wait_until(
                pilot,
                lambda: (
                    not app._busy
                    and app.query_one("#main-stage").has_content
                    and app.focused is app.query_one("#btn-act-video", Button)
                ),
            )
            assert app.query_one("#btn-act-subtitle", Button).disabled is False

            # Download cover -> lands in video bucket (bili_videos)
            await pilot.press("c")
            await _wait_until(
                pilot,
                lambda: not app._busy and len(list(vdir.glob(f"*{BV1}*.jpg"))) == 1,
            )

            # Generate JSON brief digest -> lands in doc bucket (bili_docs) without schema pollution
            app.query_one("#opt-digest-depth", PillGroup).value = "brief"
            app.query_one("#opt-digest-format", PillGroup).value = "json"
            await pilot.pause()
            await pilot.press("d")
            await _wait_until(
                pilot,
                lambda: not app._busy and len(list(ddir.glob(f"*{BV1}*.json"))) == 1,
            )

            exported = json.loads(next(ddir.glob(f"*{BV1}*.json")).read_text(encoding="utf-8"))
            assert exported["video"]["bvid"] == BV1
            assert "warnings" not in exported
            assert exported["comments"]["status"] == "rate_limited"
            assert not list(vdir.glob("*.json"))

    asyncio.run(scenario())
