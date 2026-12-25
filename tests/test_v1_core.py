"""Unit tests for bili_dl.core infrastructure (errors, events, models, paths, config, fs, http, wbi)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from bili_dl.core import (
    AppConfig,
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    BiliHttpClient,
    CancelledError,
    CancelToken,
    CommentDefaults,
    CommentFields,
    CommentSort,
    ConfigError,
    ConflictPolicy,
    DownloadDefaults,
    ErrorCode,
    ErrorInfo,
    HttpStatusError,
    MediaError,
    MediaMode,
    NetworkConfig,
    NetworkError,
    PathsConfig,
    ProgressEvent,
    QualityPreference,
    RateLimitedError,
    SessionExpiredError,
    StageEvent,
    SubtitleDefaults,
    TaskResult,
    TaskStatus,
    WarningEvent,
    WarningInfo,
    WbiError,
    WbiSigner,
    atomic_publish,
    atomic_write_text,
    dump_config_toml,
    emit_event,
    expand_path,
    extract_keys,
    load_config,
    mixin_key,
    paths,
    proxy_display_label,
    render_output_path,
    resolve_destination,
    resolve_proxy,
    sanitize_segment,
    sign_params,
    staging_dir,
    strip_proxy_credentials,
    unwrap_api_data,
    write_config,
)

# ─── Errors, Events, Models ────────────────────────────────────────────────


def test_error_info_and_exception_conversion() -> None:
    err = HttpStatusError(502)
    info = err.to_info()
    assert info.code == ErrorCode.HTTP_STATUS
    assert info.status == 502
    assert info.to_dict() == {"code": "http_status", "message": "HTTP 502", "status": 502}


def test_cancel_token_wakes_immediately() -> None:
    token = CancelToken()
    assert not token.is_cancelled

    def trigger() -> None:
        time.sleep(0.02)
        token.cancel()

    worker = threading.Thread(target=trigger)
    worker.start()
    started = time.monotonic()
    assert token.wait(5.0) is True
    assert time.monotonic() - started < 1.0
    worker.join()
    with pytest.raises(CancelledError) as exc_info:
        token.raise_if_cancelled("stopped")
    assert exc_info.value.code == ErrorCode.CANCELLED


def test_events_and_task_batch_results_serialize_cleanly(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    art = Artifact(ArtifactKind.VIDEO, tmp_path / "demo.mp4", metadata={"codec": "hevc"})
    for event in (
        StageEvent("t1", "downloading", "p1"),
        ProgressEvent("t1", "video", 50, 100, speed=12.5, eta_seconds=4.0),
        WarningEvent("t1", "w1", "heads up"),
        ArtifactEvent("t1", art),
    ):
        emit_event(lambda ev: seen.append(ev.to_dict()), event)
    assert [item["event"] for item in seen] == ["stage", "progress", "warning", "artifact"]

    r_ok = TaskResult("BV1", TaskStatus.SUCCEEDED, artifacts=(art,))
    r_skip = TaskResult("BV2", TaskStatus.SKIPPED)
    r_partial = TaskResult(
        "BV3",
        TaskStatus.PARTIAL,
        artifacts=(art,),
        warnings=(WarningInfo("extract_failed", "audio extract failed"),),
        error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "audio extract failed"),
    )
    r_fail = TaskResult(
        "BV4", TaskStatus.FAILED, error=ErrorInfo(ErrorCode.DOWNLOAD_FAILED, "boom")
    )
    assert r_ok.ok and r_skip.ok
    assert not r_partial.ok and not r_fail.ok

    batch = BatchResult((r_ok, r_skip, r_partial, r_fail))
    assert not batch.ok
    assert batch.succeeded == 1 and batch.skipped == 1 and batch.partial == 1 and batch.failed == 1
    assert batch.failed_targets == ("BV3", "BV4")
    assert batch.to_dict()["counts"]["total"] == 4


# ─── Paths ─────────────────────────────────────────────────────────────────


def test_expand_path_expands_quotes_env_and_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BILI_TEST_ROOT", str(tmp_path))
    assert expand_path('"$BILI_TEST_ROOT/sub"') == tmp_path / "sub"
    assert expand_path("~/demo") == Path.home() / "demo"


def test_paths_uses_platformdirs_per_os(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths.sys, "platform", "win32")
    assert paths.default_video_dir().name == "bilibili_videos"
    assert paths.default_audio_dir().name == "bilibili_audio"

    monkeypatch.setattr(paths.sys, "platform", "linux")
    assert paths.default_video_dir().parent.name == "downloads"
    assert paths.default_audio_dir().parent.name == "downloads"

    created = paths.ensure_dir(tmp_path / "nested" / "dir")
    assert created.is_dir()


# ─── Config & Proxy ────────────────────────────────────────────────────────


def test_resolve_proxy_precedence_and_validation() -> None:
    env = {"HTTPS_PROXY": "http://env-https:8080", "HTTP_PROXY": "http://env-http:8080"}
    assert resolve_proxy("socks5://127.0.0.1:1080", "http://cfg:7890", env=env) == (
        "socks5://127.0.0.1:1080"
    )
    assert resolve_proxy("", "http://cfg:7890", env=env) == ""
    assert resolve_proxy(None, "", env=env) == ""
    assert resolve_proxy(None, "http://cfg:7890", env=env) == "http://cfg:7890"
    assert resolve_proxy(None, None, env=env) == "http://env-https:8080"
    assert resolve_proxy(None, None, env={"http_proxy": "http://lower:8080"}) == "http://lower:8080"
    assert resolve_proxy(None, None, env={}) == ""

    with pytest.raises(ConfigError) as exc_info:
        resolve_proxy("ftp://bad.example", None, env={})
    assert exc_info.value.code == ErrorCode.CONFIG_INVALID

    assert strip_proxy_credentials("http://user:secret@proxy.local:7890") is None
    assert strip_proxy_credentials("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    assert proxy_display_label("") == "直连"
    assert proxy_display_label("http://user:secret@proxy.local:7890") == "http://proxy.local:7890"


def test_load_and_write_config_roundtrip(tmp_path: Path) -> None:
    missing = tmp_path / "absent.toml"
    assert load_config(missing) == AppConfig()

    cfg = AppConfig(
        paths=PathsConfig(output_dir=tmp_path / "v", audio_dir=tmp_path / "a"),
        network=NetworkConfig(
            proxy="http://user:secret@127.0.0.1:7890", insecure=True, timeout=20.0
        ),
        download=DownloadDefaults(
            mode=MediaMode.AUDIO,
            conflict=ConflictPolicy.OVERWRITE,
            quality=QualityPreference.UHD_4K,
            filename_template="{title} [{bvid}]",
        ),
        subtitles=SubtitleDefaults(languages=("zh-CN", "en-US")),
        comments=CommentDefaults(sort=CommentSort.HOT, fields=CommentFields.FULL),
    )
    target = tmp_path / "config.toml"
    write_config(target, cfg)
    raw_text = target.read_text(encoding="utf-8")
    assert "secret" not in raw_text

    reloaded = load_config(target)
    assert reloaded.paths.output_dir == tmp_path / "v"
    assert reloaded.network.proxy is None
    assert reloaded.network.insecure is True
    assert reloaded.network.timeout == 20.0
    assert reloaded.download.mode == MediaMode.AUDIO
    assert reloaded.download.conflict == ConflictPolicy.OVERWRITE
    assert reloaded.download.quality == QualityPreference.UHD_4K
    assert reloaded.subtitles.languages == ("zh-CN", "en-US")
    assert reloaded.comments.sort == CommentSort.HOT
    assert reloaded.comments.fields == CommentFields.FULL

    with pytest.raises(ConfigError) as exc_info:
        write_config(target, cfg, overwrite=False)
    assert exc_info.value.code == ErrorCode.FILE_CONFLICT

    write_config(target, AppConfig(network=NetworkConfig(proxy="")), overwrite=True)
    assert load_config(target).network.proxy == ""


def test_load_config_validation_and_io_errors(tmp_path: Path) -> None:
    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("version = [\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_parse:
        load_config(bad_toml)
    assert exc_parse.value.code == ErrorCode.CONFIG_PARSE

    as_dir = tmp_path / "dir.toml"
    as_dir.mkdir()
    with pytest.raises(ConfigError) as exc_io:
        load_config(as_dir)
    assert exc_io.value.code == ErrorCode.CONFIG_IO

    for content in (
        "version = 99\n",
        "unknown_top = 1\n",
        "[network]\nproxy = 123\n",
        '[network]\ninsecure = "yes"\n',
        "[network]\ntimeout = 0\n",
        '[download]\nmode = "bogus"\n',
        "[download]\nunknown_key = true\n",
        "[subtitles]\nlanguages = [123]\n",
    ):
        f = tmp_path / "invalid.toml"
        f.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError) as exc_inv:
            load_config(f)
        assert exc_inv.value.code == ErrorCode.CONFIG_INVALID

    # ~ expansion works in TOML paths too
    tilde_cfg = tmp_path / "tilde.toml"
    tilde_cfg.write_text('[paths]\noutput_dir = "~/custom_bili"\n', encoding="utf-8")
    assert load_config(tilde_cfg).paths.output_dir == Path.home() / "custom_bili"
    assert "version = 1" in dump_config_toml(AppConfig())


# ─── Filesystem, Naming Templates, Atomic Staging ──────────────────────────


def test_sanitize_and_render_output_path(tmp_path: Path) -> None:
    assert sanitize_segment("CON") == "CON_"
    assert sanitize_segment("nul.txt") == "nul.txt_"
    assert sanitize_segment("a:b/c*d?e") == "a_b_c_d_e"
    long_cjk = "测" * 80
    assert len(sanitize_segment(long_cjk, max_bytes=30).encode("utf-8")) <= 30

    out = render_output_path(
        tmp_path,
        "{title} [{bvid}]/p{part:02d}-{part_title}",
        {"title": "演示:视频", "bvid": "BV1Got26ZE5K", "part": 2, "part_title": "第二集"},
        extension="mp4",
    )
    assert out == tmp_path / "演示_视频 [BV1Got26ZE5K]" / "p02-第二集.mp4"

    for bad_template in (
        "",
        "../escape/{title}",
        "/abs/{title}",
        r"win\backslash",
        "C:/drive/{title}",
        "{unknown_field}",
        "{title!r}",
        "{part:invalid}",
    ):
        with pytest.raises(ConfigError):
            render_output_path(tmp_path, bad_template, {"title": "ok", "part": 1}, extension="mp4")


def test_conflict_policies_staging_and_atomic_publish(tmp_path: Path) -> None:
    dest = tmp_path / "clip.mp4"
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, False)

    # Zero-byte leftover is not treated as a complete artifact to skip
    dest.write_bytes(b"")
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, False)

    dest.write_bytes(b"existing-valid-content")
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, True)
    assert resolve_destination(dest, ConflictPolicy.OVERWRITE) == (dest, False)
    assert resolve_destination(dest, ConflictPolicy.RENAME) == (tmp_path / "clip (1).mp4", False)

    with staging_dir(tmp_path) as stage:
        assert stage.is_dir() and stage.parent == tmp_path
        staged = stage / "new.mp4"
        staged.write_bytes(b"new-bytes")
        published, skipped = atomic_publish(staged, dest, ConflictPolicy.RENAME)
        assert not skipped and published == tmp_path / "clip (1).mp4"
        assert published.read_bytes() == b"new-bytes"
        assert dest.read_bytes() == b"existing-valid-content"
    assert not stage.exists()

    # Staging dir cleaned up even on error
    leaked_stage: Path | None = None
    with pytest.raises(RuntimeError), staging_dir(tmp_path) as stage2:
        leaked_stage = stage2
        (stage2 / "partial.part").write_bytes(b"123")
        raise RuntimeError("abort")
    assert leaked_stage is not None and not leaked_stage.exists()

    # Atomic text write & directory conflict error
    txt = tmp_path / "note.txt"
    atomic_write_text(txt, "hello\n", encoding="utf-8-sig", newline="\r\n")
    assert txt.read_bytes() == b"\xef\xbb\xbfhello\r\n"

    as_dir = tmp_path / "folder"
    as_dir.mkdir()
    with pytest.raises(MediaError):
        resolve_destination(as_dir, ConflictPolicy.OVERWRITE)


# ─── HTTP Transport (httpx[socks]) ─────────────────────────────────────────


def test_http_client_supports_socks5_and_direct_config() -> None:
    with BiliHttpClient(proxy="socks5://127.0.0.1:1080") as client:
        assert client.proxy == "socks5://127.0.0.1:1080"
    with BiliHttpClient(proxy="") as direct:
        assert direct.proxy == ""


def test_http_client_requests_public_isolation_and_error_classification() -> None:
    seen_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie", ""))
        assert "Mozilla/5.0" in request.headers["user-agent"]
        assert request.headers["referer"] == "https://www.bilibili.com"
        path = request.url.path
        if path == "/ok":
            return httpx.Response(200, json={"code": 0, "data": {"x": 1}})
        if path == "/post":
            assert request.method == "POST"
            return httpx.Response(200, json={"code": 0, "data": {"posted": True}})
        if path == "/text":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/412":
            return httpx.Response(412, text="blocked")
        if path == "/500":
            return httpx.Response(500, text="server error")
        if path == "/bad-json":
            return httpx.Response(200, text="not json")
        if path == "/list-json":
            return httpx.Response(200, json=[1, 2, 3])
        if path == "/short":
            if request.method == "HEAD":
                return httpx.Response(405)
            return httpx.Response(
                302, headers={"Location": "https://www.bilibili.com/video/BV1Got26ZE5K/"}
            )
        if path == "/video/BV1Got26ZE5K/":
            return httpx.Response(200)
        if path == "/timeout":
            raise httpx.ReadTimeout("timed out with secret_token_xyz")
        return httpx.Response(404)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "my_secret_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "my_secret_sess", domain="b23.tv")

    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        assert http.get_json("https://api.bilibili.com/ok") == {"code": 0, "data": {"x": 1}}
        assert http.post_form_json("https://api.bilibili.com/post", data={"a": "1"})["data"] == {
            "posted": True
        }
        assert http.get_text("https://api.bilibili.com/text") == "<html>ok</html>"

        # Public clone sends NO cookies during short-link redirect resolution
        seen_cookies.clear()
        final_url = http.public().resolve_redirect("https://b23.tv/short")
        assert final_url == "https://www.bilibili.com/video/BV1Got26ZE5K/"
        assert all(c == "" for c in seen_cookies)

        with pytest.raises(RateLimitedError) as exc_412:
            http.get_json("https://api.bilibili.com/412")
        assert exc_412.value.status == 412

        with pytest.raises(HttpStatusError) as exc_500:
            http.get_json("https://api.bilibili.com/500")
        assert exc_500.value.status == 500

        with pytest.raises(NetworkError) as exc_json:
            http.get_json("https://api.bilibili.com/bad-json")
        assert exc_json.value.code == ErrorCode.BAD_RESPONSE

        with pytest.raises(NetworkError) as exc_list:
            http.get_json("https://api.bilibili.com/list-json")
        assert exc_list.value.code == ErrorCode.BAD_RESPONSE

        with pytest.raises(NetworkError) as exc_timeout:
            http.get_json("https://api.bilibili.com/timeout")
        assert "secret_token_xyz" not in exc_timeout.value.message

    assert unwrap_api_data({"code": 0, "data": {"k": 1}}, stage="test") == {"k": 1}
    with pytest.raises(SessionExpiredError):
        unwrap_api_data({"code": -101}, stage="test")
    with pytest.raises(RateLimitedError):
        unwrap_api_data({"code": -352}, stage="test")


# ─── WBI Signer ────────────────────────────────────────────────────────────


def test_wbi_fixed_vectors_and_403_refresh() -> None:
    img_key = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b70ac45"
    assert mixin_key(img_key, sub_key) == "ea1db124af3c7062474693fa704f4ff8"

    original = {"foo": "114", "bar": "514", "baz": "1919810 !'()*"}
    signed = sign_params(original, img_key, sub_key, timestamp=1702204169)
    assert "w_rid" not in original and "wts" not in original
    assert signed["baz"] == "1919810 "
    assert signed["wts"] == "1702204169"
    assert len(signed["w_rid"]) == 32

    assert extract_keys(
        {
            "code": 0,
            "data": {
                "wbi_img": {
                    "img_url": f"https://i0.hdslb.com/bfs/wbi/{img_key}.png",
                    "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_key}.png",
                }
            },
        }
    ) == (img_key, sub_key)

    with pytest.raises(WbiError):
        extract_keys(
            {
                "code": 0,
                "data": {
                    "wbi_img": {
                        "img_url": f"https://evil.example/{img_key}.png",
                        "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_key}.png",
                    }
                },
            }
        )

    nav_calls = 0
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal nav_calls, api_calls
        if request.url.path == "/x/web-interface/nav":
            nav_calls += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{img_key}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_key}.png",
                        }
                    },
                },
            )
        api_calls += 1
        assert "w_rid" in request.url.params and "wts" in request.url.params
        if api_calls == 1:
            return httpx.Response(200, json={"code": -403, "message": "stale wbi"})
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        signer = WbiSigner(http)
        payload = signer.get_signed_json(
            "https://api.bilibili.com/x/player/wbi/v2",
            {"aid": 123, "cid": 456},
        )
    assert payload == {"code": 0, "data": {"ok": True}}
    assert nav_calls == 2 and api_calls == 2
    assert json.dumps(payload)
