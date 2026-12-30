"""Unit and protocol tests for unified query scope parsing, SearchService, and manifest export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl import (
    GLOBAL_SCOPE,
    BiliClient,
    CancelToken,
    CollectionItem,
    ConfigError,
    ConflictPolicy,
    Credential,
    InvalidReferenceError,
    MemorySessionStore,
    NotLoggedInError,
    QueryScope,
    RateLimitedError,
    ScopeKind,
    SearchRequest,
    SearchResult,
    SearchSort,
    SearchType,
    SessionSnapshot,
    TaskStatus,
    UnsupportedTargetError,
    UserItem,
    VideoItem,
    classify_input,
    parse_scope,
    read_batch_manifest,
    render_search_manifest,
)
from bili_dl.content.search import (
    COLLECTION_API,
    FAVORITE_LIST_API,
    GLOBAL_SEARCH_API,
    SERIES_ARCHIVES_API,
    SERIES_META_API,
    SPACE_ARCHIVES_API,
    SPACE_SEASONS_SERIES_API,
    WATCHLATER_API,
    SearchService,
)
from bili_dl.core import AppConfig, BiliHttpClient, PathsConfig, WbiSigner
from bili_dl.core.http import FINGER_SPI_API
from bili_dl.targets import extract_reference_text, parse_reference, read_batch_file, resolve_scope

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


def _spi() -> dict[str, Any]:
    return {"code": 0, "data": {"b_3": "MOCK-BUVID3-1234", "b_4": "MOCK-BUVID4-5678"}}


@pytest.mark.parametrize(
    ("raw", "kind", "mid", "lid", "default_type"),
    [
        (
            "https://space.bilibili.com/202224425/lists?sid=8942017",
            ScopeKind.COLLECTION,
            202224425,
            8942017,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/202224425/lists?sid=8942017&type=series",
            ScopeKind.SERIES,
            202224425,
            8942017,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/202224425/lists",
            ScopeKind.SPACE,
            202224425,
            None,
            SearchType.COLLECTION,
        ),
        (
            "https://space.bilibili.com/14710405/channel/collectiondetail?sid=99",
            ScopeKind.COLLECTION,
            14710405,
            99,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/14710405/lists/99?type=season",
            ScopeKind.COLLECTION,
            14710405,
            99,
            SearchType.VIDEO,
        ),
        (
            "https://www.bilibili.com/list/14710405?sid=99&desc=1",
            ScopeKind.COLLECTION,
            14710405,
            99,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/14710405/channel/seriesdetail?sid=77",
            ScopeKind.SERIES,
            14710405,
            77,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/14710405/lists/77?type=series",
            ScopeKind.SERIES,
            14710405,
            77,
            SearchType.VIDEO,
        ),
        (
            "https://space.bilibili.com/14710405/favlist?fid=123456",
            ScopeKind.FAVORITE,
            14710405,
            123456,
            SearchType.VIDEO,
        ),
        (
            "https://www.bilibili.com/medialist/detail/ml123456",
            ScopeKind.FAVORITE,
            None,
            123456,
            SearchType.VIDEO,
        ),
        (
            "https://www.bilibili.com/list/ml123456",
            ScopeKind.FAVORITE,
            None,
            123456,
            SearchType.VIDEO,
        ),
        ("ML123456", ScopeKind.FAVORITE, None, 123456, SearchType.VIDEO),
        ("https://space.bilibili.com/14710405", ScopeKind.SPACE, 14710405, None, SearchType.VIDEO),
        (
            "https://space.bilibili.com/14710405/upload/video",
            ScopeKind.SPACE,
            14710405,
            None,
            SearchType.VIDEO,
        ),
        (
            "分享 https://m.bilibili.com/space/14710405。",
            ScopeKind.SPACE,
            14710405,
            None,
            SearchType.VIDEO,
        ),
        ("https://www.bilibili.com/watchlater", ScopeKind.WATCHLATER, None, None, SearchType.VIDEO),
        ("watchlater", ScopeKind.WATCHLATER, None, None, SearchType.VIDEO),
    ],
)
def test_parse_scope_valid_and_normalization(
    raw: str, kind: ScopeKind, mid: int | None, lid: int | None, default_type: SearchType
) -> None:
    scope = parse_scope(raw)
    assert (scope.kind, scope.mid, scope.list_id, scope.default_type) == (
        kind,
        mid,
        lid,
        default_type,
    )

    # All collection/series URL variants normalize to one canonical lists/<id>?type=... URL.
    if kind in {ScopeKind.COLLECTION, ScopeKind.SERIES}:
        assert scope.canonical_url.startswith(f"https://space.bilibili.com/{mid}/lists/{lid}?type=")


def test_parse_scope_bare_uid_rejections_and_short_link() -> None:
    uid_scope = parse_scope("202224425", allow_bare_uid=True)
    assert uid_scope.kind == ScopeKind.SPACE and uid_scope.mid == 202224425

    for bad, exc_cls in (
        ("202224425", InvalidReferenceError),
        (f"https://www.bilibili.com/video/{BV1}", UnsupportedTargetError),
        ("https://space.bilibili.com/14710405/lists/99?type=unknown", UnsupportedTargetError),
        (
            "https://space.bilibili.com/14710405/favlist?fid=99&ftype=collect",
            UnsupportedTargetError,
        ),
        ("https://example.com/14710405", InvalidReferenceError),
        ("https://user:pass@space.bilibili.com/14710405/video", InvalidReferenceError),
        ("not-a-scope", InvalidReferenceError),
    ):
        with pytest.raises(exc_cls):
            parse_scope(bad)

    seen_cookies: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_cookies.append(req.headers.get("cookie", ""))
        if req.url.host == "b23.tv":
            return httpx.Response(
                302, headers={"location": "https://space.bilibili.com/202224425/lists?sid=8942017"}
            )
        return httpx.Response(200)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "secret", domain=".bilibili.com")
    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        scope = resolve_scope(http, "快看 https://b23.tv/abcXYZ！")
    assert scope.kind == ScopeKind.COLLECTION and scope.list_id == 8942017 and seen_cookies == [""]


def test_render_search_manifest_subdir_and_sanitization(tmp_path: Path) -> None:
    col_result = SearchResult(
        scope=QueryScope(
            kind=ScopeKind.COLLECTION,
            canonical_url="https://space.bilibili.com/202224425/lists/8942017?type=season",
            mid=202224425,
            list_id=8942017,
        ),
        result_kind=SearchType.VIDEO,
        keyword="",
        sort=SearchSort.DEFAULT,
        title="合集·课程\nBV1FAKE000000",
        owner_name="作者",
        total_count=5,
        truncated=True,
        items=(
            VideoItem(
                BV1, "第一讲\r\nBV1INJECTED01", "UP1", duration_seconds=241, pubdate=1700000000
            ),
            VideoItem(BV2, "已失效视频", invalid=True, invalid_reason="已失效"),
            VideoItem(BV3, "第三讲", "UP3", duration_seconds=3725, pubdate=1700086400),
        ),
    )
    rendered = render_search_manifest(col_result, note="测试提示")
    assert "\r" not in rendered
    assert "# @dir: 课程 BV1FAKE000000" in rendered
    assert "# [已失效] 02 | 已失效视频" in rendered and "01:02:05" in rendered
    manifest_path = tmp_path / "playlist.txt"
    manifest_path.write_text(rendered, encoding="utf-8", newline="\n")
    parsed = read_batch_manifest(manifest_path)
    assert parsed.targets == (BV1, BV3)
    assert parsed.subdir == "课程 BV1FAKE000000"

    # Global search and watchlater MUST NOT emit # @dir:
    global_res = SearchResult(
        scope=GLOBAL_SCOPE,
        result_kind=SearchType.VIDEO,
        keyword="test",
        sort=SearchSort.DEFAULT,
        title="全站搜索：test",
        items=(VideoItem(BV1, "结果1"),),
    )
    assert "# @dir:" not in global_res.to_manifest()

    # Non-video search results cannot render a batch manifest.
    user_res = SearchResult(
        scope=GLOBAL_SCOPE,
        result_kind=SearchType.USER,
        keyword="up",
        sort=SearchSort.DEFAULT,
        title="UP 主搜索：up",
        items=(UserItem(mid=1, uname="UP"),),
    )
    with pytest.raises(ConfigError):
        user_res.to_manifest()


def test_global_video_user_search_device_cookies_and_v_voucher() -> None:
    spi_calls = 0
    seen_search_cookies: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal spi_calls
        url = str(req.url)
        if url.startswith(FINGER_SPI_API):
            spi_calls += 1
            return _resp(_spi())
        if "/x/web-interface/nav" in url:
            return _resp(_nav())
        if url.startswith(GLOBAL_SEARCH_API):
            seen_search_cookies.append(req.headers.get("cookie", ""))
            st = req.url.params.get("search_type")
            kw = req.url.params.get("keyword")
            if kw == "trigger_voucher":
                return _resp({"code": 0, "data": {"v_voucher": "voucher_xyz", "result": None}})
            if st == "video":
                return _resp(
                    {
                        "code": 0,
                        "data": {
                            "numResults": 2,
                            "numPages": 1,
                            "result": [
                                {
                                    "bvid": BV1,
                                    "title": '<em class="keyword">生成式</em>软件&amp;工程',
                                    "author": "绿导师",
                                    "mid": 202224425,
                                    "duration": "67:6",
                                    "pubdate": 1700000000,
                                    "play": 12345,
                                    "pic": "//i2.hdslb.com/bfs/archive/a.jpg",
                                }
                            ],
                        },
                    }
                )
            if st == "bili_user":
                assert req.url.params.get("order_sort") == "0"
                assert req.url.params.get("user_type") == "0"
                assert req.url.params.get("web_location") == "1430654"
                assert req.url.params.get("order") == "fans"
                return _resp(
                    {
                        "code": 0,
                        "data": {
                            "numResults": 1,
                            "numPages": 1,
                            "result": [
                                {
                                    "mid": 202224425,
                                    "uname": '<em class="keyword">绿导师</em>原谅你了',
                                    "fans": 99999,
                                    "videos": 88,
                                    "usign": "NJU CS",
                                    "upic": "//i1.hdslb.com/bfs/face/u.jpg",
                                    "official_verify": {"desc": "高校教师"},
                                }
                            ],
                        },
                    }
                )
        return httpx.Response(404)

    # Works anonymously via BiliClient without session.json (hydrating buvid3/buvid4/b_nut in memory)
    with BiliClient(
        session_store=MemorySessionStore(None),
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        vres = client.search(SearchRequest(keyword="生成式软件工程", sort=SearchSort.VIEWS))
        assert spi_calls == 1
        assert "buvid3=MOCK-BUVID3-1234" in seen_search_cookies[0]
        assert "b_nut=" in seen_search_cookies[0]
        assert len(vres.items) == 1
        v0 = vres.items[0]
        assert isinstance(v0, VideoItem)
        assert v0.title == "生成式软件&工程"
        assert v0.duration_seconds == 67 * 60 + 6
        assert v0.cover_url == "https://i2.hdslb.com/bfs/archive/a.jpg"

        ures = client.search(
            SearchRequest(keyword="绿导师", search_type=SearchType.USER, sort=SearchSort.VIEWS)
        )
        assert spi_calls == 1  # idempotent hydration
        assert len(ures.items) == 1
        u0 = ures.items[0]
        assert isinstance(u0, UserItem)
        assert u0.mid == 202224425 and u0.uname == "绿导师原谅你了"
        assert u0.avatar_url == "https://i1.hdslb.com/bfs/face/u.jpg"
        assert u0.collections_url == "https://space.bilibili.com/202224425/lists"

        # Silent v_voucher MUST raise RateLimitedError rather than returning 0 items
        with pytest.raises(RateLimitedError, match="v_voucher"):
            client.search(SearchRequest(keyword="trigger_voucher"))

        # Space video & watchlater strictly require login when anonymous
        with pytest.raises(NotLoggedInError):
            client.search(SearchRequest(scope="202224425", search_type=SearchType.VIDEO))
        with pytest.raises(NotLoggedInError):
            client.search(SearchRequest(scope="watchlater"))


def test_search_service_all_scopes_local_filter_truncation_and_export(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/x/web-interface/nav" in url:
            return _resp(_nav())
        if url.startswith(SPACE_SEASONS_SERIES_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "items_lists": {
                            "page": {"total": 2},
                            "seasons_list": [
                                {
                                    "meta": {
                                        "season_id": 8942017,
                                        "name": "合集·[连载] 生成式软件工程",
                                        "title": "[连载] 生成式软件工程",
                                        "total": 19,
                                        "cover": "https://archive.biliimg.com/bfs/archive/c.jpg",
                                    }
                                }
                            ],
                            "series_list": [
                                {
                                    "meta": {
                                        "series_id": 77,
                                        "name": "操作系统系列",
                                        "total": 10,
                                        "cover": "//archive.biliimg.com/bfs/archive/s.jpg",
                                    }
                                }
                            ],
                        }
                    },
                }
            )
        if url.startswith(COLLECTION_API):
            pn = int(req.url.params["page_num"])
            archives = (
                [
                    {"bvid": BV1, "title": "第一讲 导论", "duration": 241, "pubdate": 1700000000},
                    {"bvid": BV2, "title": "第二讲 Agent 架构", "duration": 120},
                ]
                if pn == 1
                else [
                    {"bvid": BV2, "title": "重复"},
                    {"bvid": BV3, "title": "第三讲 测试", "duration": 60},
                ]
            )
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "meta": {"name": "合集·南京大学课程", "total": 3},
                        "archives": archives,
                    },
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
            kw = req.url.params.get("keyword", "")
            if kw == "不存在":
                return _resp(
                    {
                        "code": 0,
                        "data": {
                            "info": {"title": "我的收藏", "media_count": 0},
                            "has_more": False,
                            "medias": [],
                        },
                    }
                )
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "info": {
                            "title": "我的收藏",
                            "media_count": 2,
                            "upper": {"mid": 100, "name": "收藏者"},
                        },
                        "has_more": False,
                        "medias": [
                            {
                                "bvid": BV1,
                                "title": "正常视频",
                                "type": 2,
                                "attr": 0,
                                "duration": 200,
                                "upper": {"name": "原UP"},
                            },
                            {
                                "bvid": BV2,
                                "title": "已失效视频",
                                "type": 2,
                                "attr": 9,
                                "upper": {"name": "原UP"},
                            },
                        ],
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
                            {
                                "bvid": BV3,
                                "title": "待看视频",
                                "duration": 90,
                                "owner": {"name": "UP3"},
                            }
                        ],
                    },
                }
            )
        if url.startswith(SPACE_ARCHIVES_API):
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

    doc_dir = tmp_path / "docs"
    cfg = AppConfig(paths=PathsConfig(doc_dir=doc_dir))
    store = MemorySessionStore(SessionSnapshot(credential=Credential(sessdata="s", bili_jct="j")))
    with BiliClient(
        config=cfg,
        session_store=store,
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        # 1. UP collections overview (/lists defaults to SearchType.COLLECTION)
        cols = client.search(SearchRequest(scope="https://space.bilibili.com/202224425/lists"))
        assert cols.result_kind == SearchType.COLLECTION and len(cols.items) == 2
        c0 = cols.items[0]
        assert isinstance(c0, CollectionItem)
        assert c0.title == "[连载] 生成式软件工程"
        assert c0.cover_url == "https://archive.biliimg.com/bfs/archive/c.jpg"

        # 2. Collection local keyword filter & stripped "合集·" title
        col_filtered = client.search(
            SearchRequest(
                scope="https://space.bilibili.com/202224425/lists?sid=8942017",
                keyword="agent",
            )
        )
        assert col_filtered.title == "南京大学课程"
        assert [i.bvid for i in col_filtered.items if isinstance(i, VideoItem)] == [BV2]

        # 3. Favorite server-side keyword filter
        fav_empty = client.search(SearchRequest(scope="ml123456", keyword="不存在"))
        assert len(fav_empty.items) == 0

        # 4. Export manifest defaults into DOC bucket with # @dir:
        fav_exp = client.export_search(SearchRequest(scope="ml123456"))
        assert fav_exp.status == TaskStatus.SUCCEEDED
        assert fav_exp.artifacts[0].path.parent == doc_dir
        parsed_fav = read_batch_manifest(fav_exp.artifacts[0].path)
        assert parsed_fav.targets == (BV1,) and parsed_fav.subdir == "我的收藏"

        # 5. Second-page rate limit keeps page-1 items and emits search_rate_limited warning
        space_out = tmp_path / "custom.txt"
        space_exp = client.export_search(
            SearchRequest(
                scope="https://space.bilibili.com/14710405/video",
                output_file=space_out,
                max_items=3,
            )
        )
        assert space_exp.status == TaskStatus.SUCCEEDED
        assert space_exp.warnings[0].code == "search_rate_limited"
        assert read_batch_file(space_out) == [BV1, BV2]

        # 6. Explicit output_file SKIP fast-path
        skip_exp = client.export_search(
            SearchRequest(
                scope="https://space.bilibili.com/14710405/video",
                output_file=space_out,
                conflict=ConflictPolicy.SKIP,
            )
        )
        assert skip_exp.status == TaskStatus.SKIPPED and skip_exp.artifacts[0].skipped

        # 7. Validation errors & cancellation
        with pytest.raises(ConfigError):
            client.search(SearchRequest(keyword=""))
        with pytest.raises(ConfigError):
            client.search(
                SearchRequest(
                    scope="https://space.bilibili.com/202224425/lists?sid=8942017",
                    sort=SearchSort.VIEWS,
                )
            )
        tok = CancelToken()
        tok.cancel()
        assert (
            client.export_search(SearchRequest(scope="ml123456"), cancel=tok).status
            == TaskStatus.CANCELLED
        )


def test_local_filter_emits_rate_limit_or_cap_warning_distinctly() -> None:
    def rate_limit_handler(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(COLLECTION_API):
            pn = int(req.url.params["page_num"])
            if pn == 1:
                return _resp(
                    {
                        "code": 0,
                        "data": {
                            "meta": {"name": "超大合集", "total": 5000},
                            "archives": [{"bvid": BV1, "title": "目标课程"}],
                        },
                    }
                )
            return _resp({"code": -352, "message": "rate limited"})
        return httpx.Response(404)

    svc = SearchService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(rate_limit_handler)) as http:
        res = svc.search(
            http,
            WbiSigner(http),
            SearchRequest(
                scope="https://space.bilibili.com/202224425/lists?sid=8942017",
                keyword="目标",
                max_items=10,
            ),
        )
    codes = [w.code for w in res.warnings]
    assert codes == ["search_rate_limited"]
    assert res.truncated is True

    # Genuine page-cap truncation emits search_local_filter_truncated
    def endless_handler(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(COLLECTION_API):
            pn = int(req.url.params["page_num"])
            bvid = f"BV1{pn:09d}"
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "meta": {"name": "无尽合集", "total": 99999},
                        "archives": [{"bvid": bvid, "title": f"视频{pn}"}],
                    },
                }
            )
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(endless_handler)) as http:
        capped = svc.search(
            http,
            WbiSigner(http),
            SearchRequest(
                scope="https://space.bilibili.com/202224425/lists?sid=8942017",
                keyword="视频1",
                max_items=10,
            ),
        )
    assert "search_local_filter_truncated" in [w.code for w in capped.warnings]
    assert capped.truncated is True


def test_device_cookie_hydration_retries_after_transient_failure() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        if str(req.url).startswith(FINGER_SPI_API):
            calls += 1
            if calls == 1:
                return httpx.Response(503)
            return _resp({"code": 0, "data": {"b_3": "recovered-b3", "b_4": "recovered-b4"}})
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        http.ensure_device_cookies()
        assert not http.cookies.get("buvid3")
        http.ensure_device_cookies()
        assert http.cookies.get("buvid3") == "recovered-b3"
        assert http.cookies.get("buvid4") == "recovered-b4"
        assert calls == 2
        # Third call short-circuits without hitting finger/spi again
        http.ensure_device_cookies()
        assert calls == 2


def test_public_search_falls_back_to_anonymous_when_local_session_expired(
    tmp_path: Path,
) -> None:
    from bili_dl.core.errors import SessionExpiredError

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/x/web-interface/nav" in url:
            if req.headers.get("cookie") and "SESSDATA=" in req.headers.get("cookie", ""):
                return _resp({"code": -101, "message": "账号未登录"})
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                        }
                    },
                }
            )
        if url.startswith(FINGER_SPI_API):
            return _resp({"code": 0, "data": {"b_3": "anon-b3", "b_4": "anon-b4"}})
        if url.startswith(GLOBAL_SEARCH_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "numResults": 1,
                        "numPages": 1,
                        "result": [{"bvid": BV1, "title": "公开视频", "author": "UP"}],
                    },
                }
            )
        return httpx.Response(404)

    cfg = AppConfig(paths=PathsConfig(doc_dir=tmp_path / "docs"))
    expired_store = MemorySessionStore(
        SessionSnapshot(
            credential=Credential(sessdata="expired", bili_jct="j", dedeuserid="1"),
            renewal=None,
        )
    )
    events: list[Any] = []
    with BiliClient(
        config=cfg,
        session_store=expired_store,
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        res = client.search(
            client.defaults.search(keyword="公开视频", max_items=5), on_event=events.append
        )
        assert res.valid_count == 1
        assert any(w.code == "auth_fallback_anonymous" for w in res.warnings)
        # Task IDs stay consistent across search events
        tids = {e.task_id for e in events}
        assert len(tids) == 1

        # Auth-required watchlater must still fail strictly with SessionExpiredError
        with pytest.raises(SessionExpiredError):
            client.search(client.defaults.search(scope="watchlater"))


def test_export_search_fails_fast_before_network_for_non_video_types(tmp_path: Path) -> None:
    network_calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        return httpx.Response(500)

    cfg = AppConfig(paths=PathsConfig(doc_dir=tmp_path / "docs"))
    with BiliClient(
        config=cfg,
        session_store=MemorySessionStore(),
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        r_user = client.export_search(
            client.defaults.search(keyword="蒋炎岩", search_type=SearchType.USER)
        )
        assert r_user.status == TaskStatus.FAILED
        assert r_user.error is not None and "仅视频检索结果" in r_user.error.message
        r_col = client.export_search(
            client.defaults.search(scope="https://space.bilibili.com/202224425/lists")
        )
        assert r_col.status == TaskStatus.FAILED
        assert network_calls == 0


def test_batch_manifest_to_text_and_size_bound(tmp_path: Path) -> None:
    from bili_dl.targets import BatchManifest, parse_batch_manifest, read_batch_manifest

    m = BatchManifest(targets=(BV1, BV2), subdir="课程\n注入")
    rendered = m.to_text()
    assert rendered.splitlines()[0] == "# @dir: 课程 注入"
    reparsed = parse_batch_manifest(rendered)
    assert reparsed == BatchManifest(targets=(BV1, BV2), subdir="课程 注入")

    oversized = tmp_path / "huge.txt"
    oversized.write_bytes(b"a" * (4 * 1024 * 1024 + 16))
    with pytest.raises(ConfigError):
        read_batch_manifest(oversized)


def test_classify_input_video_scope_batch_query_and_invalid() -> None:
    assert classify_input("【超燃教程】\nhttps://b23.tv/abc123") == "video"
    assert (
        classify_input("【合集推荐】\nhttps://space.bilibili.com/202224425/lists?sid=8942017")
        == "scope"
    )
    assert classify_input("https://space.bilibili.com/202224425/lists") == "scope"
    assert classify_input(f"# 合集\n{BV1}\n") == "video"
    assert parse_reference(f"# 合集\n{BV1}\n").bvid == BV1
    assert classify_input("# 收藏\nml123456\n") == "scope"
    assert classify_input(f"# header\n{BV1}\n{BV2}\n") == "batch"
    # Multi-line multiple scope URLs must NOT be misclassified as video batch
    assert classify_input("ml123456\nml654321\n") == "invalid"
    assert classify_input("生成式软件工程") == "query"
    assert classify_input("https://www.bilibili.com/bangumi/play/ep12345") == "invalid"
    assert classify_input("https://evil.example/?q=b23.tv") == "invalid"
    assert classify_input("   ") == "invalid"

    for wrapped in (
        f'"https://www.bilibili.com/video/{BV1}"',
        f"《https://www.bilibili.com/video/{BV1}》",
        f"「https://www.bilibili.com/video/{BV1}」",
        f"“https://www.bilibili.com/video/{BV1}”",
    ):
        assert extract_reference_text(wrapped) == f"https://www.bilibili.com/video/{BV1}"
        assert classify_input(wrapped) == "video"


def test_search_series_and_watchlater_protocol_adapters(tmp_path: Path) -> None:
    meta_should_fail = {"flag": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(SERIES_META_API):
            if meta_should_fail["flag"]:
                return httpx.Response(500)
            return _resp({"code": 0, "data": {"meta": {"name": "合集・Agent 工程系列"}}})
        if url.startswith(SERIES_ARCHIVES_API):
            assert request.url.params.get("mid") == "14710405"
            assert request.url.params.get("series_id") == "77"
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "page": {"total": 2},
                        "archives": [
                            {
                                "bvid": BV1,
                                "title": "第一讲：架构",
                                "duration": 600,
                                "pubdate": 1700000001,
                                "stat": {"view": 5000},
                            },
                            {
                                "bvid": BV2,
                                "title": "第二讲：测试",
                                "duration": 420,
                                "pubdate": 1700000002,
                                "stat": {"view": 3000},
                            },
                        ],
                    },
                }
            )
        if url.startswith(WATCHLATER_API):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "count": 3,
                        "list": [
                            {
                                "bvid": BV1,
                                "title": "Rust 异步运行时",
                                "owner": {"name": "UP1", "mid": 11},
                                "duration": 300,
                                "pubdate": 1700000003,
                                "stat": {"view": 9000},
                                "pic": "//i0.hdslb.com/bfs/archive/wl1.jpg",
                            },
                            {"bvid": "", "title": "缺失 bvid 的脏数据"},
                            {
                                "bvid": BV3,
                                "title": "Python 并发指南",
                                "owner": {"name": "UP2", "mid": 22},
                                "duration": 500,
                                "pubdate": 1700000004,
                                "stat": {"view": 12000},
                            },
                        ],
                    },
                }
            )
        if request.url.path == "/x/web-interface/nav":
            return _resp(_nav())
        raise AssertionError(f"Unexpected URL: {url}")

    cfg = AppConfig(paths=PathsConfig(doc_dir=tmp_path / "docs"))
    store = MemorySessionStore(
        SessionSnapshot(credential=Credential(sessdata="s", bili_jct="j", dedeuserid="1"))
    )
    with BiliClient(
        config=cfg,
        session_store=store,
        proxy="",
        transport=httpx.MockTransport(handler),
        page_delay=0.0,
    ) as client:
        # 1) Series adapter fetches title via SERIES_META_API and videos via SERIES_ARCHIVES_API
        series_res = client.search(
            client.defaults.search(scope="https://space.bilibili.com/14710405/lists/77?type=series")
        )
        assert series_res.title == "Agent 工程系列"
        assert series_res.valid_count == 2
        assert [it.bvid for it in series_res.items if isinstance(it, VideoItem)] == [BV1, BV2]
        assert "# @dir: Agent 工程系列" in render_search_manifest(series_res)

        # 2) Series meta failure degrades gracefully to default series title without failing fetch
        meta_should_fail["flag"] = True
        series_fallback = client.search(
            client.defaults.search(scope="https://space.bilibili.com/14710405/lists/77?type=series")
        )
        assert series_fallback.title == "系列 77" and series_fallback.valid_count == 2

        # 3) Watchlater adapter filters malformed entries and supports local keyword filtering
        wl_all = client.search(client.defaults.search(scope="watchlater"))
        assert wl_all.valid_count == 2 and wl_all.total_count == 3
        wl_filtered = client.search(client.defaults.search(scope="watchlater", keyword="Python"))
        assert [it.bvid for it in wl_filtered.items if isinstance(it, VideoItem)] == [BV3]
