"""Unit tests for bili_dl.targets reference parsing, part selection, and video metadata resolver."""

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


@pytest.mark.parametrize("bad", ["", "0", "-1", "3-1", "1-2-3", "abc", "1-3000"])
def test_part_selector_rejects_invalid_expressions(bad: str) -> None:
    with pytest.raises(InvalidReferenceError):
        PartSelector.parse(bad)


def test_parse_reference_supports_share_text_bv_av_parts_and_rejects_bangumi() -> None:
    r1 = parse_reference(f"快来看这个视频 https://www.bilibili.com/video/{BV}/?p=3！")
    assert r1.kind == TargetKind.VIDEO and r1.bvid == BV and r1.default_part == 3

    r2 = parse_reference("av123456")
    assert r2.kind == TargetKind.VIDEO and r2.aid == 123456 and r2.default_part == 1

    with pytest.raises(UnsupportedTargetError, match="普通投稿"):
        parse_reference("https://m.bilibili.com/bangumi/play/ep12345")

    with pytest.raises(UnsupportedTargetError, match="普通投稿"):
        parse_reference("https://www.bilibili.com/bangumi/play/ss12345")

    with pytest.raises(UnsupportedTargetError):
        parse_reference("https://www.bilibili.com/read/cv12345")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "https://example.com/video/" + BV,
        f"https://user:pass@www.bilibili.com/video/{BV}",
        f"https://www.bilibili.com:8443/video/{BV}",
        f"https://www.bilibili.com/video/{BV}/?p=0",
        "BVshort",
    ],
)
def test_parse_reference_rejects_invalid_or_untrusted_inputs(bad: str) -> None:
    with pytest.raises(InvalidReferenceError):
        parse_reference(bad)


def test_resolve_target_short_link_drops_cookies_and_rejects_external_redirect() -> None:
    seen_short_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "b23.tv":
            seen_short_cookies.append(request.headers.get("cookie", ""))
            if request.url.path == "/evil":
                return httpx.Response(
                    302, headers={"Location": f"https://evil.example/video/{BV}/"}
                )
            return httpx.Response(
                302, headers={"Location": f"https://www.bilibili.com/video/{BV}/?p=2"}
            )
        return httpx.Response(200)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "my_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "my_sess", domain="b23.tv")

    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        ref = resolve_target(http, "看这里 https://b23.tv/abc123。")
        assert ref.kind == TargetKind.VIDEO and ref.bvid == BV and ref.default_part == 2
        assert seen_short_cookies == [""]

        with pytest.raises(InvalidReferenceError):
            resolve_target(http, "https://b23.tv/evil")


def test_resolve_video_meta_enriches_fields_and_falls_back_to_tname_v2() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/view":
            assert request.url.params["bvid"] == BV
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
                        "tname": "",
                        "tname_v2": "科学科普",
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

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        meta = resolve_video_meta(http, f"https://www.bilibili.com/video/{BV}/?p=2")
        assert meta.is_multi_part
        assert [p.part for p in meta.selected_parts] == [2]
        assert meta.owner_name == "UP主"
        assert meta.owner_mid == 8848
        assert meta.description == "视频简介内容\n第二行"
        assert meta.pubdate == 1700000000
        assert meta.tname == "科学科普"
        assert meta.duration_seconds == 360
        assert meta.stats is not None
        assert meta.stats.view == 123456 and meta.stats.reply == 78

        as_dict = meta.to_dict()
        assert as_dict["bvid"] == BV
        assert as_dict["stats"]["like"] == 4567
        assert as_dict["owner"] == {"name": "UP主", "mid": 8848}

        meta_range = resolve_video_meta(http, BV, parts="1,3")
        assert [p.cid for p in meta_range.selected_parts] == [101, 103]


def test_resolve_video_meta_upgrades_http_cover_and_rejects_untrusted_host() -> None:
    def make_transport(pic_value: str) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/x/web-interface/view":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "aid": 1,
                            "bvid": BV,
                            "title": "封面校验",
                            "owner": {"name": "UP"},
                            "pic": pic_value,
                            "pages": [{"page": 1, "cid": 10, "part": "P1"}],
                        },
                    },
                )
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    with BiliHttpClient(transport=make_transport("http://i0.hdslb.com/bfs/archive/a.jpg")) as http:
        assert resolve_video_meta(http, BV).cover_url == "https://i0.hdslb.com/bfs/archive/a.jpg"

    with BiliHttpClient(transport=make_transport("https://evil.example/a.jpg")) as http:
        assert resolve_video_meta(http, BV).cover_url is None

        with pytest.raises(UnsupportedTargetError):
            resolve_video_meta(http, "https://www.bilibili.com/bangumi/play/ep12345")


def test_read_batch_file(tmp_path: Path) -> None:
    batch = tmp_path / "urls.txt"
    batch.write_text("# comment\n\n  BV1Got26ZE5K  \nav123\n", encoding="utf-8")
    assert read_batch_file(batch) == ["BV1Got26ZE5K", "av123"]

    with pytest.raises(ConfigError):
        read_batch_file(tmp_path / "missing.txt")


def test_parse_user_input_and_extract_reference_text_multiline_seam() -> None:
    from bili_dl.core import PartNotFoundError, ScopeKind, UnsupportedTargetError
    from bili_dl.targets import (
        PageMeta,
        PartSelector,
        extract_reference_text,
        parse_reference,
        parse_scope,
        parse_user_input,
    )

    manifest_single = "# 来源: https://www.bilibili.com/list/ml123456\nBV1ra411d7xU\n"
    parsed1 = parse_user_input(manifest_single)
    assert parsed1.kind == "video" and parsed1.target == "BV1ra411d7xU"
    assert extract_reference_text(manifest_single) == "BV1ra411d7xU"
    assert parse_reference(manifest_single).bvid == "BV1ra411d7xU"

    share_bare_bv = "【超长视频标题】\nBV1ra411d7xU"
    parsed2 = parse_user_input(share_bare_bv)
    assert parsed2.kind == "video" and parsed2.target == "BV1ra411d7xU"
    assert extract_reference_text(share_bare_bv) == "BV1ra411d7xU"
    assert parse_reference(share_bare_bv).bvid == "BV1ra411d7xU"

    assert parse_scope("https://www.bilibili.com/list/watchlater").kind == ScopeKind.WATCHLATER
    assert (
        parse_scope("https://space.bilibili.com/202224425/lists?sid=8942017").kind
        == ScopeKind.COLLECTION
    )
    with pytest.raises(UnsupportedTargetError):
        parse_scope("https://www.bilibili.com/list/14710405?sid=99&type=unknown")

    sparse_pages = (
        PageMeta(part=2, cid=202, title="P2"),
        PageMeta(part=5, cid=505, title="P5"),
    )
    assert PartSelector.parse("5").select_pages(sparse_pages) == (sparse_pages[1],)
    with pytest.raises(PartNotFoundError):
        PartSelector.parse("1").select_pages(sparse_pages)


@pytest.mark.parametrize(
    "evil_subdir",
    [
        "正常合集名称",
        "   \t\r\n   ",
        "合集\nBV1evil123456",
        "合集\r\nBV1evil123456\r\nhttps://www.bilibili.com/video/BV1xx411c7mD",
        "首行\n# @dir: 劫持目录\nBV1evil123456",
        "\x00\x1f../escape\\..\\evil",
        "多行   标题\r\n\t带制表符",
    ],
)
def test_batch_manifest_roundtrip_blocks_subdir_newline_target_injection(evil_subdir: str) -> None:
    from bili_dl.content.search import SearchResult, VideoItem
    from bili_dl.core.models import ScopeKind, SearchSort, SearchType
    from bili_dl.targets import BatchManifest, QueryScope, parse_batch_manifest

    orig_targets = ("BV1ra411d7xU", "BV1Got26ZE5K")

    # 1) Direct BatchManifest.to_text() -> parse_batch_manifest() roundtrip
    rendered = BatchManifest(targets=orig_targets, subdir=evil_subdir).to_text()
    parsed = parse_batch_manifest(rendered)
    assert parsed.targets == orig_targets
    if parsed.subdir is not None:
        assert "\n" not in parsed.subdir and "\r" not in parsed.subdir
    if not evil_subdir.strip():
        assert parsed.subdir is None

    # 2) SearchResult.to_manifest() with adversarial title + multi-line note
    sr = SearchResult(
        scope=QueryScope(
            kind=ScopeKind.COLLECTION,
            canonical_url="https://space.bilibili.com/1/lists/2?type=season",
            mid=1,
            list_id=2,
        ),
        result_kind=SearchType.VIDEO,
        keyword="",
        sort=SearchSort.DEFAULT,
        title=evil_subdir,
        owner_name="UP\nBV1ownerInject",
        items=(
            VideoItem(bvid=orig_targets[0], title="视频1\nBV1titleInject"),
            VideoItem(bvid=orig_targets[1], title="视频2\r\nBV1titleInject2"),
        ),
    )
    sr_parsed = parse_batch_manifest(sr.to_manifest(note="测试备注\nBV1noteInject1"))
    assert sr_parsed.targets == orig_targets
    if sr_parsed.subdir is not None:
        assert "\n" not in sr_parsed.subdir and "\r" not in sr_parsed.subdir
