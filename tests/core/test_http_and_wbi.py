"""Unit tests for BiliHttpClient transport and WbiSigner."""

from __future__ import annotations

import json

import httpx
import pytest

from bili_dl.core import (
    BiliHttpClient,
    ErrorCode,
    HttpStatusError,
    NetworkError,
    RateLimitedError,
    SessionExpiredError,
    WbiError,
    WbiSigner,
    extract_keys,
    mixin_key,
    sign_params,
    unwrap_api_data,
)

# ─── HTTP Transport (httpx[socks]) ─────────────────────────────────────────


def test_http_client_supports_socks5_and_direct_config() -> None:
    with BiliHttpClient(proxy="socks5://127.0.0.1:1080") as client:
        assert client.proxy == "socks5://127.0.0.1:1080"
    with BiliHttpClient(proxy="") as direct:
        assert direct.proxy == ""


def test_http_client_public_clone_strips_cookies_on_redirect() -> None:
    seen_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie", ""))
        if request.url.path == "/short":
            if request.method == "HEAD":
                return httpx.Response(405)
            return httpx.Response(
                302, headers={"Location": "https://www.bilibili.com/video/BV1Got26ZE5K/"}
            )
        return httpx.Response(200)

    cookies = httpx.Cookies()
    cookies.set("SESSDATA", "my_secret_sess", domain=".bilibili.com")
    cookies.set("SESSDATA", "my_secret_sess", domain="b23.tv")

    with BiliHttpClient(cookies=cookies, transport=httpx.MockTransport(handler)) as http:
        final_url = http.public().resolve_redirect("https://b23.tv/short")
        assert final_url == "https://www.bilibili.com/video/BV1Got26ZE5K/"
        assert seen_cookies and all(c == "" for c in seen_cookies)


def test_http_client_requests_error_classification_and_secret_redaction() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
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
        if path == "/bytes":
            return httpx.Response(
                200, content=b"\xff\xd8\xff\xe0", headers={"content-type": "image/jpeg"}
            )
        if path == "/huge":
            return httpx.Response(200, content=b"x" * 64, headers={"content-type": "image/jpeg"})
        if path == "/412":
            return httpx.Response(412, text="blocked")
        if path == "/500":
            return httpx.Response(500, text="server error")
        if path == "/bad-json":
            return httpx.Response(200, text="not json")
        if path == "/list-json":
            return httpx.Response(200, json=[1, 2, 3])
        if path == "/timeout":
            raise httpx.ReadTimeout("timed out with secret_token_xyz")
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        assert http.get_json("https://api.bilibili.com/ok") == {"code": 0, "data": {"x": 1}}
        assert http.post_form_json("https://api.bilibili.com/post", data={"a": "1"})["data"] == {
            "posted": True
        }
        assert http.get_text("https://api.bilibili.com/text") == "<html>ok</html>"
        raw, ctype = http.get_bytes("https://i0.hdslb.com/bytes")
        assert raw == b"\xff\xd8\xff\xe0" and ctype == "image/jpeg"

        with pytest.raises(NetworkError) as exc_huge:
            http.get_bytes("https://i0.hdslb.com/huge", max_bytes=16)
        assert exc_huge.value.code == ErrorCode.BAD_RESPONSE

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


def test_unwrap_api_data_classifies_codes() -> None:
    assert unwrap_api_data({"code": 0, "data": {"k": 1}}, stage="test") == {"k": 1}
    with pytest.raises(SessionExpiredError):
        unwrap_api_data({"code": -101}, stage="test")
    with pytest.raises(RateLimitedError):
        unwrap_api_data({"code": -352}, stage="test")


# ─── WBI Signer ────────────────────────────────────────────────────────────


def test_wbi_fixed_vectors_and_untrusted_host_rejection() -> None:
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


def test_wbi_signer_refreshes_keys_once_on_403() -> None:
    img_key = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b70ac45"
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


def test_http_get_bytes_streams_and_cuts_off_at_max_bytes() -> None:
    from bili_dl.core.errors import NetworkError

    chunks_yielded = 0

    class OversizedStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal chunks_yielded
            for _ in range(10):
                chunks_yielded += 1
                yield b"a" * 100

    with (
        BiliHttpClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=OversizedStream()))
        ) as http,
        pytest.raises(NetworkError),
    ):
        http.get_bytes("https://i0.hdslb.com/big.jpg", max_bytes=250)
    # Aborts on the 3rd chunk (300 > 250) instead of buffering all 10 chunks.
    assert chunks_yielded == 3


def test_http_resolve_redirect_stops_at_bilibili_and_blocks_untrusted_port() -> None:
    from bili_dl.core.errors import ConfigError, InvalidReferenceError

    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        if request.url.path == "/ok":
            return httpx.Response(
                302, headers={"Location": "https://www.bilibili.com/video/BV1ra411d7xU/"}
            )
        if request.url.path == "/badport":
            return httpx.Response(
                302, headers={"Location": "https://www.bilibili.com:8443/video/BV1ra411d7xU/"}
            )
        return httpx.Response(412)

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        target = http.resolve_redirect("https://b23.tv/ok")
        assert target == "https://www.bilibili.com/video/BV1ra411d7xU/"
        assert hits == ["https://b23.tv/ok"]

        with pytest.raises(InvalidReferenceError):
            http.resolve_redirect("https://b23.tv/badport")

    with pytest.raises(ConfigError):
        BiliHttpClient(proxy="socks4://127.0.0.1:1080")


def test_wbi_validation_and_concurrent_403_single_refresh() -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    img_v1 = "1" * 32
    sub_v1 = "2" * 32
    img_v2 = "a" * 32
    sub_v2 = "b" * 32

    # 1) Strict validation of keys, nav payload, params, and timestamps
    with pytest.raises(WbiError):
        mixin_key("short", sub_v1)
    for bad_nav in (
        {"code": -400, "data": {}},
        {"code": 0, "data": None},
        {"code": 0, "data": {"wbi_img": None}},
        {"code": 0, "data": {"wbi_img": {"img_url": 123, "sub_url": ""}}},
        {
            "code": 0,
            "data": {
                "wbi_img": {
                    "img_url": f"http://i0.hdslb.com/bfs/wbi/{img_v1}.png",
                    "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_v1}.png",
                }
            },
        },
        {
            "code": 0,
            "data": {
                "wbi_img": {
                    "img_url": f"https://i0.hdslb.com:8443/bfs/wbi/{img_v1}.png",
                    "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_v1}.png",
                }
            },
        },
        {
            "code": 0,
            "data": {
                "wbi_img": {
                    "img_url": "https://i0.hdslb.com/bfs/wbi/nothex.png",
                    "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub_v1}.png",
                }
            },
        },
    ):
        with pytest.raises(WbiError):
            extract_keys(bad_nav)

    with pytest.raises(WbiError):
        sign_params({"x": 1.5}, img_v1, sub_v1)  # type: ignore[dict-item]
    with pytest.raises(WbiError):
        sign_params({"x": True}, img_v1, sub_v1)
    with pytest.raises(WbiError):
        sign_params({"x": "1"}, img_v1, sub_v1, timestamp=-1)
    with pytest.raises(WbiError):
        sign_params({"x": "1"}, img_v1, sub_v1, timestamp=True)  # type: ignore[arg-type]

    # 2) 4 concurrent threads hitting -403 trigger only ONE nav refresh via double-checked lock
    nav_calls = 0
    nav_lock = threading.Lock()
    barrier = threading.Barrier(4, timeout=3.0)
    stale_expected_rid = sign_params({"aid": 1}, img_v1, sub_v1, timestamp=1700000000)["w_rid"]
    del stale_expected_rid

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal nav_calls
        if request.url.path == "/x/web-interface/nav":
            with nav_lock:
                nav_calls += 1
                idx = nav_calls
            img, sub = (img_v1, sub_v1) if idx == 1 else (img_v2, sub_v2)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": f"https://i0.hdslb.com/bfs/wbi/{img}.png",
                            "sub_url": f"https://i0.hdslb.com/bfs/wbi/{sub}.png",
                        }
                    },
                },
            )
        # First request per thread arrives before any refresh; wait at barrier so all 4 see -403.
        with nav_lock:
            current_nav = nav_calls
        if current_nav == 1:
            barrier.wait()
            return httpx.Response(200, json={"code": -403, "message": "stale"})
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    with BiliHttpClient(transport=httpx.MockTransport(handler)) as http:
        signer = WbiSigner(http)
        signer.ensure_keys()
        assert nav_calls == 1
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda i: signer.get_signed_json(
                        "https://api.bilibili.com/x/test/wbi", {"aid": i}
                    ),
                    range(4),
                )
            )
        assert all(res["code"] == 0 for res in results)
        # 1 initial nav + exactly 1 shared refresh across all 4 racing threads.
        assert nav_calls == 2
        assert signer.keys == (img_v2, sub_v2)


def test_http_redirect_faults_status_edges_and_concurrent_device_cookies() -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    # 1) Redirect loop, malformed Location, 3xx on JSON API, and invalid UTF-8 response
    def edge_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/loop":
            return httpx.Response(302, headers={"Location": "https://b23.tv/loop"})
        if path == "/malformed-loc":
            return httpx.Response(302, headers={"Location": "https://b23.tv:notaport/x"})
        if path == "/plain-ok":
            return httpx.Response(200)
        if path == "/api-302":
            return httpx.Response(302, headers={"Location": "https://www.bilibili.com/"})
        if path == "/bad-utf8":
            return httpx.Response(200, content=b"\xff\xfe\x80")
        return httpx.Response(404)

    with BiliHttpClient(transport=httpx.MockTransport(edge_handler)) as http:
        with pytest.raises(NetworkError) as exc_loop:
            http.resolve_redirect("https://b23.tv/loop", max_hops=3)
        assert exc_loop.value.code == ErrorCode.BAD_RESPONSE

        with pytest.raises(NetworkError) as exc_loc:
            http.resolve_redirect("https://b23.tv/malformed-loc")
        assert exc_loc.value.code == ErrorCode.BAD_RESPONSE

        assert http.resolve_redirect("https://b23.tv/plain-ok") == "https://b23.tv/plain-ok"

        with pytest.raises(NetworkError) as exc_302:
            http.get_json("https://api.bilibili.com/api-302")
        assert exc_302.value.code == ErrorCode.BAD_RESPONSE

        with pytest.raises(NetworkError) as exc_utf8:
            http.get_text("https://api.bilibili.com/bad-utf8")
        assert exc_utf8.value.code == ErrorCode.BAD_RESPONSE

    # 2) Concurrent ensure_device_cookies hits finger/spi only once; transient error doesn't latch
    spi_calls = 0
    spi_lock = threading.Lock()
    fail_first = {"mode": "ok"}

    def spi_handler(request: httpx.Request) -> httpx.Response:
        nonlocal spi_calls
        assert request.url.path == "/x/frontend/finger/spi"
        with spi_lock:
            spi_calls += 1
        if fail_first["mode"] == "412":
            return httpx.Response(412)
        if fail_first["mode"] == "500":
            fail_first["mode"] = "ok"
            return httpx.Response(500)
        return httpx.Response(200, json={"code": 0, "data": {"b_3": "b3_val", "b_4": "b4_val"}})

    with BiliHttpClient(transport=httpx.MockTransport(spi_handler)) as http:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: http.ensure_device_cookies(), range(4)))
        assert spi_calls == 1
        assert http.cookies.get("buvid3") == "b3_val"
        assert http.cookies.get("buvid4") == "b4_val"
        assert http.cookies.get("b_nut") is not None

    fail_first["mode"] = "500"
    spi_calls = 0
    with BiliHttpClient(transport=httpx.MockTransport(spi_handler)) as http_retry:
        http_retry.ensure_device_cookies()
        assert http_retry.cookies.get("buvid3") is None
        http_retry.ensure_device_cookies()
        assert spi_calls == 2
        assert http_retry.cookies.get("buvid3") == "b3_val"

    fail_first["mode"] = "412"
    with (
        BiliHttpClient(transport=httpx.MockTransport(spi_handler)) as http_412,
        pytest.raises(RateLimitedError),
    ):
        http_412.ensure_device_cookies()
