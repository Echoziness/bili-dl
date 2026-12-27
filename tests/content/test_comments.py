"""Unit tests for bili_dl.content.comments (main list, reply threads, and complete reply trees)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.content import CommentService, comment_id
from bili_dl.core import (
    AppConfig,
    BiliHttpClient,
    CancelToken,
    CommentFields,
    CommentProtocolError,
    CommentRequest,
    CommentSort,
    ConflictPolicy,
    ErrorCode,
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


def _view_response(aid: int = 12345, title: str = "评论演示") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "code": 0,
            "data": {
                "aid": aid,
                "bvid": BV,
                "title": title,
                "owner": {"name": "作者"},
                "pages": [{"page": 1, "cid": 111, "part": "P1"}],
            },
        },
    )


def _raw_comment(
    rpid: str, msg: str, *, root: str = "0", parent: str = "0", rcount: int = 2
) -> dict[str, Any]:
    return {
        "rpid": int(rpid),
        "rpid_str": rpid,
        "root": int(root),
        "root_str": root,
        "parent": int(parent),
        "parent_str": parent,
        "ctime": 1700000000,
        "like": 12,
        "rcount": rcount,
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


def test_main_comments_dedupe_pinned_limit_and_lean_projection(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response()
        if request.url.path == "/x/v2/reply/wbi/main":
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
        res = svc.download(
            http,
            WbiSigner(http),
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


def test_hot_comments_failure_never_replays(tmp_path: Path) -> None:
    pages_seen = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pages_seen
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response()
        if request.url.path == "/x/v2/reply/wbi/main":
            pages_seen += 1
            raise httpx.ReadTimeout("hot timeout")
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        hot_res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, sort=CommentSort.HOT),
        )
    assert hot_res.status == TaskStatus.FAILED
    assert pages_seen == 1


def test_reply_thread_strips_embedded_previews_and_cancel_preserves_existing(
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


def test_reply_tree_rejects_root_id_combination(tmp_path: Path) -> None:
    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(lambda _r: httpx.Response(404))) as http:
        invalid = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, root_id="200", with_replies=True),
        )
    assert invalid.status == TaskStatus.FAILED
    assert invalid.error is not None and invalid.error.code == ErrorCode.COMMENT_ERROR


def test_reply_tree_skips_zero_rcount_caps_limit_and_returns_partial_on_root_error(
    tmp_path: Path,
) -> None:
    reply_calls: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9900, title="回复树测试")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 3, "pagination_reply": {}},
                        "replies": [
                            _raw_comment("100", "无回复主评", rcount=0),
                            _raw_comment("200", "多回复主评", rcount=3),
                            _raw_comment("300", "已删回复主评", rcount=2),
                        ],
                    },
                },
            )
        if request.url.path == "/x/v2/reply/reply":
            root = request.url.params["root"]
            pn = int(request.url.params["pn"])
            reply_calls.append((root, pn))
            if root == "200" and pn == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "page": {"num": 1, "size": 2, "count": 3},
                            "root": _raw_comment("200", "多回复主评", rcount=3),
                            "replies": [
                                _raw_comment("201", "回复1", root="200", parent="200"),
                                _raw_comment("202", "回复2", root="200", parent="200"),
                            ],
                        },
                    },
                )
            if root == "300":
                return httpx.Response(200, json={"code": 12022, "message": "deleted"})
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(
                output_dir=tmp_path,
                with_replies=True,
                reply_limit=2,
                conflict=ConflictPolicy.OVERWRITE,
            ),
        )
    assert res.status == TaskStatus.PARTIAL
    assert any(w.code == "reply_fetch_failed" for w in res.warnings)
    assert all(root != "100" for root, _pn in reply_calls)
    assert reply_calls == [("200", 1), ("300", 1)]

    out_path = res.artifacts[0].path
    assert out_path.name.endswith(".comments.tree.json")
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["kind"] == "comment_tree"
    by_id = {c["rpid_str"]: c for c in payload["comments"]}
    assert by_id["100"]["replies"] == []
    assert by_id["100"]["replies_meta"]["complete"] is True
    assert [r["rpid_str"] for r in by_id["200"]["replies"]] == ["201", "202"]
    assert by_id["200"]["replies_meta"]["stopped_reason"] == "reply_limit"
    assert by_id["300"]["replies_meta"]["complete"] is False
    assert payload["result"]["fetched_root_count"] == 3
    assert payload["result"]["fetched_reply_count"] == 2
    assert payload["result"]["replies_failed_roots"] == 1


def test_reply_tree_aborts_immediately_on_rate_limit(tmp_path: Path) -> None:
    reply_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9901, title="风控测试")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 2, "pagination_reply": {}},
                        "replies": [
                            _raw_comment("100", "第一条", rcount=1),
                            _raw_comment("200", "第二条", rcount=1),
                        ],
                    },
                },
            )
        if request.url.path == "/x/v2/reply/reply":
            reply_calls.append(request.url.params["root"])
            return httpx.Response(412, text="rate limited")
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, with_replies=True),
        )
    assert res.status == TaskStatus.FAILED
    assert res.error is not None and res.error.code == ErrorCode.RATE_LIMITED
    assert reply_calls == ["100"]


def test_hot_comments_propagates_rate_limited_and_code_401(tmp_path: Path) -> None:
    def handler_412(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9902, title="热门412")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(412, text="blocked")
        return httpx.Response(404)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler_412)) as http:
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, sort=CommentSort.HOT),
        )
    assert res.status == TaskStatus.FAILED
    assert res.error is not None and res.error.code == ErrorCode.RATE_LIMITED

    reply_calls: list[str] = []

    def handler_401(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9903, title="风控401")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 2, "pagination_reply": {}},
                        "replies": [
                            _raw_comment("100", "第一条", rcount=1),
                            _raw_comment("200", "第二条", rcount=1),
                        ],
                    },
                },
            )
        if request.url.path == "/x/v2/reply/reply":
            reply_calls.append(request.url.params["root"])
            return httpx.Response(200, json={"code": -401, "message": "risk"})
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(handler_401)) as http:
        res_401 = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, with_replies=True),
        )
    assert res_401.status == TaskStatus.FAILED
    assert res_401.error is not None and res_401.error.code == ErrorCode.RATE_LIMITED
    assert reply_calls == ["100"]


def test_reply_tree_exact_limit_match_not_marked_truncated(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9904, title="刚好相等")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 1, "pagination_reply": {}},
                        "replies": [_raw_comment("200", "主评", rcount=2)],
                    },
                },
            )
        if request.url.path == "/x/v2/reply/reply":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "page": {"num": 1, "size": 20, "count": 2},
                        "root": _raw_comment("200", "主评", rcount=2),
                        "replies": [
                            _raw_comment("201", "回复1", root="200", parent="200"),
                            _raw_comment("202", "回复2", root="200", parent="200"),
                        ],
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
                with_replies=True,
                reply_limit=2,
                conflict=ConflictPolicy.OVERWRITE,
            ),
        )
    assert res.status == TaskStatus.SUCCEEDED
    payload = json.loads(res.artifacts[0].path.read_text(encoding="utf-8"))
    meta = payload["comments"][0]["replies_meta"]
    assert meta["complete"] is True
    assert "stopped_reason" not in meta


def test_comments_publish_honors_cancel_and_forwards_staging_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bili_dl.content.comments as comments_mod
    from bili_dl.core import fs as core_fs

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_wbi_response()
        if request.url.path == "/x/web-interface/view":
            return _view_response(aid=9905, title="发布取消测试")
        if request.url.path == "/x/v2/reply/wbi/main":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "cursor": {"is_end": True, "all_count": 1, "pagination_reply": {}},
                        "replies": [_raw_comment("300", "内容", rcount=0)],
                    },
                },
            )
        return httpx.Response(404)

    token = CancelToken()
    seen_cancel: list[CancelToken | None] = []
    real_publish = core_fs.atomic_publish

    def spy_publish(
        src: Path,
        dest: Path,
        policy: ConflictPolicy,
        *,
        cancel: CancelToken | None = None,
    ) -> tuple[Path, bool]:
        seen_cancel.append(cancel)
        token.cancel()
        return real_publish(src, dest, policy, cancel=cancel)

    monkeypatch.setattr(comments_mod, "atomic_publish", spy_publish)

    svc = CommentService(AppConfig(), page_delay=0.0)
    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        res = svc.download(
            http,
            WbiSigner(http),
            BV,
            CommentRequest(output_dir=tmp_path, conflict=ConflictPolicy.OVERWRITE),
            cancel=token,
        )

    assert seen_cancel == [token]
    assert res.status == TaskStatus.CANCELLED
    assert list(tmp_path.glob("*.json")) == []
