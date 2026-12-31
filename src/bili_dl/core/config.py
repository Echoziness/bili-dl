"""Typed configuration model, strict TOML loading, proxy resolution, and export."""

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
import tomllib
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .errors import ConfigError, ErrorCode
from .fs import sanitize_segment
from .models import (
    AudioCodecPreference,
    CommentFields,
    CommentSort,
    ConflictPolicy,
    MediaMode,
    QualityPreference,
    StorageBucket,
    VideoCodecPreference,
)
from .paths import (
    default_audio_dir,
    default_doc_dir,
    default_session_dir,
    default_video_dir,
    expand_path,
)

CONFIG_SCHEMA_VERSION = 1
_VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
_TOP_LEVEL_KEYS = frozenset({"version", "paths", "network", "download", "subtitles", "comments"})


@dataclass(frozen=True)
class PathsConfig:
    output_dir: Optional[Path] = None
    audio_dir: Optional[Path] = None
    doc_dir: Optional[Path] = None
    session_dir: Optional[Path] = None


@dataclass(frozen=True)
class NetworkConfig:
    proxy: Optional[str] = None
    timeout: float = 15.0


@dataclass(frozen=True)
class DownloadDefaults:
    mode: MediaMode = MediaMode.ALL
    conflict: ConflictPolicy = ConflictPolicy.SKIP
    quality: QualityPreference = QualityPreference.BEST
    vcodec: VideoCodecPreference = VideoCodecPreference.ANY
    acodec: AudioCodecPreference = AudioCodecPreference.ANY
    filename_template: Optional[str] = None


@dataclass(frozen=True)
class SubtitleDefaults:
    languages: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommentDefaults:
    sort: CommentSort = CommentSort.NEWEST
    fields: CommentFields = CommentFields.LEAN


@dataclass(frozen=True)
class AppConfig:
    """Validated runtime configuration with explicit defaults."""

    version: int = CONFIG_SCHEMA_VERSION
    paths: PathsConfig = field(default_factory=PathsConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    download: DownloadDefaults = field(default_factory=DownloadDefaults)
    subtitles: SubtitleDefaults = field(default_factory=SubtitleDefaults)
    comments: CommentDefaults = field(default_factory=CommentDefaults)

    def resolve_dir(
        self,
        bucket: StorageBucket,
        *,
        override: Optional[Path] = None,
        subdir: Optional[str] = None,
    ) -> Path:
        """Single source of truth for resolving an output bucket directory and optional subdir."""
        if override is not None:
            base = expand_path(override)
        elif bucket == StorageBucket.VIDEO:
            base = self.paths.output_dir or default_video_dir()
        elif bucket == StorageBucket.AUDIO:
            base = self.paths.audio_dir or default_audio_dir()
        else:
            base = self.paths.doc_dir or default_doc_dir()

        if subdir is not None:
            collapsed = " ".join(subdir.split())
            if collapsed:
                clean = sanitize_segment(collapsed, max_bytes=100, fallback="")
                if clean:
                    return base / clean
        return base

    def resolved_output_dir(
        self, override: Optional[Path] = None, *, subdir: Optional[str] = None
    ) -> Path:
        return self.resolve_dir(StorageBucket.VIDEO, override=override, subdir=subdir)

    def resolved_audio_dir(
        self, override: Optional[Path] = None, *, subdir: Optional[str] = None
    ) -> Path:
        return self.resolve_dir(StorageBucket.AUDIO, override=override, subdir=subdir)

    def resolved_doc_dir(
        self, override: Optional[Path] = None, *, subdir: Optional[str] = None
    ) -> Path:
        return self.resolve_dir(StorageBucket.DOC, override=override, subdir=subdir)

    def resolved_session_dir(self, override: Optional[Path] = None) -> Path:
        if override is not None:
            return expand_path(override)
        return self.paths.session_dir or default_session_dir()

    def resolved_proxy(
        self,
        override: Optional[str] = None,
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> str:
        return resolve_proxy(override, self.network.proxy, env=env)


def validate_proxy(value: str) -> str:
    """Validate proxy URL syntax; empty string explicitly represents direct connection."""
    if value == "":
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "代理地址格式或端口号无效") from exc
    if parsed.scheme.lower() not in _VALID_PROXY_SCHEMES or not parsed.hostname:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            "代理地址必须包含有效协议（http/https/socks5/socks5h）与主机名",
        )
    if port is not None and port <= 0:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "代理端口号必须在 1-65535 之间")
    return value


def resolve_proxy(
    override: Optional[str],
    config_proxy: Optional[str],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Resolve proxy with strict precedence: override > config > env > direct.

    Preserves the distinction between ``None`` (unset) and ``""`` (explicit direct).
    """
    chosen = override if override is not None else config_proxy
    if chosen is not None:
        return validate_proxy(chosen)
    source = os.environ if env is None else env
    raw = (
        source.get("HTTPS_PROXY")
        or source.get("https_proxy")
        or source.get("HTTP_PROXY")
        or source.get("http_proxy")
        or ""
    )
    return validate_proxy(raw)


def strip_proxy_credentials(proxy: Optional[str]) -> Optional[str]:
    """Omit proxy URLs that contain embedded credentials before persisting config."""
    if proxy is None or proxy == "":
        return proxy
    try:
        parsed = urllib.parse.urlsplit(proxy)
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return proxy


def proxy_display_label(proxy: str) -> str:
    """Display-safe proxy summary that never leaks embedded username or password."""
    if not proxy:
        return "直连"
    try:
        parsed = urllib.parse.urlsplit(proxy)
        if not parsed.hostname:
            return "已设置"
        port = f":{parsed.port}" if parsed.port is not None else ""
        return f"{parsed.scheme}://{parsed.hostname}{port}"
    except ValueError:
        return "已设置"


def _expect_table(data: Mapping[str, Any], name: str, allowed: frozenset[str]) -> Mapping[str, Any]:
    raw = data.get(name)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"配置节 [{name}] 必须是表（table）")
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"配置节 [{name}] 包含未知字段：{', '.join(unknown)}",
        )
    return raw


def _expect_optional_path(table: Mapping[str, Any], key: str) -> Optional[Path]:
    raw = table.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"配置项 {key} 必须是非空路径字符串")
    return expand_path(raw)


def _expect_enum(table: Mapping[str, Any], key: str, enum_cls: Any, default: Any) -> Any:
    raw = table.get(key)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"配置项 {key} 必须是字符串")
    try:
        return enum_cls(raw)
    except ValueError as exc:
        valid = ", ".join(member.value for member in enum_cls)
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"配置项 {key} 的值无效（可选：{valid}）",
        ) from exc


def load_config(path: Path) -> AppConfig:
    """Load and strictly validate a TOML config file.

    Returns default :class:`AppConfig` if *path* does not exist.
    Raises :class:`ConfigError` on permission/I/O failures, malformed TOML,
    or invalid field types/values.
    """
    try:
        if not path.exists():
            return AppConfig()
        with path.open("rb") as stream:
            data: dict[str, Any] = tomllib.load(stream)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(
            ErrorCode.CONFIG_PARSE,
            f"配置文件 {path} 编码（需 UTF-8）或 TOML 语法错误: {exc}",
        ) from exc
    except OSError as exc:
        raise ConfigError(ErrorCode.CONFIG_IO, f"无法读取配置文件 {path}: {exc}") from exc

    unknown_top = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown_top:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"配置文件包含未知顶层字段：{', '.join(unknown_top)}",
        )

    version_raw = data.get("version", CONFIG_SCHEMA_VERSION)
    if isinstance(version_raw, bool) or not isinstance(version_raw, int):
        raise ConfigError(ErrorCode.CONFIG_INVALID, "配置项 version 必须是整数")
    if version_raw != CONFIG_SCHEMA_VERSION:
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            f"不支持的配置版本 {version_raw}（当前仅支持 version = {CONFIG_SCHEMA_VERSION}）",
        )

    paths_tbl = _expect_table(
        data, "paths", frozenset({"output_dir", "audio_dir", "doc_dir", "session_dir"})
    )
    net_tbl = _expect_table(data, "network", frozenset({"proxy", "timeout"}))
    dl_tbl = _expect_table(
        data,
        "download",
        frozenset({"mode", "conflict", "quality", "vcodec", "acodec", "filename_template"}),
    )
    sub_tbl = _expect_table(data, "subtitles", frozenset({"languages"}))
    cmt_tbl = _expect_table(data, "comments", frozenset({"sort", "fields"}))

    proxy_raw = net_tbl.get("proxy")
    if proxy_raw is not None:
        if not isinstance(proxy_raw, str):
            raise ConfigError(ErrorCode.CONFIG_INVALID, "配置项 network.proxy 必须是字符串")
        validate_proxy(proxy_raw)

    timeout_raw = net_tbl.get("timeout", 15.0)
    if (
        isinstance(timeout_raw, bool)
        or not isinstance(timeout_raw, (int, float))
        or not math.isfinite(timeout_raw)
        or timeout_raw <= 0
    ):
        raise ConfigError(ErrorCode.CONFIG_INVALID, "配置项 network.timeout 必须是正数")

    template_raw = dl_tbl.get("filename_template")
    if template_raw is not None and (not isinstance(template_raw, str) or not template_raw.strip()):
        raise ConfigError(
            ErrorCode.CONFIG_INVALID, "配置项 download.filename_template 必须是非空字符串"
        )

    langs_raw = sub_tbl.get("languages", [])
    if not isinstance(langs_raw, list) or any(
        not isinstance(item, str) or not item.strip() for item in langs_raw
    ):
        raise ConfigError(
            ErrorCode.CONFIG_INVALID, "配置项 subtitles.languages 必须是非空字符串列表"
        )

    return AppConfig(
        version=version_raw,
        paths=PathsConfig(
            output_dir=_expect_optional_path(paths_tbl, "output_dir"),
            audio_dir=_expect_optional_path(paths_tbl, "audio_dir"),
            doc_dir=_expect_optional_path(paths_tbl, "doc_dir"),
            session_dir=_expect_optional_path(paths_tbl, "session_dir"),
        ),
        network=NetworkConfig(
            proxy=proxy_raw,
            timeout=float(timeout_raw),
        ),
        download=DownloadDefaults(
            mode=_expect_enum(dl_tbl, "mode", MediaMode, MediaMode.ALL),
            conflict=_expect_enum(dl_tbl, "conflict", ConflictPolicy, ConflictPolicy.SKIP),
            quality=_expect_enum(dl_tbl, "quality", QualityPreference, QualityPreference.BEST),
            vcodec=_expect_enum(dl_tbl, "vcodec", VideoCodecPreference, VideoCodecPreference.ANY),
            acodec=_expect_enum(dl_tbl, "acodec", AudioCodecPreference, AudioCodecPreference.ANY),
            filename_template=template_raw,
        ),
        subtitles=SubtitleDefaults(languages=tuple(item.strip() for item in langs_raw)),
        comments=CommentDefaults(
            sort=_expect_enum(cmt_tbl, "sort", CommentSort, CommentSort.NEWEST),
            fields=_expect_enum(cmt_tbl, "fields", CommentFields, CommentFields.LEAN),
        ),
    )


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def dump_config_toml(cfg: AppConfig, *, strip_proxy_auth: bool = True) -> str:
    """Serialize *cfg* into a clean, validated v1 TOML document."""
    lines = [
        "# bili-dl v1 configuration. CLI flags override these defaults.",
        f"version = {cfg.version}",
        "",
        "[paths]",
    ]
    if cfg.paths.output_dir is not None:
        lines.append(f"output_dir = {_toml_str(str(cfg.paths.output_dir))}")
    if cfg.paths.audio_dir is not None:
        lines.append(f"audio_dir = {_toml_str(str(cfg.paths.audio_dir))}")
    if cfg.paths.doc_dir is not None:
        lines.append(f"doc_dir = {_toml_str(str(cfg.paths.doc_dir))}")
    if cfg.paths.session_dir is not None:
        lines.append(f"session_dir = {_toml_str(str(cfg.paths.session_dir))}")

    lines.extend(["", "[network]"])
    proxy = strip_proxy_credentials(cfg.network.proxy) if strip_proxy_auth else cfg.network.proxy
    if proxy is not None:
        lines.append(f"proxy = {_toml_str(proxy)}")
    lines.append(f"timeout = {cfg.network.timeout:g}")

    lines.extend(
        [
            "",
            "[download]",
            f"mode = {_toml_str(cfg.download.mode.value)}",
            f"conflict = {_toml_str(cfg.download.conflict.value)}",
            f"quality = {_toml_str(cfg.download.quality.value)}",
            f"vcodec = {_toml_str(cfg.download.vcodec.value)}",
            f"acodec = {_toml_str(cfg.download.acodec.value)}",
        ]
    )
    if cfg.download.filename_template is not None:
        lines.append(f"filename_template = {_toml_str(cfg.download.filename_template)}")

    langs = ", ".join(_toml_str(item) for item in cfg.subtitles.languages)
    lines.extend(
        [
            "",
            "[subtitles]",
            f"languages = [{langs}]",
            "",
            "[comments]",
            f"sort = {_toml_str(cfg.comments.sort.value)}",
            f"fields = {_toml_str(cfg.comments.fields.value)}",
            "",
        ]
    )
    payload = "\n".join(lines)
    tomllib.loads(payload)
    return payload


def write_config(
    path: Path,
    cfg: AppConfig,
    *,
    overwrite: bool = False,
    strip_proxy_auth: bool = True,
) -> Path:
    """Persist *cfg* safely; never overwrites an existing file unless ``overwrite=True``."""
    payload = dump_config_toml(cfg, strip_proxy_auth=strip_proxy_auth)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not overwrite:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(payload)
            except BaseException:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
                raise
            return path

        temp_path: Optional[Path] = None
        try:
            fd, raw = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=path.parent)
            temp_path = Path(raw)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                with contextlib.suppress(OSError):
                    os.chmod(temp_path, 0o600)
                stream.write(payload)
            os.replace(temp_path, path)
            temp_path = None
        finally:
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    temp_path.unlink(missing_ok=True)
    except FileExistsError as exc:
        raise ConfigError(ErrorCode.FILE_CONFLICT, f"配置文件已存在，未覆盖：{path}") from exc
    except OSError as exc:
        raise ConfigError(ErrorCode.CONFIG_IO, f"无法写入配置文件 {path}: {exc}") from exc
    return path
