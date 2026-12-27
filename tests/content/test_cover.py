"""Unit tests for bili_dl.content.cover (cookie-less cover extraction and conflict handling)."""

from __future__ import annotations

from pathlib import Path

import httpx

from bili_dl.content import CoverService
from bili_dl.core import (
    AppConfig,
    BiliHttpClient,
    ConflictPolicy,
    CoverRequest,
    ErrorCode,
    TaskStatus,
)

BV = "BV1Got26ZE5K"


def test_cover_service_cookieless_download_conflict_and_mime_detection(tmp_path: Path) -> None:
    seen_cover_cookies: list[str] = []
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-payload"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 777,
                        "bvid": BV,
                        "title": "高清封面测试",
                        "owner": {"name": "画师"},
                        "pic": "https://i0.hdslb.com/bfs/archive/sample_cover.png",
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        if request.url.host == "i0.hdslb.com":
            seen_cover_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "secret_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "secret_sess", domain="i0.hdslb.com")

    svc = CoverService(AppConfig())
    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        res = svc.download(http, BV, CoverRequest(output_dir=tmp_path))
        assert res.status == TaskStatus.SUCCEEDED
        cover_path = res.artifacts[0].path
        assert cover_path.name == f"高清封面测试 [{BV}].png"
        assert cover_path.read_bytes() == png_bytes
        assert seen_cover_cookies == [""]

        skipped = svc.download(
            http, BV, CoverRequest(output_dir=tmp_path, conflict=ConflictPolicy.SKIP)
        )
        assert skipped.status == TaskStatus.SKIPPED
        assert len(seen_cover_cookies) == 1

        renamed = svc.download(
            http, BV, CoverRequest(output_dir=tmp_path, conflict=ConflictPolicy.RENAME)
        )
        assert renamed.status == TaskStatus.SUCCEEDED
        assert renamed.artifacts[0].path.name == f"高清封面测试 [{BV}] (1).png"


def test_cover_service_fails_cleanly_when_video_has_no_cover_url(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 778,
                        "bvid": BV,
                        "title": "无封面视频",
                        "owner": {"name": "画师"},
                        "pic": "",
                        "pages": [{"page": 1, "cid": 11, "part": "P1"}],
                    },
                },
            )
        return httpx.Response(404)

    svc = CoverService(AppConfig())
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(http, BV, CoverRequest(output_dir=tmp_path))
    assert res.status == TaskStatus.FAILED
    assert res.error is not None and res.error.code == ErrorCode.VIDEO_META_ERROR


def test_cover_skip_hits_cached_mime_extension_when_url_suffix_differs(tmp_path: Path) -> None:
    cover_downloads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cover_downloads
        if request.url.path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 1,
                        "bvid": BV,
                        "title": "封面后缀",
                        "owner": {"name": "UP"},
                        "pic": "https://i0.hdslb.com/bfs/archive/cover.jpg",
                        "pages": [{"cid": 11, "page": 1, "part": "P1"}],
                    },
                },
            )
        if request.url.host == "i0.hdslb.com":
            cover_downloads += 1
            return httpx.Response(
                200,
                headers={"Content-Type": "image/webp"},
                content=b"RIFFxxxxWEBP",
            )
        return httpx.Response(404)

    svc = CoverService(AppConfig())
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        first = svc.download(http, BV, CoverRequest(output_dir=tmp_path))
        second = svc.download(http, BV, CoverRequest(output_dir=tmp_path))

    assert first.status == TaskStatus.SUCCEEDED
    assert first.artifacts[0].path.suffix == ".webp"
    assert second.status == TaskStatus.SKIPPED
    assert second.artifacts[0].path == first.artifacts[0].path
    assert cover_downloads == 1
