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
    CommentRequest,
    CoverRequest,
    Credential,
    DigestRequest,
    ErrorCode,
    MediaMode,
    MediaRequest,
    MemorySessionStore,
    SubtitleRequest,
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


def test_sdk_download_batch_aggregates_comments_and_covers(tmp_path: Path) -> None:
    with _client() as client:
        batch = client.download_batch(
            [BV1, BV2],
            comment_request=CommentRequest(output_dir=tmp_path),
        )
        assert batch.succeeded == 1 and batch.failed == 1
        assert batch.failed_targets == (BV2,)
        assert (
            json.loads(batch.items[0].artifacts[0].path.read_text(encoding="utf-8"))["video"][
                "bvid"
            ]
            == BV1
        )

        cover_batch = client.download_batch(
            [BV1, BV2],
            cover_request=CoverRequest(output_dir=tmp_path),
        )
        assert cover_batch.ok and cover_batch.succeeded == 2

        digest_obj = client.build_digest(BV1, DigestRequest(comment_depth=CommentDepth.BRIEF))
        assert digest_obj["video"]["bvid"] == BV1
        assert digest_obj["subtitles"]["status"] == "ok"
        assert digest_obj["comments"]["fetched"] == 1

        digest_batch = client.download_batch(
            [BV1, BV2],
            digest_request=DigestRequest(output_dir=tmp_path, comment_depth=CommentDepth.BRIEF),
        )
        assert digest_batch.ok and digest_batch.succeeded == 2
        assert digest_batch.items[0].artifacts[0].path.suffix == ".md"
        # BV2 hit -352 on comments -> still succeeded with rate_limited comment marker + warning
        bv2_md = digest_batch.items[1].artifacts[0].path.read_text(encoding="utf-8")
        assert "rate_limited" in bv2_md


def test_sdk_download_batch_stops_when_cancelled(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with _client() as client:
        batch = client.download_batch(
            [BV1, BV2],
            cover_request=CoverRequest(output_dir=tmp_path),
            cancel=token,
        )
    assert len(batch.items) == 2
    assert all(item.status == TaskStatus.CANCELLED for item in batch.items)


def test_sdk_not_logged_in_returns_structured_auth_error(tmp_path: Path) -> None:
    with BiliClient(session_store=MemorySessionStore(), proxy="") as client:
        res = client.download_subtitles(BV1, SubtitleRequest(output_dir=tmp_path))
        assert res.status == TaskStatus.FAILED
        assert res.error is not None and res.error.code == ErrorCode.AUTH_NOT_LOGGED_IN
