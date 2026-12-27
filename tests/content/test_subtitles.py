"""Unit tests for bili_dl.content.subtitles (SRT conversion, track selection, WBI + CDN isolation)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from bili_dl.content import SubtitleService, SubtitleTrack, cues_to_srt, select_tracks
from bili_dl.core import (
    AppConfig,
    BiliHttpClient,
    ContentError,
    SubtitleNotFoundError,
    SubtitleRequest,
    TaskStatus,
    WbiSigner,
)

BV = "BV1Got26ZE5K"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def test_cues_to_srt_formats_timestamps_and_rejects_inverted_range() -> None:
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


def test_cues_to_srt_skips_blank_clearing_cues_and_rejects_all_blank() -> None:
    srt = cues_to_srt(
        [
            {"from": 0.0, "to": 1.0, "content": "开头"},
            {"from": 1.0, "to": 1.5, "content": ""},
            {"from": 1.5, "to": 2.0, "content": "   \n  "},
            {"from": 2.0, "to": 3.0, "content": "结尾"},
        ]
    )
    assert srt == (
        "1\n00:00:00,000 --> 00:00:01,000\n开头\n\n2\n00:00:02,000 --> 00:00:03,000\n结尾\n\n"
    )
    with pytest.raises(ContentError):
        cues_to_srt([{"from": 0.0, "to": 1.0, "content": "  "}])


def test_select_tracks_default_all_and_language_matching() -> None:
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
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 12345,
                        "bvid": BV,
                        "title": "字幕演示",
                        "owner": {"name": "作者"},
                        "pages": [{"page": 1, "cid": 111, "part": "上"}],
                    },
                },
            )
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
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            SubtitleRequest(output_dir=tmp_path, all_tracks=True, parts="1"),
        )

    assert res.status == TaskStatus.SUCCEEDED
    assert len(res.artifacts) == 2
    assert res.artifacts[0].path.name == f"字幕演示 [{BV}].ai-zh.srt"
    assert " p1" not in res.artifacts[0].path.name
    assert "w_rid" in player_params[0] and "wts" in player_params[0]
    assert cdn_cookies == ["", ""]
    raw_bytes = res.artifacts[0].path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw_bytes and b"\n" not in raw_bytes.replace(b"\r\n", b"")

    # Second run with default SKIP does not re-fetch CDN.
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


def test_subtitle_service_includes_part_suffix_for_multi_part_video(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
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
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 12345,
                        "bvid": BV,
                        "title": "多P演示",
                        "owner": {"name": "作者"},
                        "pages": [
                            {"page": 1, "cid": 111, "part": "上"},
                            {"page": 2, "cid": 222, "part": "下"},
                        ],
                    },
                },
            )
        if request.url.path == "/x/player/wbi/v2":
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
                                    "subtitle_url": "https://aisubtitle.hdslb.com/zh.json",
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.host == "aisubtitle.hdslb.com":
            return httpx.Response(200, json={"body": [{"from": 0.0, "to": 1.0, "content": "hi"}]})
        return httpx.Response(404)

    svc = SubtitleService(AppConfig())
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http, WbiSigner(http), BV, SubtitleRequest(output_dir=tmp_path, parts="2")
        )
    assert res.status == TaskStatus.SUCCEEDED
    assert res.artifacts[0].path.name == f"多P演示 [{BV}] p2.ai-zh.srt"


def test_subtitle_service_multipart_failure_preserves_published_artifacts_as_partial(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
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
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 12345,
                        "bvid": BV,
                        "title": "多P字幕部分失败",
                        "owner": {"name": "作者"},
                        "pages": [
                            {"page": 1, "cid": 111, "part": "上"},
                            {"page": 2, "cid": 222, "part": "下"},
                        ],
                    },
                },
            )
        if request.url.path == "/x/player/wbi/v2":
            cid = request.url.params.get("cid")
            if cid == "222":
                return httpx.Response(
                    200, json={"code": 0, "data": {"subtitle": {"subtitles": []}}}
                )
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
                                    "subtitle_url": "https://aisubtitle.hdslb.com/zh.json",
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.host == "aisubtitle.hdslb.com":
            return httpx.Response(200, json={"body": [{"from": 0.0, "to": 1.0, "content": "hi"}]})
        return httpx.Response(404)

    svc = SubtitleService(AppConfig())
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http, WbiSigner(http), BV, SubtitleRequest(output_dir=tmp_path, parts="1,2")
        )
    assert res.status == TaskStatus.PARTIAL
    assert len(res.artifacts) == 1
    assert res.artifacts[0].path.exists()
    assert res.error is not None
