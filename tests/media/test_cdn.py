"""Unit tests for bili_dl.media.cdn PCDN/UPOS classification and play-info rewriting."""

from __future__ import annotations

from typing import Any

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


def test_rewrite_play_info_urls_all_sections_without_mutating_input() -> None:
    mcdn_v = "https://xy1x2x3x4xy.mcdn.bilivideo.cn/v1/resource/99-1-100026.m4s?os=bcache"
    upos_v = "https://upos-sz-mirrorhwo1.bilivideo.com/upgcxcode/99-1-100026.m4s?os=hwo1bv"
    mcdn_a = "https://b-baaa.edge.mountaintoys.cn/upgcxcode/99-1-30280.m4s?os=mcdn"
    upos_a = "https://upos-sz-estgoss.bilivideo.com/upgcxcode/99-1-30280.m4s?os=estgoss"
    mcdn_dolby = "https://123.v1d.szbdyd.com/upgcxcode/99-1-30250.m4s"
    bcache_dolby = "https://cn-zjjh-ct-04-06.bilivideo.com/upgcxcode/99-1-30250.m4s?os=bcache"
    mcdn_flac = "https://xy9x8x7x6xy.mcdn.bilivideo.cn/v1/resource/99-1-30251.m4s?os=bcache"
    upos_flac = "https://upos-sz-estgcos.bilivideo.com/upgcxcode/99-1-30251.m4s?os=estgcos"
    mcdn_durl = "https://xy1x1x1x1xy.mcdn.bilivideo.cn/v1/resource/legacy.mp4"
    upos_durl = "https://upos-sz-mirrorbd.bilivideo.com/upgcxcode/legacy.mp4"

    original: dict[str, Any] = {
        "dash": {
            "video": [
                {
                    "id": 80,
                    "baseUrl": mcdn_v,
                    "base_url": mcdn_v,
                    "backupUrl": [upos_v],
                    "backup_url": [upos_v],
                },
                {"id": 64, "baseUrl": upos_v, "backupUrl": [mcdn_v]},
            ],
            "audio": [{"id": 30280, "base_url": mcdn_a, "backup_url": [upos_a]}],
            "dolby": {"audio": [{"id": 30250, "baseUrl": mcdn_dolby, "backupUrl": [bcache_dolby]}]},
            "flac": {"audio": {"id": 30251, "baseUrl": mcdn_flac, "backupUrl": [upos_flac]}},
        },
        "durl": [{"url": mcdn_durl, "backup_url": [upos_durl], "length": 1000, "size": 2048}],
    }

    rewritten, count = cdn.rewrite_play_info_urls(original)
    assert count == 5
    assert original["dash"]["video"][0]["baseUrl"] == mcdn_v
    assert original["dash"]["video"][0]["base_url"] == mcdn_v
    assert original["dash"]["flac"]["audio"]["baseUrl"] == mcdn_flac
    assert original["durl"][0]["url"] == mcdn_durl

    assert rewritten["dash"]["video"][0]["baseUrl"] == upos_v
    assert rewritten["dash"]["video"][0]["base_url"] == upos_v
    assert rewritten["dash"]["video"][0]["backupUrl"] == [mcdn_v]
    assert rewritten["dash"]["video"][1]["baseUrl"] == upos_v
    assert rewritten["dash"]["audio"][0]["base_url"] == upos_a
    assert rewritten["dash"]["dolby"]["audio"][0]["baseUrl"] == bcache_dolby
    assert rewritten["dash"]["flac"]["audio"]["baseUrl"] == upos_flac
    assert rewritten["durl"][0]["url"] == upos_durl
