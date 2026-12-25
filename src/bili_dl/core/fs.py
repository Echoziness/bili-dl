"""Safe filename template rendering, conflict policies, and atomic staging."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import string
import tempfile
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Optional

from .errors import ConfigError, ErrorCode, MediaError
from .models import ConflictPolicy

DEFAULT_SINGLE_TEMPLATE = "{title} [{bvid}]"
DEFAULT_MULTI_TEMPLATE = "{title} [{bvid}] p{part}"

ALLOWED_TEMPLATE_FIELDS = frozenset(
    {"title", "bvid", "aid", "part", "part_title", "owner", "lan", "root_id", "sort"}
)

_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_FORMAT_SPEC_SAFE = re.compile(r"^[0-9]*d?$")


def sanitize_segment(value: str, *, max_bytes: int = 150, fallback: str = "item") -> str:
    """Sanitize one path component safely across Windows, macOS, and Linux."""
    clean = _ILLEGAL_CHARS.sub("_", value).strip(" .")
    clean = clean.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").strip(" .")
    if not clean or clean in {".", ".."}:
        return fallback
    stem = clean.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        clean = f"{clean}_"
    return clean


def _render_segment(segment: str, variables: Mapping[str, str | int]) -> str:
    parts: list[str] = []
    try:
        parsed = list(string.Formatter().parse(segment))
    except ValueError as exc:
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"文件名模板语法无效：{segment}") from exc

    for literal, field_name, format_spec, conversion in parsed:
        if literal:
            parts.append(literal)
        if field_name is None:
            continue
        if conversion is not None:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "文件名模板不支持转换标志")
        if field_name not in ALLOWED_TEMPLATE_FIELDS:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"文件名模板包含不支持的占位符：{{{field_name}}}",
            )
        if format_spec and not _FORMAT_SPEC_SAFE.fullmatch(format_spec):
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"文件名模板格式说明符不受支持：{format_spec}",
            )
        value = variables.get(field_name)
        if value is None:
            continue
        try:
            parts.append(format(value, format_spec) if format_spec else str(value))
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"文件名模板占位符 {{{field_name}}} 格式化失败",
            ) from exc
    return "".join(parts)


def render_output_path(
    root_dir: Path,
    template: str,
    variables: Mapping[str, str | int],
    *,
    extension: str,
    fallback_stem: str = "output",
) -> Path:
    """Render a relative template strictly confined inside *root_dir*."""
    raw = template.strip()
    if not raw:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "文件名模板不能为空")
    if "\\" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ConfigError(
            ErrorCode.CONFIG_INVALID,
            "文件名模板必须是使用正斜杠的相对路径，不能包含绝对路径或反斜杠",
        )

    raw_segments = raw.split("/")
    sanitized: list[str] = []
    for index, seg in enumerate(raw_segments):
        if seg in {"", ".", ".."}:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "文件名模板包含非法路径片段")
        rendered = _render_segment(seg, variables)
        if index == len(raw_segments) - 1:
            clean = sanitize_segment(rendered, fallback=fallback_stem)
            ext = extension.lstrip(".")
            sanitized.append(f"{clean}.{ext}" if ext else clean)
        else:
            sanitized.append(sanitize_segment(rendered, max_bytes=100, fallback="folder"))

    resolved_root = root_dir.resolve()
    candidate = resolved_root.joinpath(*sanitized).resolve()
    if not candidate.is_relative_to(resolved_root) or candidate == resolved_root:
        raise ConfigError(ErrorCode.CONFIG_INVALID, "文件名模板解析结果越界，已拒绝")
    return root_dir.joinpath(*sanitized)


def _is_non_empty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _next_renamed_path(path: Path) -> Path:
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def resolve_destination(target: Path, policy: ConflictPolicy) -> tuple[Path, bool]:
    """Determine final path and whether an existing complete file should be skipped.

    Returns ``(resolved_path, should_skip)``.
    """
    if target.is_dir():
        raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"目标路径是已存在的目录：{target}")
    if not target.exists():
        return target, False
    if policy == ConflictPolicy.SKIP:
        if _is_non_empty_file(target):
            return target, True
        return target, False
    if policy == ConflictPolicy.OVERWRITE:
        return target, False
    return _next_renamed_path(target), False


@contextlib.contextmanager
def staging_dir(root_dir: Path, *, prefix: str = ".bili-dl-stage-") -> Iterator[Path]:
    """Create a same-volume hidden staging directory and always remove it afterwards."""
    try:
        root_dir.mkdir(parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix=prefix, dir=root_dir))
    except OSError as exc:
        raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"无法创建临时工作目录：{exc}") from exc
    try:
        yield path
    finally:
        for attempt in range(3):
            try:
                shutil.rmtree(path, ignore_errors=False)
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt == 2:
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    time.sleep(0.05)


def atomic_publish(
    staged_file: Path,
    destination: Path,
    policy: ConflictPolicy,
) -> tuple[Path, bool]:
    """Atomically move *staged_file* into *destination* respecting *policy*.

    Returns ``(published_path, skipped)``. On ``SKIP`` if *destination* became a
    non-empty file concurrently, removes *staged_file* and returns ``skipped=True``.
    """
    final_path, should_skip = resolve_destination(destination, policy)
    if should_skip:
        with contextlib.suppress(OSError):
            staged_file.unlink(missing_ok=True)
        return final_path, True
    try:
        final_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged_file, final_path)
    except OSError as exc:
        raise MediaError(
            ErrorCode.FILESYSTEM_ERROR, f"无法发布输出文件 {final_path}: {exc}"
        ) from exc
    return final_path, False


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str = "\n",
    mode: Optional[int] = None,
) -> Path:
    """Write text atomically in *path.parent* and replace *path*."""
    temp_path: Optional[Path] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temp_path = Path(raw)
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as stream:
            if mode is not None:
                with contextlib.suppress(OSError):
                    os.chmod(temp_path, mode)
            stream.write(content)
        os.replace(temp_path, path)
        temp_path = None
    except OSError as exc:
        raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"无法写入文件 {path}: {exc}") from exc
    finally:
        if temp_path is not None:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
    return path
