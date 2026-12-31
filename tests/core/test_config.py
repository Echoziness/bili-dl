"""Unit tests for config loading, validation, export, and proxy resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from bili_dl.core import (
    AppConfig,
    CommentDefaults,
    CommentFields,
    CommentSort,
    ConfigError,
    ConflictPolicy,
    DownloadDefaults,
    ErrorCode,
    MediaMode,
    NetworkConfig,
    PathsConfig,
    QualityPreference,
    SubtitleDefaults,
    dump_config_toml,
    load_config,
    proxy_display_label,
    resolve_proxy,
    strip_proxy_credentials,
    write_config,
)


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


def test_proxy_credential_redaction_and_display() -> None:
    assert strip_proxy_credentials("http://user:secret@proxy.local:7890") is None
    assert strip_proxy_credentials("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    assert proxy_display_label("") == "直连"
    assert proxy_display_label("http://user:secret@proxy.local:7890") == "http://proxy.local:7890"


def test_load_and_write_config_roundtrip(tmp_path: Path) -> None:
    assert load_config(tmp_path / "absent.toml") == AppConfig()

    cfg = AppConfig(
        paths=PathsConfig(output_dir=tmp_path / "v", audio_dir=tmp_path / "a"),
        network=NetworkConfig(proxy="http://user:secret@127.0.0.1:7890", timeout=20.0),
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
    assert "secret" not in target.read_text(encoding="utf-8")

    reloaded = load_config(target)
    assert reloaded.paths.output_dir == tmp_path / "v"
    assert reloaded.network.proxy is None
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


def test_load_config_parse_and_io_errors(tmp_path: Path) -> None:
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


@pytest.mark.parametrize(
    "content",
    [
        "version = 99\n",
        "unknown_top = 1\n",
        "[network]\nproxy = 123\n",
        "[network]\ninsecure = true\n",
        "[network]\ntimeout = 0\n",
        '[download]\nmode = "bogus"\n',
        "[download]\nunknown_key = true\n",
        "[subtitles]\nlanguages = [123]\n",
    ],
)
def test_load_config_rejects_invalid_schema(tmp_path: Path, content: str) -> None:
    f = tmp_path / "invalid.toml"
    f.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError) as exc_inv:
        load_config(f)
    assert exc_inv.value.code == ErrorCode.CONFIG_INVALID


def test_load_config_expands_tilde_and_dumps_version_header(tmp_path: Path) -> None:
    tilde_cfg = tmp_path / "tilde.toml"
    tilde_cfg.write_text('[paths]\noutput_dir = "~/custom_bili"\n', encoding="utf-8")
    assert load_config(tilde_cfg).paths.output_dir == Path.home() / "custom_bili"
    assert "version = 1" in dump_config_toml(AppConfig())


@pytest.mark.parametrize(
    "bad_proxy",
    [
        "socks4://127.0.0.1:1080",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:0",
        "http://127.0.0.1:abc",
    ],
)
def test_validate_proxy_rejects_unsupported_scheme_and_invalid_ports(bad_proxy: str) -> None:
    from bili_dl.core.config import validate_proxy

    with pytest.raises(ConfigError) as exc_info:
        validate_proxy(bad_proxy)
    assert exc_info.value.code == ErrorCode.CONFIG_INVALID


def test_config_rejects_non_finite_timeout_and_escapes_del_in_toml(tmp_path: Path) -> None:
    from bili_dl.core.config import _toml_str

    for bad in ("nan", "inf", "-inf"):
        cfg_file = tmp_path / f"bad_{bad}.toml"
        cfg_file.write_text(f"version = 1\n\n[network]\ntimeout = {bad}\n", encoding="utf-8")
        with pytest.raises(ConfigError) as exc_info:
            load_config(cfg_file)
        assert exc_info.value.code == ErrorCode.CONFIG_INVALID

    escaped = _toml_str("a\x7fb")
    assert "\x7f" not in escaped and "\\u007f" in escaped


def test_load_config_rejects_non_utf8_bytes_as_config_parse_error(tmp_path: Path) -> None:
    gbk_cfg = tmp_path / "gbk_config.toml"
    gbk_cfg.write_bytes('[paths]\noutput_dir = "C:/下载/测试"\n'.encode("gbk"))

    with pytest.raises(ConfigError) as exc_info:
        load_config(gbk_cfg)
    assert exc_info.value.code == ErrorCode.CONFIG_PARSE
