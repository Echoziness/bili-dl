"""Unit and protocol tests for list reference parsing, ListService pagination, and manifest export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl import (
    BiliClient,
    CancelToken,
    ConfigError,
    ConflictPolicy,
    Credential,
    ErrorCode,
    InvalidReferenceError,
    ListKind,
    ListRequest,
    MemorySessionStore,
    SessionSnapshot,
    TaskStatus,
    UnsupportedTargetError,
    parse_list_reference,
    render_batch_manifest,
)
from bili_dl.content.lists import (
    COLLECTION_API,
    FAVORITE_LIST_API,
    SERIES_ARCHIVES_API,
    SERIES_META_API,
    SPACE_ARCHIVES_API,
    WATCHLATER_API,
    ListItem,
    ListService,
    VideoList,
)
from bili_dl.core import AppConfig, BiliHttpClient, WbiSigner
from bili_dl.targets import read_batch_file, resolve_list_reference

BV1, BV2, BV3 = "BV1ra411d7xU", "BV1Got26ZE5K", "BV19KSAzzEKY"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def _resp(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _nav() -> dict[str, Any]:
    return {
        "code": 0,
        "data": {
            "isLogin": True,
            "uname": "tester",
            "wbi_img": {
                "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
            },
        },
    }


@pytest.mark.parametrize(
    ("raw", "kind", "mid", "lid"),
    [
        (
            "https://space.bilibili.com/14710405/channel/collectiondetail?sid=99",
            ListKind.COLLECTION,
            14710405,
            99,
        ),
        (
            "https://space.bilibili.com/14710405/lists/99?type=season",
            ListKind.COLLECTION,
            14710405,
            99,
        ),
        ("https://www.bilibili.com/list/14710405?sid=99&desc=1", ListKind.COLLECTION, 14710405, 99),
        (
            "https://space.bilibili.com/14710405/channel/seriesdetail?sid=77",
            ListKind.SERIES,
            14710405,
            77,
        ),
        ("https://space.bilibili.com/14710405/lists/77?type=series", ListKind.SERIES, 14710405, 77),
        (
            "https://space.bilibili.com/14710405/favlist?fid=123456",
            ListKind.FAVORITE,
            14710405,
            123456,
        ),
        ("https://www.bilibili.com/medialist/detail/ml123456", ListKind.FAVORITE, None, 123456),
        ("https://www.bilibili.com/list/ml123456", ListKind.FAVORITE, None, 123456),
        ("ML123456", ListKind.FAVORITE, None, 123456),
        ("https://space.bilibili.com/14710405", ListKind.SPACE, 14710405, None),
        ("https://space.bilibili.com/14710405/upload/video", ListKind.SPACE, 14710405, None),
        ("分享 https://m.bilibili.com/space/14710405。", ListKind.SPACE, 14710405, None),
        ("https://www.bilibili.com/watchlater", ListKind.WATCHLATER, None, None),
    ],
)
def test_parse_list_reference_valid(
    raw: str, kind: ListKind, mid: int | None, lid: int | None
) -> None:
    ref = parse_list_reference(raw)
    assert (ref.kind, ref.mid, ref.list_id) == (kind, mid, lid)


def test_parse_list_reference_rejections_and_short_link() -> None:
    for bad, exc_cls in (
        (f"https://www.bilibili.com/video/{BV1}", UnsupportedTargetError),
        ("https://space.bilibili.com/14710405/lists/99?type=unknown", UnsupportedTargetError),
        ("https://example.com/14710405", InvalidReferenceError),
        ("https://user:pass@space.bilibili.com/14710405/video", InvalidReferenceError),
        ("not-a-list", InvalidReferenceError),
    ):
        with pytest.raises(exc_cls):
            parse_list_reference(bad)

    seen_cookies: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_cookies.append(req.headers.get("cookie", ""))
        if req.url.host == "b23.tv":
            return httpx.Response(
                302, headers={"location": "https://space.bilibili.com/14710405/favlist?fid=888"}
            )
        return httpx.Response(200)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "secret", domain=".bilibili.com")
    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        ref = resolve_list_reference(http, "快看 https://b23.tv/abcXYZ！")
    assert ref.kind == ListKind.FAVORITE and ref.list_id == 888 and seen_cookies == [""]


def test_render_batch_manifest_round_trip_and_sanitization(tmp_path: Path) -> None:
    vlist = VideoList(
        kind=ListKind.FAVORITE,
        source_url="https://www.bilibili.com/list/ml888",
        title="歌单\nBV1FAKE000000",
        owner_name="作者",
        list_id=888,
        total_count=5,
        truncated=True,
        items=(
            ListItem(BV1, "第一首\r\nBV1INJECTED01", 241, 1700000000, "UP1"),
            ListItem(BV2, "已失效视频", invalid=True, invalid_reason="已失效"),
            ListItem(BV3, "第三首", 3725, 1700086400, "UP3"),
        ),
    )
    rendered = render_batch_manifest(vlist, note="测试提示")
    assert (
        "\r" not in rendered and "# [已失效] 02 | 已失效视频" in rendered and "01:02:05" in rendered
    )
    manifest = tmp_path / "playlist.txt"
    manifest.write_text(rendered, encoding="utf-8", newline="\n")
    assert read_batch_file(manifest) == [BV1, BV3]


def test_list_service_all_kinds_pagination_rate_limit_and_export(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/x/web-interface/nav" in url:
            return _resp(_nav())
        if url.startswith(COLLECTION_API):
            pn = int(req.url.params["page_num"])
            archives = (
                [
                    {"bvid": BV1, "title": "视频一", "duration": 241, "pubdate": 1700000000},
                    {"bvid": BV2, "title": "视频二", "duration": 120},
                ]
                if pn == 1
                else [
                    {"bvid": BV2, "title": "重复"},
                    {"bvid": BV3, "title": "视频三", "duration": 60},
                ]
            )
            return _resp(
                {
                    "code": 0,
                    "data": {"meta": {"name": "星尘合集", "total": 3}, "archives": archives},
                }
            )
        if url.startswith(SERIES_META_API):
            return _resp({"code": -404})
        if url.startswith(SERIES_ARCHIVES_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "page": {"total": 2},
                        "archives": [
                            {"bvid": BV1, "title": "系列1"},
                            {"bvid": BV2, "title": "系列2"},
                        ],
                    },
                }
            )
        if url.startswith(FAVORITE_LIST_API):
            pn = int(req.url.params["pn"])
            medias = (
                [
                    {
                        "bvid": BV1,
                        "title": "正常视频",
                        "type": 2,
                        "attr": 0,
                        "duration": 200,
                        "pubtime": 1700000000,
                        "upper": {"name": "原UP"},
                    },
                    {
                        "bvid": BV2,
                        "title": "已失效视频",
                        "type": 2,
                        "attr": 9,
                        "upper": {"name": "原UP"},
                    },
                ]
                if pn == 1
                else [{"bvid": "", "title": "某音频", "type": 12, "attr": 0}]
            )
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "info": {
                            "title": "我的收藏",
                            "media_count": 3,
                            "upper": {"mid": 100, "name": "收藏者"},
                        },
                        "has_more": pn == 1,
                        "medias": medias,
                    },
                }
            )
        if url.startswith(WATCHLATER_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "count": 1,
                        "list": [
                            {"bvid": BV3, "title": "待看", "duration": 90, "owner": {"name": "UP3"}}
                        ],
                    },
                }
            )
        if url.startswith(SPACE_ARCHIVES_API):
            assert req.headers.get("origin") == "https://space.bilibili.com"
            assert "w_rid" in req.url.params and req.url.params.get("order_avoided") == "true"
            if int(req.url.params["pn"]) == 1:
                return _resp(
                    {
                        "code": 0,
                        "data": {
                            "page": {"count": 5},
                            "list": {
                                "vlist": [
                                    {
                                        "bvid": BV1,
                                        "title": "投稿1",
                                        "length": "04:01",
                                        "created": 1700000000,
                                        "author": "示例UP",
                                    },
                                    {
                                        "bvid": BV2,
                                        "title": "投稿2",
                                        "length": "01:02:03",
                                        "created": 1700000100,
                                        "author": "示例UP",
                                    },
                                ]
                            },
                        },
                    }
                )
            return _resp({"code": -401, "message": "blocked"})
        return httpx.Response(404)

    svc = ListService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        wbi = WbiSigner(http)

        col = svc.fetch(
            http,
            wbi,
            "https://space.bilibili.com/14710405/channel/collectiondetail?sid=99",
            ListRequest(max_items=2),
        )
        assert (
            col.title == "星尘合集" and [i.bvid for i in col.items] == [BV1, BV2] and col.truncated
        )

        ser = svc.fetch(
            http,
            wbi,
            "https://space.bilibili.com/14710405/lists/77?type=series",
            ListRequest(max_items=10),
        )
        assert ser.title == "系列 77" and len(ser.items) == 2

        wl = svc.fetch(http, wbi, "https://www.bilibili.com/watchlater", ListRequest(max_items=10))
        assert wl.title == "稍后再看" and [i.bvid for i in wl.items] == [BV3]

        fav_res = svc.export(http, wbi, "ml123456", ListRequest(output_dir=tmp_path, max_items=10))
        assert fav_res.status == TaskStatus.SUCCEEDED and read_batch_file(
            fav_res.artifacts[0].path
        ) == [BV1]
        assert fav_res.artifacts[0].metadata["invalid_count"] == 2

        space_out = tmp_path / "custom.txt"
        space_res = svc.export(
            http,
            wbi,
            "https://space.bilibili.com/14710405/video",
            ListRequest(output_file=space_out, max_items=3),
        )
        assert (
            space_res.status == TaskStatus.SUCCEEDED
            and space_res.warnings[0].code == "list_rate_limited"
        )
        assert read_batch_file(space_out) == [BV1, BV2]

        skip_res = svc.export(
            http,
            wbi,
            "https://space.bilibili.com/14710405/video",
            ListRequest(output_file=space_out, max_items=2, conflict=ConflictPolicy.SKIP),
        )
        assert skip_res.status == TaskStatus.SKIPPED and skip_res.artifacts[0].skipped
        # Explicit output_file SKIP fast-path must avoid hitting the network at all.
        with BiliHttpClient(
            transport=httpx.MockTransport(
                lambda _r: (_ for _ in ()).throw(AssertionError("unexpected network call"))
            )
        ) as offline_http:
            fast_skip = svc.export(
                offline_http,
                WbiSigner(offline_http),
                "https://space.bilibili.com/14710405/video",
                ListRequest(output_file=space_out, conflict=ConflictPolicy.SKIP),
            )
            assert fast_skip.status == TaskStatus.SKIPPED and fast_skip.artifacts[0].skipped

        with pytest.raises(ConfigError):
            svc.fetch(http, wbi, "ml123456", ListRequest(max_items=0))

        tok = CancelToken()
        tok.cancel()
        assert (
            svc.export(http, wbi, "ml123456", ListRequest(output_dir=tmp_path), cancel=tok).status
            == TaskStatus.CANCELLED
        )


def test_sdk_fetch_and_export_list_with_first_page_rate_limit(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/x/web-interface/nav" in url:
            return _resp(_nav())
        if url.startswith(FAVORITE_LIST_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "info": {"title": "SDK收藏夹", "media_count": 1},
                        "has_more": False,
                        "medias": [{"bvid": BV1, "title": "条目", "type": 2, "attr": 0}],
                    },
                }
            )
        if url.startswith(SPACE_ARCHIVES_API):
            return _resp({"code": -352})
        return httpx.Response(404)

    store = MemorySessionStore(SessionSnapshot(credential=Credential(sessdata="s", bili_jct="j")))
    with BiliClient(
        session_store=store, proxy="", transport=httpx.MockTransport(handler), page_delay=0.0
    ) as client:
        assert client.fetch_list("ml999").valid_count == 1
        assert read_batch_file(
            client.export_list("ml999", ListRequest(output_dir=tmp_path)).artifacts[0].path
        ) == [BV1]
        fail = client.export_list(
            "https://space.bilibili.com/14710405/video", ListRequest(output_dir=tmp_path)
        )
        assert (
            fail.status == TaskStatus.FAILED
            and fail.error is not None
            and fail.error.code == ErrorCode.RATE_LIMITED
        )


def test_classify_input_handles_mobile_share_commented_single_and_quotes() -> None:
    from bili_dl import classify_input
    from bili_dl.targets import extract_reference_text, parse_reference

    # Two-line mobile share text must resolve as single video/list, not batch.
    assert classify_input("【超燃教程】\nhttps://b23.tv/abc123") == "video"
    assert (
        classify_input("【合集推荐】\nhttps://space.bilibili.com/14710405/lists/99?type=season")
        == "list"
    )
    # Single-item manifest with # header comments.
    assert classify_input(f"# 合集\n{BV1}\n") == "video"
    assert parse_reference(f"# 合集\n{BV1}\n").bvid == BV1
    assert classify_input("# 收藏\nml123456\n") == "list"
    assert parse_list_reference("# 收藏\nml123456\n").list_id == 123456
    # Multi-item manifest remains batch.
    assert classify_input(f"# header\n{BV1}\n{BV2}\n") == "batch"
    # Trailing CJK / ASCII quotes and book-title marks stripped cleanly.
    for wrapped in (
        f'"https://www.bilibili.com/video/{BV1}"',
        f"《https://www.bilibili.com/video/{BV1}》",
        f"「https://www.bilibili.com/video/{BV1}」",
        f"“https://www.bilibili.com/video/{BV1}”",
    ):
        assert extract_reference_text(wrapped) == f"https://www.bilibili.com/video/{BV1}"
        assert classify_input(wrapped) == "video"


def test_list_truncated_handles_filtered_duplicates_and_mid_page_cap() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(FAVORITE_LIST_API):
            # total=3 but 1 duplicate -> reaches end naturally with 2 unique items: NOT truncated.
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "info": {"title": "去重收藏", "media_count": 3},
                        "has_more": False,
                        "medias": [
                            {"bvid": BV1, "title": "v1", "type": 2, "attr": 0},
                            {"bvid": BV1, "title": "dup", "type": 2, "attr": 0},
                            {"bvid": BV2, "title": "v2", "type": 2, "attr": 0},
                        ],
                    },
                }
            )
        if url.startswith(WATCHLATER_API):
            # total absent (None) and page has 3 items while max_items=2 -> MUST mark truncated.
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"bvid": BV1, "title": "w1"},
                            {"bvid": BV2, "title": "w2"},
                            {"bvid": BV3, "title": "w3"},
                        ],
                    },
                }
            )
        return httpx.Response(404)

    svc = ListService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        wbi = WbiSigner(http)
        fav = svc.fetch(http, wbi, "ml123456", ListRequest(max_items=10))
        assert len(fav.items) == 2 and fav.truncated is False

        wl = svc.fetch(
            http, wbi, "https://www.bilibili.com/list/watchlater", ListRequest(max_items=2)
        )
        assert len(wl.items) == 2 and wl.truncated is True
