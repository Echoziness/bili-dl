"""Unit tests for bili_dl.content (WBI multi-track subtitles, comments, reply threads)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.content import (
    CommentService,
    SubtitleService,
    SubtitleTrack,
    comment_id,
    cues_to_srt,
    select_tracks,
)
from bili_dl.core import (
    AppConfig,
    BiliHttpClient,
    CancelToken,
    CommentFields,
    CommentProtocolError,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    ContentError,
    ErrorCode,
    SubtitleNotFoundError,
    SubtitleRequest,
    TaskStatus,
    WbiSigner,
)

BV = "BV1Got26ZE5K"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def _nav_wbi_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "code": 0,
            "data": {
                "wbi_img": {
                    "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                    "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                }
            },
        },
    )


def _view_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "code": 0,
            "data": {
                "aid": 12345,
                "bvid": BV,
                "title": "字幕与评论演示",
                "owner": {"name": "作者"},
                "pages": [
                    {"page": 1, "cid": 111, "part": "上"},
                    {"page": 2, "cid": 222, "part": "下"},
                ],
            },
        },
    )


# ─── Subtitles ─────────────────────────────────────────────────────────────


def test_cues_to_srt_and_track_selection() -> None:
    srt = cues_to_srt(
        [
            {"from": 0.0, "to": 1.2345, "content": "第一句"},
            {"from": 59.9995, "to": 3600.001, "content": "第二句\r\n\r\n换行"},
        ]
    )
    assert srt == (
        "1\n00:00:00,000 --> 00:00:01,235\n第一句\n\n"
        "2\n00:01:00,000 --> 01:00:00,001\n第二句\n换行\n\n"
    )
    with pytest.raises(ContentError):
        cues_to_srt([{"from": 2.0, "to": 1.0, "content": "bad"}])

    tracks = (
        SubtitleTrack("ai-zh", "中文（自动）", "https://aisubtitle.hdslb.com/1.json", is_ai=True),
        SubtitleTrack("en-US", "English", "https://aisubtitle.hdslb.com/2.json", is_ai=False),
    )
    assert [t.lan for t in select_tracks(tracks)] == ["ai-zh"]
    assert [t.lan for t in select_tracks(tracks, all_tracks=True)] == ["ai-zh", "en-US"]
    assert [t.lan for t in select_tracks(tracks, languages=("en",))] == ["en-US"]
    with pytest.raises(SubtitleNotFoundError):
        select_tracks(tracks, languages=("ja",))


def test_subtitle_service_uses_wbi_signing_drops_cdn_cookies_and_writes_bom_crlf(
    tmp_path: Path,
) -> None:
    cdn_cookies: list[str] = []
    player_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response()
        if request.url.path == "/x/player/wbi/v2":
            player_params.append(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "subtitle": {
                            "subtitles": [
                                {
                                    "lan": "ai-zh",
                                    "lan_doc": "中文（AI）",
                                    "subtitle_url": "//aisubtitle.hdslb.com/zh.json?auth=sig",
                                },
                                {
                                    "lan": "en-US",
                                    "lan_doc": "English",
                                    "subtitle_url": "https://aisubtitle.hdslb.com/en.json",
                                },
                            ]
                        }
                    },
                },
            )
        if request.url.host == "aisubtitle.hdslb.com":
            cdn_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                200, json={"body": [{"from": 0.5, "to": 2.0, "content": "你好字幕"}]}
            )
        return httpx.Response(404)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "secret_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "secret_sess", domain="aisubtitle.hdslb.com")

    svc = SubtitleService(AppConfig())
    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        signer = WbiSigner(http)
        res = svc.download(
            http,
            signer,
            BV,
            SubtitleRequest(output_dir=tmp_path, all_tracks=True, parts="1"),
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert len(res.artifacts) == 2
    # Must have signed /x/player/wbi/v2 with w_rid + wts!
    assert "w_rid" in player_params[0] and "wts" in player_params[0]
    # Subtitle CDN must NEVER receive session cookies!
    assert cdn_cookies == ["", ""]
    # Verify raw bytes: UTF-8 BOM + CRLF on all platforms
    raw_bytes = res.artifacts[0].path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw_bytes and b"\n" not in raw_bytes.replace(b"\r\n", b"")

    # Second run with default SKIP does not re-fetch CDN
    cdn_cookies.clear()
    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        res2 = svc.download(
            http,
            WbiSigner(http),
            BV,
            SubtitleRequest(output_dir=tmp_path, all_tracks=True, parts="1"),
        )
    assert res2.status == TaskStatus.SKIPPED
    assert cdn_cookies == []


# ─── Comments & Reply Threads ──────────────────────────────────────────────


def _raw_comment(rpid: str, msg: str, *, root: str = "0", parent: str = "0") -> dict[str, Any]:
    return {
        "rpid": int(rpid),
        "rpid_str": rpid,
        "root": int(root),
        "root_str": root,
        "parent": int(parent),
        "parent_str": parent,
        "ctime": 1700000000,
        "like": 12,
        "rcount": 2,
        "member": {
            "mid": "777",
            "uname": "测试用户",
            "level_info": {"current_level": 5},
            "official_verify": {"desc": "认证"},
            "avatar_item": {"huge": "bloat" * 100},
        },
        "content": {"message": msg, "pictures": [{"img_src": "https://i0.hdslb.com/p.jpg"}]},
        "up_action": {"like": True},
        "reply_control": {"location": "IP属地：上海"},
        "replies": [{"rpid_str": "999999", "content": {"message": "embedded preview"}}],
    }


def test_comment_id_validation() -> None:
    assert comment_id("317745878352") == "317745878352"
    for bad in ("0", "-5", True, "abc", ""):
        with pytest.raises(CommentProtocolError):
            comment_id(bad)


def test_main_comments_dedupe_pinned_limit_lean_and_hot_no_replay(tmp_path: Path) -> None:
    pages_seen = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pages_seen
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response()
        if request.url.path == "/x/v2/reply/wbi/main":
            mode = request.url.params["mode"]
            if mode == "3":
                # Hot mode failure must NOT be replayed!
                pages_seen += 1
                raise httpx.ReadTimeout("hot timeout")
            pagination = json.loads(request.url.params["pagination_str"])
            if pagination["offset"] == "":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "cursor": {
                                "is_end": False,
                                "all_count": 999,
                                "pagination_reply": {"next_offset": "cursor_2"},
                            },
                            "top_replies": [_raw_comment("100", "置顶评论")],
                            "replies": [
                                _raw_comment("100", "重复置顶"),
                                _raw_comment("200", "第二条"),
                            ],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 999},
                        "replies": [_raw_comment("300", "第三条")],
                    },
                },
            )
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        signer = WbiSigner(http)
        res = svc.download(
            http,
            signer,
            BV,
            CommentRequest(output_dir=tmp_path, sort=CommentSort.NEWEST, limit=2),
        )
        assert res.status == TaskStatus.SUCCEEDED
        data = json.loads(res.artifacts[0].path.read_text(encoding="utf-8"))
        assert data["schema_version"] == 2
        assert data["result"]["complete"] is False
        assert data["result"]["stopped_reason"] == "limit"
        assert data["result"]["fetched_count"] == 2
        assert [c["rpid_str"] for c in data["comments"]] == ["100", "200"]
        assert data["comments"][0]["pinned"] is True
        assert "replies" not in data["comments"][0]
        assert "avatar_item" not in data["comments"][0]["member"]

        # Hot mode fails on first attempt without replaying
        pages_seen = 0
        hot_res = svc.download(
            http,
            signer,
            BV,
            CommentRequest(output_dir=tmp_path, sort=CommentSort.HOT),
        )
        assert hot_res.status == TaskStatus.FAILED
        assert pages_seen == 1


def test_reply_thread_ownership_empty_page_end_and_cancel_preserves_existing(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return _view_response()
        if request.url.path == "/x/v2/reply/reply":
            pn = int(request.url.params["pn"])
            if pn == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "page": {"num": 1, "size": 20, "count": 1},
                            "root": _raw_comment("500", "主评论"),
                            "replies": [_raw_comment("501", "子回复", root="500", parent="500")],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "page": {"num": 2, "size": 20, "count": 1},
                        "root": _raw_comment("500", "主评论"),
                        "replies": [],
                    },
                },
            )
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(
                output_dir=tmp_path,
                root_id="500",
                fields=CommentFields.FULL,
                conflict=ConflictPolicy.OVERWRITE,
            ),
        )
        assert res.status == TaskStatus.SUCCEEDED
        out_path = res.artifacts[0].path
        payload = json.loads(out_path.read_text(encoding="utf-8"))
        assert payload["kind"] == "comment_thread"
        assert payload["result"]["complete"] is True
        assert payload["result"]["fetched_count"] == 2
        assert "replies" not in payload["root_comment"]
        assert "replies" not in payload["replies"][0]

        # Cancelled overwrite preserves existing output file untouched!
        original = out_path.read_bytes()
        token = CancelToken()
        token.cancel()
        cancelled = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(
                output_dir=tmp_path,
                root_id="500",
                conflict=ConflictPolicy.OVERWRITE,
            ),
            cancel=token,
        )
        assert cancelled.status == TaskStatus.CANCELLED
        assert cancelled.error is not None and cancelled.error.code == ErrorCode.CANCELLED
        assert out_path.read_bytes() == original
