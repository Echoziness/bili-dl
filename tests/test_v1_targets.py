"""Unit tests for bili_dl.targets unified reference, short-link, part, and metadata resolver."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from bili_dl.core import (
    BiliHttpClient,
    ConfigError,
    InvalidReferenceError,
    PartNotFoundError,
    UnsupportedTargetError,
)
from bili_dl.targets import (
    PartSelector,
    TargetKind,
    parse_reference,
    read_batch_file,
    resolve_target,
    resolve_video_meta,
)

BV = "BV1Got26ZE5K"


def test_part_selector_parsing_and_bounds() -> None:
    assert PartSelector.parse("all").resolve(3) == (1, 2, 3)
    assert PartSelector.parse("*").resolve(2) == (1, 2)
    assert PartSelector.parse("3,1-2,2").resolve(4) == (1, 2, 3)
    assert PartSelector.single(2).resolve(3) == (2,)

    with pytest.raises(PartNotFoundError):
        PartSelector.parse("4").resolve(3)

    for bad in ("", "0", "-1", "3-1", "1-2-3", "abc", "1-3000"):
        with pytest.raises(InvalidReferenceError):
            PartSelector.parse(bad)


def test_parse_reference_supports_share_text_bv_av_parts_and_bangumi() -> None:
    r1 = parse_reference(f"快来看这个视频 https://www.bilibili.com/video/{BV}/?p=3！")
    assert r1.kind == TargetKind.VIDEO and r1.bvid == BV and r1.default_part == 3

    r2 = parse_reference("av123456")
    assert r2.kind == TargetKind.VIDEO and r2.aid == 123456 and r2.default_part == 1

    r3 = parse_reference("https://m.bilibili.com/bangumi/play/ep12345")
    assert r3.kind == TargetKind.BANGUMI and r3.bangumi_id == "ep12345"

    with pytest.raises(UnsupportedTargetError):
        parse_reference("https://www.bilibili.com/read/cv12345")

    for bad in (
        "",
        "https://example.com/video/" + BV,
        f"https://user:pass@www.bilibili.com/video/{BV}",
        f"https://www.bilibili.com:8443/video/{BV}",
        f"https://www.bilibili.com/video/{BV}/?p=0",
        "BVshort",
    ):
        with pytest.raises(InvalidReferenceError):
            parse_reference(bad)


def test_resolve_target_short_link_drops_cookies_and_resolves_video_meta() -> None:
    seen_short_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "b23.tv":
            seen_short_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                302,
                headers={"Location": f"https://www.bilibili.com/video/{BV}/?p=2"},
            )
        if request.url.path == f"/video/{BV}/":
            return httpx.Response(200)
        if request.url.path == "/x/web-interface/view":
            assert request.url.params["bvid"] == BV
            assert "SESSDATA=my_sess" in request.headers.get("cookie", "")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 999,
                        "bvid": BV,
                        "title": "测试多P视频",
                        "owner": {"name": "UP主", "mid": 8848},
                        "pic": "https://i0.hdslb.com/cover.jpg",
                        "desc": "  视频简介内容\n第二行  ",
                        "pubdate": 1700000000,
                        "tname": "科学科普",
                        "duration": 360,
                        "stat": {
                            "view": 123456,
                            "like": 4567,
                            "coin": 890,
                            "favorite": 1234,
                            "share": 56,
                            "reply": 78,
                            "danmaku": 90,
                        },
                        "pages": [
                            {"page": 1, "cid": 101, "part": "第一集", "duration": 60},
                            {"page": 2, "cid": 102, "part": "第二集", "duration": 120},
                            {"page": 3, "cid": 103, "part": "第三集", "duration": 180},
                        ],
                    },
                },
            )
        return httpx.Response(404)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "my_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "my_sess", domain="b23.tv")

    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        ref = resolve_target(http, "看这里 https://b23.tv/abc123。")
        assert ref.kind == TargetKind.VIDEO and ref.bvid == BV and ref.default_part == 2
        assert seen_short_cookies == [""]

        meta_default = resolve_video_meta(http, f"https://www.bilibili.com/video/{BV}/?p=2")
        assert meta_default.is_multi_part
        assert [p.part for p in meta_default.selected_parts] == [2]
        assert meta_default.owner_name == "UP主"
        assert meta_default.owner_mid == 8848
        assert meta_default.description == "视频简介内容\n第二行"
        assert meta_default.pubdate == 1700000000
        assert meta_default.tname == "科学科普"
        assert meta_default.duration_seconds == 360
        assert meta_default.stats is not None
        assert meta_default.stats.view == 123456
        assert meta_default.stats.reply == 78
        as_dict = meta_default.to_dict()
        assert as_dict["bvid"] == BV
        assert as_dict["stats"]["like"] == 4567
        assert as_dict["owner"] == {"name": "UP主", "mid": 8848}

        meta_range = resolve_video_meta(http, BV, parts="1,3")
        assert [p.cid for p in meta_range.selected_parts] == [101, 103]

        with pytest.raises(UnsupportedTargetError):
            resolve_video_meta(http, "https://www.bilibili.com/bangumi/play/ep12345")


def test_read_batch_file(tmp_path: Path) -> None:
    batch = tmp_path / "urls.txt"
    batch.write_text("# comment\n\n  BV1Got26ZE5K  \nav123\n", encoding="utf-8")
    assert read_batch_file(batch) == ["BV1Got26ZE5K", "av123"]

    with pytest.raises(ConfigError):
        read_batch_file(tmp_path / "missing.txt")
