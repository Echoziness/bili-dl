"""Public SDK tests for bili_dl.BiliClient."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

import bili_dl
from bili_dl import (
    AppConfig,
    BiliClient,
    CommentRequest,
    Credential,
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


def test_public_sdk_exports_metadata_subtitles_comments_and_batch(tmp_path: Path) -> None:
    assert isinstance(bili_dl.__version__, str)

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

    cred = Credential(sessdata="sdk_sess", bili_jct="sdk_csrf")
    with BiliClient(
        config=AppConfig(),
        credential=cred,
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        status = client.auth_status()
        assert status.logged_in and status.uname == "sdk_user"

        meta = client.resolve_video(BV1)
        assert meta.bvid == BV1 and meta.aid == 1001

        listed = client.list_subtitles(BV1)
        assert len(listed) == 1 and listed[0][1][0].lan == "ai-zh"

        sub_via_media = client.download_media(
            BV1, MediaRequest(mode=MediaMode.SUBTITLE, output_dir=tmp_path)
        )
        assert sub_via_media.status == TaskStatus.SUCCEEDED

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
        client.logout()
        assert client.auth_status().logged_in is False


def test_client_not_logged_in_returns_structured_auth_error(tmp_path: Path) -> None:
    with BiliClient(session_store=MemorySessionStore(), proxy="") as client:
        res = client.download_subtitles(BV1, SubtitleRequest(output_dir=tmp_path))
        assert res.status == TaskStatus.FAILED
        assert res.error is not None and res.error.code == ErrorCode.AUTH_NOT_LOGGED_IN
