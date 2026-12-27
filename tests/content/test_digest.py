"""Contract tests for DigestService: single-JSON metadata + subtitles + bounded comments."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.content import COMMENT_DEPTH_PRESETS, DIGEST_SCHEMA_VERSION, DigestService
from bili_dl.core import (
    AppConfig,
    ArtifactKind,
    BiliHttpClient,
    CommentDepth,
    CommentSort,
    ConfigError,
    ConflictPolicy,
    DigestFormat,
    DigestRequest,
    SessionExpiredError,
    TaskStatus,
    WbiSigner,
)

BV = "BV1ra411d7xU"
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"


def _make_comment(
    rpid: int,
    *,
    mid: int = 999,
    uname: str = "viewer",
    msg: str = "hello",
    like: int = 10,
    rcount: int = 0,
    root: int = 0,
    up_liked: bool = False,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "rpid": rpid,
        "rpid_str": str(rpid),
        "root": root,
        "root_str": str(root),
        "parent": root,
        "parent_str": str(root),
        "ctime": 1700000000 + rpid,
        "like": like,
        "rcount": rcount,
        "member": {"mid": str(mid), "uname": uname},
        "content": {"message": msg},
    }
    if up_liked:
        record["up_action"] = {"like": True}
    return record


def _build_transport(
    *,
    subtitles: list[dict[str, Any]] | None = None,
    main_pages: list[dict[str, Any]] | None = None,
    reply_pages: dict[str, list[dict[str, Any]]] | None = None,
    rate_limit_main: bool = False,
    rate_limit_reply_id: str | None = None,
    session_expired_sub: bool = False,
    seen_requests: list[str] | None = None,
) -> httpx.MockTransport:
    sub_list = (
        subtitles
        if subtitles is not None
        else [
            {
                "lan": "zh-CN",
                "lan_doc": "中文（简体）",
                "subtitle_url": "//aisubtitle.hdslb.com/bfs/subtitle/demo.json",
            }
        ]
    )
    pages = main_pages or [
        {
            "cursor": {"is_end": True, "all_count": 3},
            "top_replies": [
                _make_comment(10, mid=14710405, uname="星尘UP", msg="置顶勘误", like=99, rcount=2)
            ],
            "replies": [
                _make_comment(20, uname="热评1", msg="好听！", like=80, rcount=3, up_liked=True),
                _make_comment(30, uname="路人", msg="打卡", like=5, rcount=0),
            ],
        }
    ]
    replies_map = reply_pages or {
        "10": [
            {
                "page": {"num": 1, "size": 20, "count": 2},
                "root": _make_comment(10, mid=14710405, uname="星尘UP", msg="置顶勘误", rcount=2),
                "replies": [
                    _make_comment(101, uname="粉丝A", msg="收到", root=10, like=12),
                    _make_comment(
                        102, mid=14710405, uname="星尘UP", msg="补充一条", root=10, like=20
                    ),
                ],
            }
        ],
        "20": [
            {
                "page": {"num": 1, "size": 20, "count": 3},
                "root": _make_comment(20, uname="热评1", msg="好听！", rcount=3),
                "replies": [
                    _make_comment(201, uname="路人B", msg="确实", root=20, like=4),
                    _make_comment(202, uname="路人C", msg="循环了", root=20, like=3),
                    _make_comment(203, uname="路人D", msg="+1", root=20, like=2),
                ],
            }
        ],
    }

    main_call_idx = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if seen_requests is not None:
            seen_requests.append(f"{request.url.host}{request.url.path}")
        path = request.url.path
        if path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "isLogin": True,
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{IMG_KEY}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{SUB_KEY}.png",
                        },
                    },
                },
            )
        if path == "/x/web-interface/view":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "aid": 555666,
                        "bvid": BV,
                        "title": "为燕形所囿之人",
                        "owner": {"name": "星尘UP", "mid": 14710405},
                        "tname": "原创音乐",
                        "pubdate": 1700000000,
                        "duration": 241,
                        "desc": "曲绘简介",
                        "pic": "https://i0.hdslb.com/bfs/archive/demo.jpg",
                        "stat": {"view": 120000, "like": 8800, "reply": 300},
                        "pages": [{"page": 1, "cid": 777888, "part": "正片", "duration": 241}],
                    },
                },
            )
        if path == "/x/player/wbi/v2":
            if session_expired_sub:
                return httpx.Response(200, json={"code": 0, "data": {"need_login_subtitle": True}})
            return httpx.Response(
                200, json={"code": 0, "data": {"subtitle": {"subtitles": sub_list}}}
            )
        if request.url.host == "aisubtitle.hdslb.com":
            assert "cookie" not in {k.lower() for k in request.headers}
            return httpx.Response(
                200,
                json={
                    "body": [
                        {"from": 1.256, "to": 3.5, "content": "第一行\n补充行"},
                        {"from": 10.0, "to": 12.2, "content": "第二句"},
                    ]
                },
            )
        if path == "/x/v2/reply/wbi/main":
            if rate_limit_main:
                return httpx.Response(200, json={"code": -352})
            idx = main_call_idx["n"]
            main_call_idx["n"] += 1
            return httpx.Response(200, json={"code": 0, "data": pages[min(idx, len(pages) - 1)]})
        if path == "/x/v2/reply/reply":
            root_id = request.url.params["root"]
            pn = int(request.url.params["pn"])
            if rate_limit_reply_id == root_id:
                return httpx.Response(412, text="risk control")
            rlist = replies_map.get(root_id, [])
            if pn <= len(rlist):
                return httpx.Response(200, json={"code": 0, "data": rlist[pn - 1]})
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "page": {"num": pn, "size": 20, "count": 0},
                        "root": _make_comment(int(root_id)),
                        "replies": [],
                    },
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_digest_standard_builds_single_structured_json_with_up_and_pinned_markers(
    tmp_path: Path,
) -> None:
    seen: list[str] = []
    with BiliHttpClient(
        proxy="", cookies={"SESSDATA": "secret"}, transport=_build_transport(seen_requests=seen)
    ) as http:
        signer = WbiSigner(http)
        svc = DigestService(AppConfig(), page_delay=0.0)
        res = svc.download(http, signer, BV, DigestRequest(output_dir=tmp_path))

    assert res.status == TaskStatus.SUCCEEDED
    assert len(res.artifacts) == 1
    art = res.artifacts[0]
    assert art.kind == ArtifactKind.DIGEST
    assert art.path.name == f"为燕形所囿之人 [{BV}].md"
    assert art.metadata == {
        "format": "md",
        "subtitle_tracks": 1,
        "comments_fetched": 3,
        "comment_depth": "standard",
    }

    md_text = art.path.read_text(encoding="utf-8")
    assert "# 为燕形所囿之人" in md_text
    assert "up: 星尘UP (mid: 14710405)" in md_text
    assert "## Subtitles (P1 · zh-CN)" in md_text
    assert "[00:01] 第一行 补充行" in md_text
    assert "[00:10] 第二句" in md_text
    assert "- [置顶][UP] 星尘UP (赞99," in md_text
    assert "  - [UP] 星尘UP (赞20," in md_text
    assert "- [UP赞] 热评1 (赞80," in md_text

    # Standard indented JSON format is also available on demand
    with BiliHttpClient(
        proxy="", cookies={"SESSDATA": "secret"}, transport=_build_transport()
    ) as http:
        res_json = DigestService(AppConfig(), page_delay=0.0).download(
            http,
            WbiSigner(http),
            BV,
            DigestRequest(output_dir=tmp_path, output_format=DigestFormat.JSON),
        )
    assert res_json.status == TaskStatus.SUCCEEDED
    assert res_json.artifacts[0].path.name == f"为燕形所囿之人 [{BV}].digest.json"
    raw_json = res_json.artifacts[0].path.read_text(encoding="utf-8")
    assert "\n" in raw_json.strip()
    data = json.loads(raw_json)
    assert data["schema_version"] == DIGEST_SCHEMA_VERSION
    assert data["video"]["bvid"] == BV
    assert data["video"]["owner"] == {"name": "星尘UP", "mid": 14710405}
    assert data["video"]["stats"]["view"] == 120000

    assert data["subtitles"]["status"] == "ok"
    assert data["subtitles"]["tracks"][0]["lines"] == ["00:01 第一行 补充行", "00:10 第二句"]

    comments = data["comments"]
    assert comments["status"] == "ok"
    assert comments["depth"] == "standard"
    assert comments["sort"] == "hot"
    assert comments["fetched"] == 3
    assert comments["truncated"] is False

    pinned_item = comments["items"][0]
    assert pinned_item["id"] == "10"
    assert pinned_item["is_up"] is True
    assert pinned_item["pinned"] is True
    assert len(pinned_item["replies"]) == 2
    assert pinned_item["replies"][1]["is_up"] is True

    hot_item = comments["items"][1]
    assert hot_item["up_liked"] is True
    assert len(hot_item["replies"]) == 3

    no_reply_item = comments["items"][2]
    assert "replies" not in no_reply_item


def test_digest_comment_depth_none_and_brief_avoid_unnecessary_requests() -> None:
    seen_none: list[str] = []
    with BiliHttpClient(proxy="", transport=_build_transport(seen_requests=seen_none)) as http:
        digest = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest(comment_depth=CommentDepth.NONE)
        )
    assert digest.warnings == ()
    assert digest.payload["comments"] == {"status": "disabled", "depth": "none", "items": []}
    assert not any("/x/v2/reply/" in req for req in seen_none)

    seen_brief: list[str] = []
    with BiliHttpClient(proxy="", transport=_build_transport(seen_requests=seen_brief)) as http:
        digest_b = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest(comment_depth=CommentDepth.BRIEF)
        )
    assert digest_b.payload["comments"]["depth"] == "brief"
    assert digest_b.payload["comments"]["fetched"] == 3
    assert all("replies" not in item for item in digest_b.payload["comments"]["items"])
    assert not any("/x/v2/reply/reply" in req for req in seen_brief)


def test_digest_respects_preset_budgets_and_missing_subtitles() -> None:
    assert COMMENT_DEPTH_PRESETS[CommentDepth.STANDARD].max_comments == 20
    assert COMMENT_DEPTH_PRESETS[CommentDepth.DEEP].max_comments == 50

    main_pages = [
        {
            "cursor": {
                "is_end": False,
                "all_count": 100,
                "pagination_reply": {"next_offset": "p2"},
            },
            "replies": [
                _make_comment(i, uname=f"u{i}", msg=f"m{i}", like=100 - i, rcount=8)
                for i in range(1, 26)
            ],
        }
    ]
    reply_pages = {
        str(i): [
            {
                "page": {"num": 1, "size": 20, "count": 8},
                "root": _make_comment(i, rcount=8),
                "replies": [_make_comment(i * 100 + j, root=i) for j in range(1, 9)],
            }
        ]
        for i in range(1, 26)
    }

    with BiliHttpClient(
        proxy="",
        transport=_build_transport(subtitles=[], main_pages=main_pages, reply_pages=reply_pages),
    ) as http:
        digest = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest(comment_depth=CommentDepth.STANDARD)
        )

    assert digest.warnings == ()
    assert digest.payload["subtitles"] == {"status": "unavailable", "tracks": []}
    comments = digest.payload["comments"]
    assert comments["fetched"] == 20
    assert comments["truncated"] is True
    assert comments["stopped_reason"] == "limit"
    expanded = [item for item in comments["items"] if "replies" in item]
    assert len(expanded) == 5
    assert all(len(item["replies"]) == 5 and item.get("replies_truncated") for item in expanded)


def test_digest_gracefully_aborts_on_comment_and_reply_rate_limits() -> None:
    with BiliHttpClient(proxy="", transport=_build_transport(rate_limit_main=True)) as http:
        digest = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest(comment_sort=CommentSort.HOT)
        )
    assert digest.payload["video"]["bvid"] == BV
    assert digest.payload["subtitles"]["status"] == "ok"
    assert digest.payload["comments"]["status"] == "rate_limited"
    assert digest.payload["comments"]["stopped_reason"] == "rate_limited"
    assert any(w.code == "comment_rate_limited" for w in digest.warnings)

    with BiliHttpClient(proxy="", transport=_build_transport(rate_limit_reply_id="20")) as http:
        digest2 = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest()
        )
    assert digest2.payload["comments"]["status"] == "partial"
    assert digest2.payload["comments"]["stopped_reason"] == "rate_limited"
    assert len(digest2.payload["comments"]["items"][0]["replies"]) == 2
    assert "replies" not in digest2.payload["comments"]["items"][1]
    assert any(w.code == "comment_rate_limited" for w in digest2.warnings)


def test_digest_conflict_skip_invalid_limit_and_session_expired(tmp_path: Path) -> None:
    svc = DigestService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(proxy="", transport=_build_transport()) as http:
        signer = WbiSigner(http)
        with pytest.raises(ConfigError):
            svc.build(http, signer, BV, DigestRequest(comment_limit=-1))

        r1 = svc.download(http, signer, BV, DigestRequest(output_dir=tmp_path))
        assert r1.status == TaskStatus.SUCCEEDED
        assert r1.artifacts[0].path.suffix == ".md"
        r2 = svc.download(
            http, signer, BV, DigestRequest(output_dir=tmp_path, conflict=ConflictPolicy.SKIP)
        )
        assert r2.status == TaskStatus.SKIPPED and r2.artifacts[0].skipped is True

    with (
        BiliHttpClient(proxy="", transport=_build_transport(session_expired_sub=True)) as http,
        pytest.raises(SessionExpiredError),
    ):
        svc.build(http, WbiSigner(http), BV, DigestRequest())


def test_digest_exact_reply_limit_not_marked_truncated() -> None:
    main_pages = [
        {
            "cursor": {"is_end": True, "all_count": 1, "pagination_reply": {}},
            "replies": [_make_comment(10, uname="u", msg="热评", like=100, rcount=5)],
        }
    ]
    reply_pages = {
        "10": [
            {
                "page": {"num": 1, "size": 20, "count": 5},
                "root": _make_comment(10, rcount=5),
                "replies": [_make_comment(100 + j, root=10) for j in range(1, 6)],
            }
        ]
    }
    with BiliHttpClient(
        proxy="",
        transport=_build_transport(subtitles=[], main_pages=main_pages, reply_pages=reply_pages),
    ) as http:
        digest = DigestService(AppConfig(), page_delay=0.0).build(
            http, WbiSigner(http), BV, DigestRequest(comment_depth=CommentDepth.STANDARD)
        )

    item = digest.payload["comments"]["items"][0]
    assert len(item["replies"]) == 5
    assert "replies_truncated" not in item


def test_digest_rejects_excessive_or_non_int_comment_limit() -> None:
    from bili_dl.content.digest import MAX_DIGEST_COMMENT_LIMIT
    from bili_dl.core.errors import ConfigError

    svc = DigestService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(proxy="", transport=_build_transport()) as http:
        with pytest.raises(ConfigError):
            svc.build(
                http,
                WbiSigner(http),
                BV,
                DigestRequest(comment_limit=MAX_DIGEST_COMMENT_LIMIT + 1),
            )
        with pytest.raises(ConfigError):
            svc.build(
                http,
                WbiSigner(http),
                BV,
                DigestRequest(comment_limit=1.5),  # type: ignore[arg-type]
            )
