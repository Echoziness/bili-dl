"""Unit tests for bili_dl.media.cdn PCDN/UPOS classification and candidate URL ranking."""

from __future__ import annotations

from bili_dl.media import cdn


def test_pcdn_and_upos_url_classification() -> None:
    pcdn_urls = [
        "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/123-1-30080.m4s?os=bcache",
        "https://mcdn.bilivideo.com/v1/resource/123.m4s",
        "https://edge.mcdn.bilivideo.net/v1/resource/123.m4s",
        "https://b-baaa4jp77h.edge.mountaintoys.cn/upgcxcode/04/123.m4s?os=mcdn",
        "https://12345.v1d.szbdyd.com/upgcxcode/04/123.m4s",
        "https://node1.ppio.bilivideo.com/upgcxcode/04/123.m4s",
        "https://xy58x144x119x130xy.future-edge.example.cn/v1/resource/123.m4s",
        "https://pcdn-gz.biliapi.net/upgcxcode/04/123.m4s",
        "https://114.114.114.114:4480/v1/resource/123.m4s",
        "https://cn-jsnt-ct-01-01.bilivideo.com/upgcxcode/04/123.m4s?os=mcdn",
    ]
    for url in pcdn_urls:
        assert cdn.is_pcdn_url(url) is True, url
        assert cdn.is_upos_url(url) is False, url

    upos_urls = [
        "https://upos-sz-estgoss.bilivideo.com/upgcxcode/04/123-1-30080.m4s?os=estgoss",
        "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/04/123-1-30080.m4s?os=hwo1bv",
        "https://upos-sz-mirrorcoso1.bilivideo.cn/upgcxcode/04/123.m4s",
        "https://upos-hz-mirrorakam.akamaized.net/upgcxcode/04/123.m4s?os=akam",
    ]
    for url in upos_urls:
        assert cdn.is_upos_url(url) is True, url
        assert cdn.is_pcdn_url(url) is False, url

    assert cdn.is_upos_url("https://upos-fake.mcdn.bilivideo.cn/v1/resource/123.m4s") is False
    assert cdn.is_pcdn_url("https://upos-fake.mcdn.bilivideo.cn/v1/resource/123.m4s") is True

    for url in (
        "https://cn-hbyc-ct-01-05.bilivideo.com/upgcxcode/04/123.m4s?os=bcache",
        "https://notmcdn.bilivideo.cn/upgcxcode/04/123.m4s",
        "https://upos-untrusted.example.com/upgcxcode/04/123.m4s",
        "http://127.0.0.1:8080/video.mp4",
        "ftp://upos-sz-estgoss.bilivideo.com/file.m4s",
        "not-a-url",
    ):
        assert cdn.is_pcdn_url(url) is False, url
        assert cdn.is_upos_url(url) is False, url


def test_prefer_commercial_url_priority_and_preservation() -> None:
    mcdn = "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/1-1-100026.m4s?os=bcache"
    mountain = "https://b-baaa1.edge.mountaintoys.cn/upgcxcode/1-1-100026.m4s?os=mcdn"
    bcache = "https://cn-jsnt-ct-01-11.bilivideo.com/upgcxcode/1-1-100026.m4s?os=bcache"
    upos = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/1-1-100026.m4s?os=hwo1bv"

    assert cdn.prefer_commercial_url(mcdn, [mountain, bcache, upos]) == (upos, True)
    assert cdn.prefer_commercial_url(mcdn, [mountain, bcache]) == (bcache, True)
    assert cdn.prefer_commercial_url(mcdn, [mountain]) == (mcdn, False)
    assert cdn.prefer_commercial_url(bcache, [upos]) == (bcache, False)
    assert cdn.prefer_commercial_url(upos, [bcache]) == (upos, False)
    assert cdn.prefer_commercial_url(mcdn, ["", "file:///etc/passwd", upos]) == (upos, True)


def test_rank_stream_urls_orders_upos_then_non_pcdn_then_pcdn_and_deduplicates() -> None:
    mcdn = "https://xy27x159x98x116xy.mcdn.bilivideo.cn/v1/resource/1.m4s?os=bcache"
    mountain = "https://b-baaa1.edge.mountaintoys.cn/upgcxcode/1.m4s?os=mcdn"
    bcache = "https://cn-jsnt-ct-01-11.bilivideo.com/upgcxcode/1.m4s?os=bcache"
    upos_1 = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/1.m4s?os=hwo1bv"
    upos_2 = "https://upos-sz-estgoss.bilivideo.com/upgcxcode/1.m4s?os=estgoss"

    ranked = cdn.rank_stream_urls(
        mcdn,
        [mountain, bcache, upos_1, "", "file:///etc/passwd", upos_1, upos_2, mcdn],
    )
    assert ranked == (upos_1, upos_2, bcache, mcdn, mountain)


def test_rank_stream_urls_interleaves_distinct_hosts_within_tier() -> None:
    hw_a = "https://upos-sz-mirrorhw.bilivideo.com/1.m4s?n=1"
    hw_b = "https://upos-sz-mirrorhw.bilivideo.com/1.m4s?n=2"
    hwb = "https://upos-sz-mirrorhwb.bilivideo.com/1.m4s?n=3"
    assert cdn.rank_stream_urls(hw_a, [hw_b, hwb]) == (hw_a, hwb, hw_b)
