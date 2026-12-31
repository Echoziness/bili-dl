"""Public SDK contract tests for bili_dl.BiliClient."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

import bili_dl
from bili_dl import (
    AppConfig,
    BiliClient,
    CancelToken,
    CommentDepth,
    CoverRequest,
    Credential,
    ErrorCode,
    MediaMode,
    MediaRequest,
    MemorySessionStore,
    SessionSnapshot,
    SubtitleRequest,
    TaskResult,
    TaskStatus,
)

BV1 = "BV1Got26ZE5K"
BV2 = "BV1cSec6tEux"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def _sdk_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "isLogin": True,
                        "uname": "sdk_user",
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                        },
                    },
                },
            )
        if path == "/x/web-interface/view":
            bvid = request.url.params["bvid"]
            aid = 1001 if bvid == BV1 else 1002
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": aid,
                        "bvid": bvid,
                        "title": f"视频_{bvid}",
                        "owner": {"name": "UP"},
                        "pic": "https://i0.hdslb.com/bfs/archive/sdk_cover.jpg",
                        "pages": [{"page": 1, "cid": aid * 10, "part": "P1"}],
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
                                    "lan": "ai-zh",
                                    "lan_doc": "中文",
                                    "subtitle_url": "https://aisubtitle.hdslb.com/t.json",
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.host == "aisubtitle.hdslb.com":
            return httpx.Response(200, json={"body": [{"from": 0.0, "to": 1.0, "content": "你好"}]})
        if request.url.host == "i0.hdslb.com":
            return httpx.Response(
                200, content=b"\xff\xd8\xff\xe0jpg", headers={"content-type": "image/jpeg"}
            )
        if path == "/x/v2/reply/wbi/main":
            oid = request.url.params["oid"]
            if oid == "1002":
                return httpx.Response(200, json={"code": -352})
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 1},
                        "replies": [
                            {
                                "rpid_str": "1",
                                "ctime": 1700000000,
                                "like": 1,
                                "rcount": 0,
                                "member": {"mid": "1", "uname": "u"},
                                "content": {"message": "hi"},
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _client() -> BiliClient:
    return BiliClient(
        config=AppConfig(),
        credential=Credential(sessdata="sdk_sess", bili_jct="sdk_csrf"),
        proxy="",
        transport=_sdk_transport(),
        page_delay=0.0,
    )


def test_sdk_version_auth_status_and_logout() -> None:
    assert isinstance(bili_dl.__version__, str)
    with _client() as client:
        status = client.auth_status()
        assert status.logged_in and status.uname == "sdk_user"
        client.logout()
        assert client.auth_status().logged_in is False


def test_sdk_resolve_video_and_list_subtitles() -> None:
    with _client() as client:
        meta = client.resolve_video(BV1)
        assert meta.bvid == BV1 and meta.aid == 1001
        listed = client.list_subtitles(BV1)
        assert len(listed) == 1 and listed[0][1][0].lan == "ai-zh"


def test_sdk_download_media_subtitle_and_cover(tmp_path: Path) -> None:
    with _client() as client:
        sub_res = client.download_media(
            BV1, MediaRequest(mode=MediaMode.SUBTITLE, output_dir=tmp_path)
        )
        assert sub_res.status == TaskStatus.SUCCEEDED

        cover_res = client.download_cover(BV1, CoverRequest(output_dir=tmp_path))
        assert cover_res.status == TaskStatus.SUCCEEDED
        assert cover_res.artifacts[0].path.read_bytes() == b"\xff\xd8\xff\xe0jpg"


def test_sdk_run_batch_aggregates_comments_covers_and_digests(tmp_path: Path) -> None:
    with _client() as client:
        batch = client.run_batch(
            [BV1, BV2],
            client.defaults.comments(output_dir=tmp_path),
        )
        assert batch.succeeded == 1 and batch.failed == 1
        assert batch.failed_targets == (BV2,)
        assert (
            json.loads(batch.items[0].artifacts[0].path.read_text(encoding="utf-8"))["video"][
                "bvid"
            ]
            == BV1
        )

        cover_batch = client.run_batch(
            [BV1, BV2],
            client.defaults.cover(output_dir=tmp_path),
        )
        assert cover_batch.ok and cover_batch.succeeded == 2

        digest_obj = client.build_digest(
            BV1, client.defaults.digest(comment_depth=CommentDepth.BRIEF)
        )
        assert digest_obj.payload["video"]["bvid"] == BV1
        assert digest_obj.payload["subtitles"]["status"] == "ok"
        assert digest_obj.payload["comments"]["fetched"] == 1
        assert digest_obj.warnings == ()

        # BV2 hits -352 on comments -> build_digest preserves warnings and save_digest propagates them.
        bv2_digest = client.build_digest(
            BV2, client.defaults.digest(comment_depth=CommentDepth.BRIEF)
        )
        assert any(w.code == "comment_rate_limited" for w in bv2_digest.warnings)
        saved_bv2 = client.save_digest(bv2_digest, client.defaults.digest(output_dir=tmp_path))
        assert saved_bv2.status == TaskStatus.SUCCEEDED
        assert any(w.code == "comment_rate_limited" for w in saved_bv2.warnings)

        digest_batch = client.run_batch(
            [BV1, BV2],
            client.defaults.digest(output_dir=tmp_path, comment_depth=CommentDepth.BRIEF),
        )
        assert digest_batch.ok
        assert digest_batch.items[0].artifacts[0].path.suffix == ".md"
        bv2_md = digest_batch.items[1].artifacts[0].path.read_text(encoding="utf-8")
        assert "rate_limited" in bv2_md


def test_sdk_run_batch_stops_when_cancelled(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with _client() as client:
        batch = client.run_batch(
            [BV1, BV2],
            client.defaults.cover(output_dir=tmp_path),
            cancel=token,
        )
    assert len(batch.items) == 2
    assert all(item.status == TaskStatus.CANCELLED for item in batch.items)


def test_sdk_public_surface_request_defaults_and_thread_safety() -> None:
    from concurrent.futures import ThreadPoolExecutor

    assert "AuthService" not in bili_dl.__all__
    assert not hasattr(BiliClient, "download_batch")

    with _client() as client:
        sub_from_media = client.defaults.subtitle_from_media(
            MediaRequest(mode=MediaMode.SUBTITLE, parts="2")
        )
        assert isinstance(sub_from_media, SubtitleRequest) and sub_from_media.parts == "2"

        # Concurrent resolve_video calls share one BiliHttpClient and WbiSigner safely.
        with ThreadPoolExecutor(max_workers=4) as pool:
            metas = list(pool.map(client.resolve_video, [BV1, BV2, BV1, BV2]))
        assert [m.bvid for m in metas] == [BV1, BV2, BV1, BV2]
        assert client._http is not None
        pub1 = client._http.public()
        pub2 = client._http.public()
        assert pub1 is pub2


def test_sdk_not_logged_in_returns_structured_auth_error(tmp_path: Path) -> None:
    with BiliClient(session_store=MemorySessionStore(), proxy="") as client:
        res = client.download_subtitles(BV1, SubtitleRequest(output_dir=tmp_path))
        assert res.status == TaskStatus.FAILED
        assert res.error is not None and res.error.code == ErrorCode.AUTH_NOT_LOGGED_IN


def test_sdk_inspect_video_avoids_duplicate_view_and_mid_batch_cancel_keeps_length(
    tmp_path: Path,
) -> None:
    from bili_dl.cli.presenter import EXIT_CANCELLED, exit_code_for_result
    from bili_dl.core.models import BatchResult

    view_calls = 0
    base_handler = _sdk_transport().handler

    def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal view_calls
        if request.url.path == "/x/web-interface/view":
            view_calls += 1
        return base_handler(request)

    store = MemorySessionStore(
        SessionSnapshot(
            credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"),
            renewal=None,
        )
    )
    with BiliClient(
        session_store=store,
        proxy="",
        transport=httpx.MockTransport(counting_handler),
        page_delay=0.0,
    ) as client:
        inspected = client.inspect_video(BV1)
        assert inspected.meta.bvid == BV1 and inspected.subtitle_probed is True
        assert view_calls == 1

        from bili_dl import ArtifactEvent

        token = CancelToken()

        def cancel_after_first(evt: object) -> None:
            if isinstance(evt, ArtifactEvent):
                token.cancel()

        batch = client.run_batch(
            [BV1, BV2, BV1],
            client.defaults.cover(output_dir=tmp_path),
            on_event=cancel_after_first,
            cancel=token,
        )
        assert len(batch.items) == 3
        assert batch.items[0].status == TaskStatus.SUCCEEDED
        assert batch.items[1].status == TaskStatus.CANCELLED
        assert batch.items[2].status == TaskStatus.CANCELLED
        assert batch.status == TaskStatus.CANCELLED

    # Batch with prior failure + subsequent cancel must still exit 130.
    mixed = BatchResult(
        items=(
            TaskResult(target=BV1, status=TaskStatus.FAILED),
            TaskResult(target=BV2, status=TaskStatus.CANCELLED),
        )
    )
    assert exit_code_for_result(mixed) == EXIT_CANCELLED


def test_sdk_public_search_falls_back_to_anonymous_when_session_file_corrupt(
    tmp_path: Path,
) -> None:
    from bili_dl import FileSessionStore

    store = FileSessionStore(tmp_path / "corrupt_session")
    store.directory.mkdir(parents=True)
    store.session_path.write_text("{broken-json", encoding="utf-8")

    def search_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "isLogin": False,
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                        },
                    },
                },
            )
        if path == "/x/frontend/finger/spi":
            return httpx.Response(200, json={"code": 0, "data": {"b_3": "b3", "b_4": "b4"}})
        if path == "/x/web-interface/wbi/search/type":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "numResults": 1,
                        "result": [
                            {
                                "bvid": BV1,
                                "title": "匿名回退视频",
                                "author": "UP",
                                "mid": 1,
                                "duration": "02:00",
                                "pubdate": 1700000000,
                                "play": 100,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    with BiliClient(
        session_store=store,
        proxy="",
        transport=httpx.MockTransport(search_handler),
        page_delay=0.0,
    ) as client:
        res = client.search(client.defaults.search(keyword="回退测试", max_items=5))
    assert res.valid_count == 1
    assert any(w.code == "auth_fallback_anonymous" for w in res.warnings)


def test_sdk_run_short_circuits_pre_cancelled_token_without_auth_or_network(
    tmp_path: Path,
) -> None:
    def fail_on_network(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Pre-cancelled run() must not touch network: {request.url}")

    token = CancelToken()
    token.cancel()
    with BiliClient(
        session_store=MemorySessionStore(),
        proxy="",
        transport=httpx.MockTransport(fail_on_network),
    ) as client:
        res = client.run(BV1, client.defaults.cover(output_dir=tmp_path), cancel=token)

    assert res.status == TaskStatus.CANCELLED
    assert res.error is not None and res.error.code == ErrorCode.CANCELLED
