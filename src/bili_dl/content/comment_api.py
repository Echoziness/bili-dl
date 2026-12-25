"""Comment protocol boundary: validated pages, non-replay hot guard, and lean/full projection."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional, TypeVar

from ..core.errors import (
    CommentProtocolError,
    ErrorCode,
    HttpStatusError,
    NetworkError,
    RateLimitedError,
    SessionExpiredError,
)
from ..core.events import CancelToken
from ..core.http import DEFAULT_TIMEOUT, BiliHttpClient
from ..core.models import CommentFields, CommentSort
from ..core.wbi import WbiSigner

COMMENT_MAIN_API = "https://api.bilibili.com/x/v2/reply/wbi/main"
COMMENT_REPLY_API = "https://api.bilibili.com/x/v2/reply/reply"
COMMENT_RETRY_DELAYS = (0.5, 1.0)
SORT_MODES = {CommentSort.NEWEST: 2, CommentSort.HOT: 3}

T = TypeVar("T")


def comment_id(value: object) -> str:
    """Canonical positive decimal ID (safe for IDs exceeding JS Number.MAX_SAFE_INTEGER)."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise CommentProtocolError("评论 ID 必须是正整数")
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,20}", text) or int(text) <= 0:
        raise CommentProtocolError("评论 ID 必须是正整数")
    return str(int(text))


def _relation_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return "0"
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,20}", text):
        return "0"
    return str(int(text))


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _lean_comment(value: dict[str, Any], rpid: str) -> dict[str, Any]:
    """Project a validated comment to reading-oriented fields (schema_version 2)."""
    member = value.get("member")
    member = member if isinstance(member, dict) else {}
    content = value.get("content")
    content = content if isinstance(content, dict) else {}

    lean_member: dict[str, Any] = {
        "mid": _relation_id(member.get("mid")),
        "uname": member["uname"] if isinstance(member.get("uname"), str) else "",
    }
    level_info = member.get("level_info")
    if isinstance(level_info, dict) and type(level_info.get("current_level")) is int:
        lean_member["level"] = level_info["current_level"]
    official = member.get("official_verify")
    if isinstance(official, dict):
        desc = official.get("desc")
        if isinstance(desc, str) and desc:
            lean_member["official"] = desc

    lean_content: dict[str, Any] = {
        "message": content["message"] if isinstance(content.get("message"), str) else ""
    }
    pictures = content.get("pictures")
    if isinstance(pictures, list):
        urls = [
            p["img_src"]
            for p in pictures
            if isinstance(p, dict) and isinstance(p.get("img_src"), str) and p["img_src"]
        ]
        if urls:
            lean_content["pictures"] = urls

    ctime = _non_negative_int(value.get("ctime"))
    record: dict[str, Any] = {
        "rpid_str": rpid,
        "root_str": _relation_id(value.get("root_str", value.get("root"))),
        "parent_str": _relation_id(value.get("parent_str", value.get("parent"))),
        "ctime": ctime,
    }
    if ctime:
        record["time"] = datetime.fromtimestamp(ctime).strftime("%Y-%m-%d %H:%M")
    record["like"] = _non_negative_int(value.get("like"))
    record["rcount"] = _non_negative_int(value.get("rcount"))
    record["member"] = lean_member
    record["content"] = lean_content

    up_action = value.get("up_action")
    if isinstance(up_action, dict) and up_action.get("like") is True:
        record["up_liked"] = True
    reply_control = value.get("reply_control")
    if isinstance(reply_control, dict):
        location = reply_control.get("location")
        if isinstance(location, str) and location:
            record["location"] = location
    return record


def _normalize_comment(value: object, *, fields: CommentFields) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CommentProtocolError("评论对象格式异常")
    rpid = comment_id(value.get("rpid_str", value.get("rpid")))
    if fields == CommentFields.LEAN:
        return _lean_comment(value, rpid)
    result = dict(value)
    result["rpid_str"] = rpid
    # Strip embedded reply previews in both modes to preserve --limit & dedupe semantics.
    result.pop("replies", None)
    return result


def _parse_list(
    data: dict[str, Any],
    name: str,
    *,
    optional: bool = False,
    fields: CommentFields = CommentFields.LEAN,
) -> list[dict[str, Any]]:
    if name not in data and not optional:
        raise CommentProtocolError("评论响应缺少列表")
    value = data.get(name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise CommentProtocolError("评论列表格式异常")
    return [_normalize_comment(item, fields=fields) for item in value]


def _parse_count(value: object) -> Optional[int]:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise CommentProtocolError("评论统计格式异常")
    return value


def _unwrap_comment_data(payload: dict[str, Any]) -> dict[str, Any]:
    code = payload.get("code")
    if type(code) is not int or code != 0:
        if code == -101:
            raise SessionExpiredError("登录已失效，请运行 bili-dl auth login 后重试")
        if code == -352:
            raise RateLimitedError("请求被 B 站风控拒绝，请稍后重试")
        detail = f"错误码 {code}" if type(code) is int else "异常响应"
        raise CommentProtocolError(f"获取评论失败：{detail}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise CommentProtocolError("评论响应数据格式异常")
    return data


def _sleep_cancelable(delay: float, cancel: Optional[CancelToken]) -> None:
    if cancel is not None:
        if cancel.wait(delay):
            cancel.raise_if_cancelled()
    else:
        time.sleep(delay)


def _retry(
    operation: Callable[[], T],
    *,
    replay_safe: bool = True,
    cancel: Optional[CancelToken] = None,
) -> T:
    for attempt in range(len(COMMENT_RETRY_DELAYS) + 1):
        if cancel is not None:
            cancel.raise_if_cancelled()
        try:
            return operation()
        except NetworkError as exc:
            if not replay_safe:
                raise CommentProtocolError(
                    "热门分页请求失败，进度可能已推进；请重新运行，避免重试漏页"
                ) from exc
            transient = (
                exc.code == ErrorCode.NETWORK_ERROR
                or (isinstance(exc, RateLimitedError) and exc.status == 429)
                or (isinstance(exc, HttpStatusError) and exc.status in {500, 502, 503, 504})
            )
            if not transient or attempt == len(COMMENT_RETRY_DELAYS):
                if isinstance(exc, RateLimitedError):
                    raise
                raise CommentProtocolError(f"获取评论失败：{exc.message}") from exc
            _sleep_cancelable(COMMENT_RETRY_DELAYS[attempt], cancel)
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class CommentPage:
    """One validated comment page. Reported counts are advisory only."""

    comments: list[dict[str, Any]]
    end: bool
    reported_count: Optional[int]
    offset: str = ""
    pinned_ids: set[str] = field(default_factory=set)
    root: Optional[dict[str, Any]] = None


class CommentClient:
    """Validated Bilibili main-comment and reply-thread API client."""

    def __init__(
        self,
        http: BiliHttpClient,
        signer: WbiSigner,
        *,
        fields: CommentFields = CommentFields.LEAN,
        cancel: Optional[CancelToken] = None,
    ) -> None:
        self._http = http
        self._signer = signer
        self._fields = fields
        self._cancel = cancel

    def fetch_main(self, aid: int, sort: CommentSort, offset: str) -> CommentPage:
        params: dict[str, str | int] = {
            "oid": aid,
            "type": 1,
            "mode": SORT_MODES[sort],
            "plat": 1,
            "web_location": 1315875,
            "pagination_str": json.dumps({"offset": offset}, separators=(",", ":")),
        }
        replay_safe = sort != CommentSort.HOT
        payload = _retry(
            lambda: self._signer.get_signed_json(COMMENT_MAIN_API, params, timeout=DEFAULT_TIMEOUT),
            replay_safe=replay_safe,
            cancel=self._cancel,
        )
        data = _unwrap_comment_data(payload)
        cursor = data.get("cursor")
        if not isinstance(cursor, dict) or type(cursor.get("is_end")) is not bool:
            raise CommentProtocolError("主评论游标格式异常")
        end = cursor["is_end"]
        pagination = cursor.get("pagination_reply")
        next_offset = pagination.get("next_offset") if isinstance(pagination, dict) else None
        if not end and (not isinstance(next_offset, str) or not next_offset):
            raise CommentProtocolError("主评论缺少下一页游标")
        if not end and sort == CommentSort.NEWEST and next_offset == offset:
            raise CommentProtocolError("最新评论游标没有推进")
        tops = _parse_list(data, "top_replies", optional=True, fields=self._fields)
        replies = _parse_list(data, "replies", fields=self._fields)
        return CommentPage(
            comments=tops + replies,
            end=end,
            reported_count=_parse_count(cursor.get("all_count")),
            offset=next_offset if isinstance(next_offset, str) else "",
            pinned_ids={item["rpid_str"] for item in tops},
        )

    def fetch_replies(self, aid: int, root_id: str, page_number: int) -> CommentPage:
        params = {"oid": aid, "type": 1, "root": root_id, "ps": 20, "pn": page_number}
        payload = _retry(
            lambda: self._http.get_json(COMMENT_REPLY_API, params=params, timeout=DEFAULT_TIMEOUT),
            replay_safe=True,
            cancel=self._cancel,
        )
        data = _unwrap_comment_data(payload)
        page_info = data.get("page")
        if (
            not isinstance(page_info, dict)
            or type(page_info.get("num")) is not int
            or page_info["num"] != page_number
            or type(page_info.get("size")) is not int
            or page_info["size"] <= 0
        ):
            raise CommentProtocolError("楼中楼页码或分页大小异常")

        root = _normalize_comment(data.get("root"), fields=self._fields)
        if root["rpid_str"] != root_id:
            raise CommentProtocolError("楼中楼接口未返回对应的主评论")

        replies = _parse_list(data, "replies", fields=self._fields)
        for reply in replies:
            if reply["rpid_str"] == root_id:
                raise CommentProtocolError("楼中楼列表错误地包含主评论")
            owner = reply.get("root_str", reply.get("root"))
            if comment_id(owner) != root_id:
                raise CommentProtocolError("楼中楼回复不属于指定主评论")

        # Confirm thread end strictly with an empty page, never trusting mutable counts.
        return CommentPage(
            comments=replies,
            end=not replies,
            reported_count=_parse_count(page_info.get("count")),
            root=root,
        )
