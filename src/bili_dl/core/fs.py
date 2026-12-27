"""Safe filename template rendering, conflict policies, and atomic staging."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import string
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Optional

from .errors import ConfigError, ErrorCode, MediaError
from .events import CancelToken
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
_FORMAT_SPEC_SAFE = re.compile(r"^0?[0-9]{1,2}d?$")
_TRUNCATABLE_FIELDS = frozenset({"title", "part_title", "owner"})
_DEFAULT_STEM_MAX_BYTES = 200
_DIR_SEGMENT_MAX_BYTES = 100


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_segment(value: str, *, max_bytes: int = 150, fallback: str = "item") -> str:
    """Sanitize one path component safely across Windows, macOS, and Linux."""
    clean = _ILLEGAL_CHARS.sub("_", value).strip(" .")
    clean = _truncate_utf8(clean, max_bytes).strip(" .")
    if not clean or clean in {".", ".."}:
        return fallback
    stem = clean.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        trimmed = _truncate_utf8(clean, max(1, max_bytes - 1)).strip(" .")
        clean = f"_{trimmed}" if trimmed else fallback
    return clean


def _parse_segment_tokens(
    segment: str, variables: Mapping[str, str | int]
) -> list[tuple[bool, str]]:
    tokens: list[tuple[bool, str]] = []
    try:
        parsed = list(string.Formatter().parse(segment))
    except ValueError as exc:
        raise ConfigError(ErrorCode.CONFIG_INVALID, f"文件名模板语法无效：{segment}") from exc

    for literal, field_name, format_spec, conversion in parsed:
        if literal:
            tokens.append((False, literal))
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
            rendered = format(value, format_spec) if format_spec else str(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                ErrorCode.CONFIG_INVALID,
                f"文件名模板占位符 {{{field_name}}} 格式化失败",
            ) from exc
        tokens.append((field_name in _TRUNCATABLE_FIELDS, rendered))
    return tokens


def _render_segment_within_budget(
    segment: str,
    variables: Mapping[str, str | int],
    *,
    max_bytes: int,
) -> str:
    tokens = _parse_segment_tokens(segment, variables)
    cleaned = [(trunc, _ILLEGAL_CHARS.sub("_", text)) for trunc, text in tokens]
    fixed_bytes = sum(len(text.encode("utf-8")) for trunc, text in cleaned if not trunc)
    trunc_indices = [i for i, (trunc, _) in enumerate(cleaned) if trunc]
    if not trunc_indices:
        return "".join(text for _, text in cleaned)

    remaining = max(0, max_bytes - fixed_bytes)
    total_trunc_bytes = sum(len(cleaned[i][1].encode("utf-8")) for i in trunc_indices)
    if total_trunc_bytes <= remaining:
        return "".join(text for _, text in cleaned)

    # Distribute remaining byte budget across truncatable fields (title/part_title/owner)
    # while keeping identity fields (bvid/part/lan/root_id) intact.
    ordered = sorted(trunc_indices, key=lambda idx: len(cleaned[idx][1].encode("utf-8")))
    allocated: dict[int, str] = {}
    slots_left = len(ordered)
    budget_left = remaining
    for idx in ordered:
        text = cleaned[idx][1]
        share = budget_left // slots_left if slots_left else 0
        raw_len = len(text.encode("utf-8"))
        if raw_len <= share:
            allocated[idx] = text
            budget_left -= raw_len
        else:
            trimmed = _truncate_utf8(text, share).rstrip(" .")
            allocated[idx] = trimmed
            budget_left -= len(trimmed.encode("utf-8"))
        slots_left -= 1

    return "".join(allocated.get(i, text) for i, (_, text) in enumerate(cleaned))


def _canonical_path(path: Path) -> Path:
    """Resolve *path* consistently, normalizing Windows extended-length ``\\\\?\\`` drive prefixes."""
    raw = str(path.resolve())
    if os.name == "nt" and raw.startswith("\\\\?\\") and len(raw) >= 6 and raw[5] == ":":
        raw = raw[4:]
    return Path(raw)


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
    ext = extension.lstrip(".")
    ext_bytes = len(f".{ext}".encode()) if ext else 0
    leaf_budget = max(32, min(_DEFAULT_STEM_MAX_BYTES, 240 - ext_bytes))

    sanitized: list[str] = []
    for index, seg in enumerate(raw_segments):
        if seg in {"", ".", ".."}:
            raise ConfigError(ErrorCode.CONFIG_INVALID, "文件名模板包含非法路径片段")
        if index == len(raw_segments) - 1:
            rendered = _render_segment_within_budget(seg, variables, max_bytes=leaf_budget)
            clean = sanitize_segment(rendered, max_bytes=leaf_budget, fallback=fallback_stem)
            sanitized.append(f"{clean}.{ext}" if ext else clean)
        else:
            rendered = _render_segment_within_budget(
                seg, variables, max_bytes=_DIR_SEGMENT_MAX_BYTES
            )
            sanitized.append(
                sanitize_segment(rendered, max_bytes=_DIR_SEGMENT_MAX_BYTES, fallback="folder")
            )

    resolved_root = _canonical_path(root_dir)
    candidate = _canonical_path(resolved_root.joinpath(*sanitized))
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


_WIN_REPLACE_DELAYS = (0.05, 0.1, 0.2, 0.4)
_MAX_RENAME_ATTEMPTS = 1000


def _replace_with_retry(src: Path, dst: Path) -> None:
    """Replace *dst* with *src*, retrying briefly on Windows AV/Explorer locks."""
    if os.name != "nt":
        os.replace(src, dst)
        return
    for delay in _WIN_REPLACE_DELAYS:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(src, dst)


def _link_without_overwrite(src: Path, dst: Path) -> bool:
    """Atomically create *dst* without overwriting an existing file when hardlinks work.

    Returns ``True`` if published via hardlink, or ``False`` if hardlinks are
    unsupported on this filesystem (caller may fall back to ``os.replace``).
    Raises :class:`FileExistsError` if *dst* already exists.
    """
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:
        return False
    with contextlib.suppress(OSError):
        src.unlink(missing_ok=True)
    return True


@contextlib.contextmanager
def staging_dir(
    root_dir: Path,
    *,
    prefix: str = ".bili-dl-stage-",
    on_warning: Optional[Callable[[str, str], None]] = None,
) -> Iterator[Path]:
    """Create a same-volume hidden staging directory and always remove it afterwards."""
    try:
        root_dir.mkdir(parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix=prefix, dir=root_dir))
    except OSError as exc:
        raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"无法创建临时工作目录：{exc}") from exc
    try:
        yield path
    finally:
        cleanup_err: Optional[OSError] = None
        for attempt in range(3):
            try:
                shutil.rmtree(path, ignore_errors=False)
                cleanup_err = None
                break
            except FileNotFoundError:
                cleanup_err = None
                break
            except OSError as exc:
                cleanup_err = exc
                if attempt == 2:
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    time.sleep(0.05)
        if cleanup_err is not None and path.exists() and on_warning is not None:
            on_warning("staging_cleanup_failed", f"临时目录清理失败，可手动删除：{path}")


def _publish_rename(staged_file: Path, destination: Path) -> Path:
    candidate = _next_renamed_path(destination) if destination.exists() else destination
    for _ in range(_MAX_RENAME_ATTEMPTS):
        try:
            if _link_without_overwrite(staged_file, candidate):
                return candidate
            _replace_with_retry(staged_file, candidate)
            return candidate
        except FileExistsError:
            candidate = _next_renamed_path(destination)
    raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"无法为输出文件分配唯一重命名路径：{destination}")


def atomic_publish(
    staged_file: Path,
    destination: Path,
    policy: ConflictPolicy,
    *,
    cancel: Optional[CancelToken] = None,
) -> tuple[Path, bool]:
    """Atomically move *staged_file* into *destination* respecting *policy*.

    Returns ``(published_path, skipped)``. Checks *cancel* before replacing the
    destination so a cancelled task never publishes partial/unwanted output. On
    ``SKIP`` if *destination* became a non-empty file concurrently, removes
    *staged_file* and returns ``skipped=True``.
    """
    if cancel is not None and cancel.is_cancelled:
        with contextlib.suppress(OSError):
            staged_file.unlink(missing_ok=True)
        cancel.raise_if_cancelled()
    final_path, should_skip = resolve_destination(destination, policy)
    if should_skip:
        with contextlib.suppress(OSError):
            staged_file.unlink(missing_ok=True)
        return final_path, True
    try:
        final_path.parent.mkdir(parents=True, exist_ok=True)
        if policy == ConflictPolicy.RENAME:
            return _publish_rename(staged_file, destination), False
        if policy == ConflictPolicy.SKIP:
            try:
                if _link_without_overwrite(staged_file, final_path):
                    return final_path, False
            except FileExistsError:
                if _is_non_empty_file(final_path):
                    with contextlib.suppress(OSError):
                        staged_file.unlink(missing_ok=True)
                    return final_path, True
            _replace_with_retry(staged_file, final_path)
            return final_path, False
        _replace_with_retry(staged_file, final_path)
    except OSError as exc:
        raise MediaError(
            ErrorCode.FILESYSTEM_ERROR, f"无法发布输出文件 {final_path}: {exc}"
        ) from exc
    return final_path, False


def _posix_default_file_mode() -> int:
    """Compute ``0o666 & ~umask`` without global umask side effects on Linux."""
    proc_status = Path("/proc/self/status")
    try:
        if proc_status.is_file():
            for line in proc_status.read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("Umask:"):
                    return 0o666 & ~int(line.split(":", 1)[1].strip(), 8)
    except (OSError, ValueError):
        pass
    current = os.umask(0o022)
    os.umask(current)
    return 0o666 & ~current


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
        target_mode = mode
        if target_mode is None and os.name != "nt":
            target_mode = _posix_default_file_mode()
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as stream:
            if target_mode is not None:
                with contextlib.suppress(OSError):
                    os.chmod(temp_path, target_mode)
            stream.write(content)
        _replace_with_retry(temp_path, path)
        temp_path = None
    except OSError as exc:
        raise MediaError(ErrorCode.FILESYSTEM_ERROR, f"无法写入文件 {path}: {exc}") from exc
    finally:
        if temp_path is not None:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
    return path
