"""Local read-only live Bilibili protocol smoke check.

Run before cutting a release or whenever verifying upstream Bilibili API health:

    uv run python scripts/live_smoke.py
    uv run python scripts/live_smoke.py --target BV1ra411d7xU --proxy ""

Always probes unauthenticated public endpoints (``view``, WBI + ``playurl`` DASH/CDN
ranking, and WBI hot comments). When a valid local login session is present (or when
``--require-auth`` is passed), also probes authenticated ``BiliClient.inspect_video()``
and ``build_digest()`` end-to-end.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

from bili_dl import (
    BiliClient,
    CommentDepth,
    DigestFormat,
    DigestRequest,
    SearchRequest,
    SearchType,
)
from bili_dl.content.comment_api import CommentClient
from bili_dl.content.search import SearchService
from bili_dl.core.config import AppConfig
from bili_dl.core.errors import BiliError, RateLimitedError
from bili_dl.core.http import BiliHttpClient
from bili_dl.core.models import CommentFields, CommentSort, MediaRequest
from bili_dl.core.wbi import WbiSigner
from bili_dl.media import playurl
from bili_dl.targets.resolver import resolve_video_meta

DEFAULT_TARGET = "BV1ra411d7xU"
DEFAULT_UP_COLLECTIONS = "https://space.bilibili.com/202224425/lists"
DEFAULT_COLLECTION_QUERY = "https://space.bilibili.com/202224425/lists?sid=8942017"


def _run_cli_sanity() -> None:
    ver = subprocess.run(
        [sys.executable, "-m", "bili_dl", "-V"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    if "bili-dl" not in ver.stdout:
        raise RuntimeError(f"Unexpected version output: {ver.stdout!r}")
    print(f"[live-smoke] CLI version : {ver.stdout.strip()}")


def _probe_public(target: str, proxy: str | None) -> None:
    with BiliHttpClient(proxy=proxy) as http:
        wbi = WbiSigner(http)

        # 1) /x/web-interface/view
        meta = resolve_video_meta(http, target)
        if meta.bvid != target or meta.aid <= 0 or not meta.title or not meta.pages:
            raise RuntimeError(f"Unexpected VideoMeta: {meta!r}")
        print(
            f"[live-smoke] view        : OK (aid={meta.aid}, parts={len(meta.pages)}, title={meta.title})"
        )

        # 2) /x/web-interface/nav (WBI keys) + /x/player/wbi/playurl + DASH/CDN ranking
        pinfo = playurl.fetch_play_info(wbi, bvid=meta.bvid, cid=meta.pages[0].cid)
        plan = playurl.select_play_plan(pinfo, MediaRequest())
        if plan.video is None or not plan.video.urls:
            raise RuntimeError(f"Unexpected PlayPlan: {plan!r}")
        audio_n = len(plan.audio.urls) if plan.audio is not None else 0
        print(
            f"[live-smoke] wbi+playurl : OK (video_urls={len(plan.video.urls)}, audio_urls={audio_n})"
        )

        # 3) /x/v2/reply/wbi/main
        try:
            page = CommentClient(http, wbi, fields=CommentFields.LEAN).fetch_main(
                meta.aid, CommentSort.HOT, ""
            )
            print(f"[live-smoke] comments    : OK (fetched={len(page.comments)})")
        except RateLimitedError as exc:
            print(f"[live-smoke] comments    : RATE_LIMITED ({exc.message})")

        # 4) Unified search (device cookies + global video/user + UP collections + ?sid= collection)
        search_svc = SearchService(AppConfig(), page_delay=0.0)
        v_res = search_svc.search(http, wbi, SearchRequest(keyword="生成式软件工程", max_items=5))
        if not v_res.items:
            raise RuntimeError("Global video search returned 0 items")
        print(
            f"[live-smoke] search-vid  : OK (items={len(v_res.items)}, total={v_res.total_count})"
        )

        u_res = search_svc.search(
            http, wbi, SearchRequest(keyword="绿导师", search_type=SearchType.USER, max_items=5)
        )
        if not u_res.items:
            raise RuntimeError("Global user search returned 0 items")
        print(
            f"[live-smoke] search-user : OK (items={len(u_res.items)}, total={u_res.total_count})"
        )

        c_res = search_svc.search(
            http, wbi, SearchRequest(scope=DEFAULT_UP_COLLECTIONS, max_items=10)
        )
        if not c_res.items:
            raise RuntimeError("UP collections overview returned 0 items")
        print(f"[live-smoke] up-lists    : OK (collections={len(c_res.items)})")

        sid_res = search_svc.search(
            http, wbi, SearchRequest(scope=DEFAULT_COLLECTION_QUERY, max_items=10)
        )
        if not sid_res.items or not sid_res.archive_subdir:
            raise RuntimeError(f"Collection ?sid= probe failed: {sid_res!r}")
        print(
            f"[live-smoke] col-sid     : OK (items={len(sid_res.items)}, "
            f"dir={sid_res.archive_subdir})"
        )


def _probe_authenticated(target: str, proxy: str | None, *, require_auth: bool) -> None:
    with BiliClient.from_default_config(proxy=proxy) as client:
        status = client.auth_status()
        if not status.logged_in:
            if require_auth:
                raise RuntimeError("No local login session found (--require-auth set)")
            print("[live-smoke] auth/digest : SKIPPED (not logged in locally)")
            return

        inspection = client.inspect_video(target)
        if inspection.meta.bvid != target:
            raise RuntimeError(f"Unexpected inspection target: {inspection.meta.bvid!r}")
        sub_count = sum(len(tracks) for _page, tracks in inspection.subtitles)
        print(
            f"[live-smoke] inspect     : OK (subtitles={sub_count}, "
            f"probed={inspection.subtitle_probed})"
        )

        digest = client.build_digest(
            target,
            DigestRequest(output_format=DigestFormat.JSON, comment_depth=CommentDepth.BRIEF),
        )
        parsed = json.loads(digest.format(DigestFormat.JSON))
        if parsed.get("schema_version") != 1 or (parsed.get("video") or {}).get("bvid") != target:
            raise RuntimeError(f"Unexpected digest payload: {parsed!r}")
        md = digest.format(DigestFormat.MD)
        if target not in md or inspection.meta.title not in md:
            raise RuntimeError("Rendered digest Markdown missing expected video header")
        comments_sec = parsed.get("comments") or {}
        print(
            f"[live-smoke] digest      : OK (comments_status={comments_sec.get('status')}, "
            f"fetched={comments_sec.get('fetched')})"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run local read-only Bilibili protocol smoke.")
    parser.add_argument("--target", default=DEFAULT_TARGET, help="Public BV ID to probe.")
    parser.add_argument(
        "--proxy",
        default="",
        help='Proxy URL, or "" (default) to connect directly without inheriting env proxies.',
    )
    parser.add_argument(
        "--require-auth",
        action="store_true",
        help="Fail instead of skipping when no local Bilibili session is logged in.",
    )
    args = parser.parse_args()
    try:
        _run_cli_sanity()
        _probe_public(args.target, args.proxy)
        _probe_authenticated(args.target, args.proxy, require_auth=args.require_auth)
    except (BiliError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"[live-smoke] FAILED: {exc}", file=sys.stderr)
        return 1
    print("[live-smoke] ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
