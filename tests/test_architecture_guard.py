"""AST import-boundary guard enforcing Clean Architecture layering across the package."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "bili_dl"

UI_DEPENDENCIES = frozenset(
    {
        "click",
        "rich",
        "textual",
        "prompt_toolkit",
        "questionary",
        "qrcode",
        "starlette",
        "uvicorn",
        "webview",
        "bili_dl.cli",
        "bili_dl.tui",
        "bili_dl.web",
    }
)

MEDIA_DEPENDENCIES = frozenset({"yt_dlp", "imageio_ffmpeg"})


def _imported_modules(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    modules: set[str] = set()
    rel = file_path.relative_to(SRC_ROOT).with_suffix("")
    package_parts = list(rel.parts[:-1])

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                modules.add(node.module)
            elif node.level > 0:
                base = package_parts[: max(0, len(package_parts) - (node.level - 1))]
                prefix = ".".join(["bili_dl", *base])
                if node.module:
                    modules.add(f"{prefix}.{node.module}")
                else:
                    for alias in node.names:
                        modules.add(f"{prefix}.{alias.name}")
    return modules


def _matches_any(imported: set[str], forbidden: frozenset[str]) -> list[str]:
    violations: list[str] = []
    for mod in sorted(imported):
        for rule in forbidden:
            if mod == rule or mod.startswith(f"{rule}."):
                violations.append(mod)
    return violations


def test_sdk_and_domain_layers_never_import_ui_dependencies() -> None:
    targets: list[Path] = [SRC_ROOT / "__init__.py", SRC_ROOT / "client.py"]
    for pkg in ("core", "auth", "targets", "media", "content"):
        pkg_dir = SRC_ROOT / pkg
        assert pkg_dir.is_dir()
        targets.extend(sorted(pkg_dir.rglob("*.py")))

    for py_file in targets:
        violations = _matches_any(_imported_modules(py_file), UI_DEPENDENCIES)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} imports UI deps: {violations}"


def test_media_tools_are_strictly_confined_to_media_package() -> None:
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        if py_file.is_relative_to(SRC_ROOT / "media"):
            continue
        violations = _matches_any(_imported_modules(py_file), MEDIA_DEPENDENCIES)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} leaks media deps: {violations}"


def test_core_layer_never_imports_higher_domain_packages() -> None:
    forbidden = frozenset(
        {"bili_dl.auth", "bili_dl.targets", "bili_dl.media", "bili_dl.content", "bili_dl.client"}
    )
    for py_file in sorted((SRC_ROOT / "core").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), forbidden)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} violates DAG: {violations}"


def test_targets_layer_never_imports_auth_media_or_content() -> None:
    forbidden = frozenset({"bili_dl.auth", "bili_dl.media", "bili_dl.content"})
    for py_file in sorted((SRC_ROOT / "targets").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), forbidden)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} violates DAG: {violations}"


def test_tui_never_imports_cli_internals() -> None:
    for py_file in sorted((SRC_ROOT / "tui").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), frozenset({"bili_dl.cli"}))
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} couples to cli: {violations}"


def test_cli_never_eagerly_imports_textual() -> None:
    for py_file in sorted((SRC_ROOT / "cli").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), frozenset({"textual"}))
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} imports textual: {violations}"


def test_web_never_imports_cli_or_tui() -> None:
    for py_file in sorted((SRC_ROOT / "web").rglob("*.py")):
        violations = _matches_any(
            _imported_modules(py_file), frozenset({"bili_dl.cli", "bili_dl.tui", "textual"})
        )
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} couples to cli/tui: {violations}"


def test_cli_never_eagerly_imports_web() -> None:
    for py_file in sorted((SRC_ROOT / "cli").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(SRC_ROOT).with_suffix("")
        package_parts = list(rel.parts[:-1])
        top_level_imports: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level_imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top_level_imports.add(node.module)
                elif node.level > 0:
                    base = package_parts[: max(0, len(package_parts) - (node.level - 1))]
                    prefix = ".".join(["bili_dl", *base])
                    if node.module:
                        top_level_imports.add(f"{prefix}.{node.module}")
                    else:
                        for alias in node.names:
                            top_level_imports.add(f"{prefix}.{alias.name}")
        violations = _matches_any(top_level_imports, frozenset({"bili_dl.web"}))
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} eagerly imports web: {violations}"


def test_frontends_consume_sdk_facade_not_low_level_services() -> None:
    """CLI, TUI, and Web must orchestrate via BiliClient instead of importing/accessing *Service."""
    for pkg in ("cli", "tui", "web"):
        for py_file in sorted((SRC_ROOT / pkg).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            leaked: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    leaked.extend(
                        f"import {alias.name}"
                        for alias in node.names
                        if alias.name.endswith("Service")
                    )
                elif isinstance(node, ast.Attribute) and node.attr.endswith("Service"):
                    leaked.append(f"attr .{node.attr}")
            assert not leaked, (
                f"{py_file.relative_to(SRC_ROOT)} references low-level Services directly: {leaked}"
            )


def test_no_giant_nested_closure_factories() -> None:
    """Reject monolithic factory closures (e.g. stuffing dozens of route handlers inside one def)."""
    max_direct_nested_defs = 4
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested = [
                    child
                    for child in node.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                if len(nested) > max_direct_nested_defs:
                    offenders.append(
                        f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} {node.name} "
                        f"has {len(nested)} nested defs (max {max_direct_nested_defs})"
                    )
    assert not offenders, "Nested closure bloat detected:\n" + "\n".join(offenders)


def test_frontends_use_targets_short_link_validators() -> None:
    """Frontends must delegate short-link checks to targets.*, never hand-roll 'b23.tv' matches."""
    offenders: list[str] = []
    for pkg in ("cli", "tui", "web"):
        for py_file in sorted((SRC_ROOT / pkg).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Compare):
                    for sub in ast.walk(node):
                        if (
                            isinstance(sub, ast.Constant)
                            and isinstance(sub.value, str)
                            and "b23.tv" in sub.value
                        ):
                            offenders.append(
                                f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} "
                                f"hand-rolls short-link check ({sub.value!r})"
                            )
    assert not offenders, "Use bili_dl.targets short-link helpers:\n" + "\n".join(offenders)


def test_web_avoids_base_http_middleware() -> None:
    """Web UI uses streaming SSE; keep pure ASGI middleware instead of BaseHTTPMiddleware."""
    for py_file in sorted((SRC_ROOT / "web").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "starlette.middleware.base":
                raise AssertionError(
                    f"{py_file.relative_to(SRC_ROOT)} imports BaseHTTPMiddleware; "
                    "use a pure ASGI middleware to avoid SSE streaming interference"
                )


def test_tui_css_never_overrides_scrollbar_size_on_universal_selector() -> None:
    """Universal '*' scrollbar-size rules clobber Textual Input/Footer horizontal defaults."""
    import re

    tcss = (SRC_ROOT / "tui" / "styles.tcss").read_text(encoding="utf-8")
    for match in re.finditer(r"(?m)^\s*\*\s*\{([^}]*)\}", tcss):
        assert "scrollbar-size" not in match.group(1), (
            "Do not set scrollbar-size inside '*' in styles.tcss; "
            "use Widget { scrollbar-size-vertical: 1; } to preserve Input/Footer horizontal defaults"
        )


def test_media_never_hooks_private_ytdlp_extractors() -> None:
    """Keep yt-dlp strictly on its public API; commercial CDN routing belongs in native playurl."""
    for py_file in sorted((SRC_ROOT / "media").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "yt_dlp.extractor"
            ):
                raise AssertionError(
                    f"{py_file.relative_to(SRC_ROOT)} imports internal yt_dlp extractor "
                    f"({node.module}); do not subclass or hook private yt-dlp internals"
                )
            if isinstance(node, ast.Attribute) and node.attr == "add_info_extractor":
                raise AssertionError(
                    f"{py_file.relative_to(SRC_ROOT)} calls add_info_extractor; "
                    "keep yt-dlp strictly hook-free"
                )


def _is_str_of_name(node: ast.AST, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "str"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == name
    )


def test_src_never_branches_on_exception_message_substring() -> None:
    """Branch on typed exceptions or ErrorCode, never ``'...' in str(exc)`` (even via alias)."""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for handler in (n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name):
            exc_name = handler.name
            aliases: set[str] = set()
            for node in ast.walk(handler):
                if isinstance(node, ast.Assign) and any(
                    _is_str_of_name(sub, exc_name) for sub in ast.walk(node.value)
                ):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            aliases.add(target.id)
                elif (
                    isinstance(node, ast.AnnAssign)
                    and node.value is not None
                    and isinstance(node.target, ast.Name)
                    and any(_is_str_of_name(sub, exc_name) for sub in ast.walk(node.value))
                ):
                    aliases.add(node.target.id)
            for node in ast.walk(handler):
                if not isinstance(node, ast.Compare):
                    continue
                if not any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
                    continue
                if any(
                    _is_str_of_name(sub, exc_name)
                    or (isinstance(sub, ast.Name) and sub.id in aliases)
                    for sub in ast.walk(node)
                ):
                    offenders.append(
                        f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} branches on str({exc_name})"
                    )
    assert not offenders, "Use typed exceptions/ErrorCode instead of string matching:\n" + (
        "\n".join(offenders)
    )


def test_wbi_callers_use_get_signed_json_instead_of_manual_sign() -> None:
    """Domain callers must use ``WbiSigner.get_signed_json()`` so -403 auto-resign stays uniform."""
    offenders: list[str] = []
    wbi_file = SRC_ROOT / "core" / "wbi.py"
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        if py_file == wbi_file:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sign"
            ):
                offenders.append(
                    f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} calls "
                    f"{ast.unparse(node.func)}()"
                )
    assert not offenders, "Route WBI requests through WbiSigner.get_signed_json():\n" + (
        "\n".join(offenders)
    )


def test_src_never_uses_runtime_assert() -> None:
    """Production code must never use ``assert`` for control flow or type narrowing."""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                offenders.append(f"{py_file.relative_to(SRC_ROOT)}:{node.lineno}")
    assert not offenders, "Remove runtime assert statements from src/:\n" + "\n".join(offenders)


def test_frontends_build_requests_via_core_defaults() -> None:
    """CLI, TUI, and Web must assemble typed requests via Core RequestDefaults, not directly."""
    request_types = frozenset(
        {
            "MediaRequest",
            "SubtitleRequest",
            "CoverRequest",
            "CommentRequest",
            "DigestRequest",
            "SearchRequest",
        }
    )
    offenders: list[str] = []
    for pkg in ("cli", "tui", "web"):
        for py_file in sorted((SRC_ROOT / pkg).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name) and node.func.id in request_types:
                    name = node.func.id
                elif isinstance(node.func, ast.Attribute) and node.func.attr in request_types:
                    name = node.func.attr
                else:
                    continue
                offenders.append(f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} calls {name}()")
    assert not offenders, "Assemble requests via bili_dl.core.requests.RequestDefaults:\n" + (
        "\n".join(offenders)
    )


def test_bili_client_public_methods_never_return_bare_dict() -> None:
    """Public BiliClient methods must carry explicit return types and never expose bare dicts."""
    client_file = SRC_ROOT / "client.py"
    tree = ast.parse(client_file.read_text(encoding="utf-8"), filename=str(client_file))
    forbidden_roots = frozenset({"dict", "Dict", "Mapping", "MutableMapping"})
    offenders: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "BiliClient":
            continue
        for item in node.body:
            if not isinstance(
                item, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) or item.name.startswith("_"):
                continue
            if item.returns is None:
                offenders.append(f"BiliClient.{item.name}() missing return type annotation")
                continue
            for sub in ast.walk(item.returns):
                if isinstance(sub, ast.Name) and sub.id in forbidden_roots:
                    offenders.append(
                        f"BiliClient.{item.name}() exposes bare {sub.id} in return type"
                    )
                    break
    assert not offenders, "Return typed frozen dataclasses from BiliClient instead:\n" + (
        "\n".join(offenders)
    )


def test_sdk_domain_value_objects_are_frozen_and_carry_uniform_warnings() -> None:
    """Public domain value objects must be frozen dataclasses, with uniform warnings on builders."""
    import dataclasses

    from bili_dl import (
        BatchManifest,
        CollectionItem,
        ProgressSnapshot,
        QrSession,
        QueryScope,
        QueueEvent,
        QueueSnapshot,
        SearchResult,
        TaskResult,
        TaskSnapshot,
        TaskSpec,
        UserItem,
        VideoDigest,
        VideoInspection,
        VideoItem,
        VideoMeta,
    )
    from bili_dl.targets import ClassifiedInput

    for cls in (
        BatchManifest,
        CollectionItem,
        QrSession,
        QueryScope,
        SearchResult,
        UserItem,
        VideoItem,
        VideoMeta,
        VideoInspection,
        VideoDigest,
        TaskResult,
        ClassifiedInput,
        TaskSpec,
        ProgressSnapshot,
        TaskSnapshot,
        QueueSnapshot,
        QueueEvent,
    ):
        assert dataclasses.is_dataclass(cls), f"{cls.__name__} must be a dataclass"
        params = getattr(cls, "__dataclass_params__", None)
        assert params is not None and params.frozen, f"{cls.__name__} must be frozen=True"

    for cls in (QrSession, VideoDigest, SearchResult, TaskResult):
        field_names = {f.name for f in dataclasses.fields(cls)}
        assert "warnings" in field_names, (
            f"{cls.__name__} must expose a uniform `warnings` field for non-fatal diagnostics"
        )


def test_top_level_package_never_exports_low_level_services() -> None:
    """Keep the top-level SDK surface focused on BiliClient and domain models, not *Service."""
    import bili_dl

    leaked = [name for name in bili_dl.__all__ if name.endswith("Service")]
    assert not leaked, f"Top-level bili_dl.__all__ leaks low-level Services: {leaked}"


def test_frontends_never_reimplement_single_slot_scheduler() -> None:
    """Web and TUI must delegate task scheduling to Core TaskQueue rather than TaskBusyError."""
    for pkg in ("web", "tui"):
        for py_file in sorted((SRC_ROOT / pkg).rglob("*.py")):
            source = py_file.read_text(encoding="utf-8")
            assert "TaskBusyError" not in source, (
                f"{py_file.relative_to(SRC_ROOT)} reintroduces private single-slot TaskBusyError"
            )


def test_public_sdk_contract_snapshot() -> None:
    """Detect accidental breaking changes to ``bili_dl.__all__`` or ``BiliClient`` signatures."""
    import inspect

    import bili_dl

    expected_exports = {
        "COMMENT_DEPTH_PRESETS",
        "DEFAULT_COMMENT_LIMIT",
        "DEFAULT_GLOBAL_SEARCH_LIMIT",
        "DEFAULT_REPLY_LIMIT",
        "DEFAULT_SCOPE_SEARCH_LIMIT",
        "DIGEST_SCHEMA_VERSION",
        "GLOBAL_SCOPE",
        "MAX_GLOBAL_SEARCH_LIMIT",
        "MAX_SCOPE_SEARCH_LIMIT",
        "STAGE_LABELS",
        "AppConfig",
        "Artifact",
        "ArtifactEvent",
        "ArtifactKind",
        "AudioCodecPreference",
        "AuthError",
        "AuthLockError",
        "AuthStatus",
        "BatchManifest",
        "BatchResult",
        "BiliClient",
        "BiliError",
        "CancelToken",
        "CancelledError",
        "CollectionItem",
        "CommentDefaults",
        "CommentDepth",
        "CommentDepthBudget",
        "CommentFields",
        "CommentProtocolError",
        "CommentRequest",
        "CommentSort",
        "ConfigError",
        "ConflictPolicy",
        "ContentError",
        "CookieRecord",
        "CoverRequest",
        "Credential",
        "DependencyMissingError",
        "DigestFormat",
        "DigestRequest",
        "DownloadDefaults",
        "ErrorCode",
        "ErrorInfo",
        "Event",
        "EventSink",
        "FileConflictError",
        "FileSessionStore",
        "HttpStatusError",
        "InvalidReferenceError",
        "JobState",
        "LoginResult",
        "LogoutResult",
        "MediaError",
        "MediaMode",
        "MediaRequest",
        "MemorySessionStore",
        "NetworkConfig",
        "NetworkError",
        "NotLoggedInError",
        "PageMeta",
        "ParsedReference",
        "PartNotFoundError",
        "PartSelector",
        "PathsConfig",
        "PostProcessError",
        "ProgressEvent",
        "ProgressSnapshot",
        "QrExpiredError",
        "QrPendingError",
        "QrSession",
        "QualityPreference",
        "QueryScope",
        "QueueEvent",
        "QueueSnapshot",
        "RateLimitedError",
        "RenewalState",
        "RequestDefaults",
        "ScopeKind",
        "SearchItem",
        "SearchRequest",
        "SearchResult",
        "SearchSort",
        "SearchType",
        "SessionExpiredError",
        "SessionSnapshot",
        "SessionStore",
        "StageEvent",
        "StorageBucket",
        "SubtitleDefaults",
        "SubtitleNotFoundError",
        "SubtitleRequest",
        "SubtitleTrack",
        "TargetError",
        "TargetKind",
        "TaskExecutor",
        "TaskQueue",
        "TaskRequest",
        "TaskResult",
        "TaskSnapshot",
        "TaskSpec",
        "TaskStatus",
        "UnsupportedTargetError",
        "UsageError",
        "UserItem",
        "VideoCodecPreference",
        "VideoDigest",
        "VideoInspection",
        "VideoItem",
        "VideoMeta",
        "VideoStats",
        "WarningEvent",
        "WarningInfo",
        "WbiError",
        "__version__",
        "classify_input",
        "format_digest",
        "load_config",
        "parse_batch_manifest",
        "parse_batch_text",
        "parse_scope",
        "read_batch_manifest",
        "render_digest_markdown",
        "render_search_manifest",
        "write_config",
    }
    assert set(bili_dl.__all__) == expected_exports, (
        "Public bili_dl.__all__ changed; update EffVer, CHANGELOG, and this snapshot deliberately."
    )

    expected_methods = {
        "auth_status": ([("self", "POSITIONAL_OR_KEYWORD", False)], "AuthStatus"),
        "build_digest": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "VideoDigest",
        ),
        "close": ([("self", "POSITIONAL_OR_KEYWORD", False)], "None"),
        "complete_qr_login": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("qrcode_key", "POSITIONAL_OR_KEYWORD", False),
                ("wait_seconds", "KEYWORD_ONLY", True),
                ("on_scanned", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "LoginResult",
        ),
        "create_queue": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("max_workers", "KEYWORD_ONLY", True),
                ("max_history", "KEYWORD_ONLY", True),
                ("max_queued", "KEYWORD_ONLY", True),
            ],
            "TaskQueue",
        ),
        "download_comments": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "download_cover": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "download_digest": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "download_media": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "download_subtitles": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "export_search": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", False),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "from_default_config": (
            [
                ("config_path", "KEYWORD_ONLY", True),
                ("proxy", "KEYWORD_ONLY", True),
                ("session_dir", "KEYWORD_ONLY", True),
                ("ffmpeg_bin", "KEYWORD_ONLY", True),
            ],
            "BiliClient",
        ),
        "inspect_video": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("parts", "KEYWORD_ONLY", True),
                ("probe_subtitles", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "VideoInspection",
        ),
        "list_subtitles": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("parts", "KEYWORD_ONLY", True),
            ],
            "list[tuple[PageMeta, tuple[SubtitleTrack, ...]]]",
        ),
        "login_qr": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("on_session", "KEYWORD_ONLY", False),
                ("on_scanned", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "LoginResult",
        ),
        "logout": ([("self", "POSITIONAL_OR_KEYWORD", False)], "LogoutResult"),
        "resolve_video": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("parts", "KEYWORD_ONLY", True),
            ],
            "VideoMeta",
        ),
        "run": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("target", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", False),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "run_batch": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("targets", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", False),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
                ("max_workers", "KEYWORD_ONLY", True),
            ],
            "BatchResult",
        ),
        "save_digest": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("digest", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("target", "KEYWORD_ONLY", True),
                ("on_event", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "save_search": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("result", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", True),
                ("target", "KEYWORD_ONLY", True),
                ("on_event", "KEYWORD_ONLY", True),
            ],
            "TaskResult",
        ),
        "search": (
            [
                ("self", "POSITIONAL_OR_KEYWORD", False),
                ("request", "POSITIONAL_OR_KEYWORD", False),
                ("on_event", "KEYWORD_ONLY", True),
                ("cancel", "KEYWORD_ONLY", True),
            ],
            "SearchResult",
        ),
        "start_qr_login": ([("self", "POSITIONAL_OR_KEYWORD", False)], "QrSession"),
    }
    actual_methods: dict[str, tuple[list[tuple[str, str, bool]], object]] = {}
    for name in dir(bili_dl.BiliClient):
        if name.startswith("_") or not callable(getattr(bili_dl.BiliClient, name)):
            continue
        sig = inspect.signature(getattr(bili_dl.BiliClient, name))
        actual_methods[name] = (
            [
                (p.name, p.kind.name, p.default is not inspect.Parameter.empty)
                for p in sig.parameters.values()
            ],
            sig.return_annotation,
        )
    assert actual_methods == expected_methods, (
        "Public BiliClient method contract changed; update EffVer, CHANGELOG, and this snapshot."
    )

    import dataclasses

    expected_dataclasses = {
        "AppConfig": ["version", "paths", "network", "download", "subtitles", "comments"],
        "Artifact": ["kind", "path", "skipped", "metadata"],
        "ArtifactEvent": ["task_id", "artifact"],
        "AuthStatus": [
            "logged_in",
            "online_verified",
            "uname",
            "renewal_required",
            "renewal_check_error",
            "auto_renewal_enabled",
            "pending_confirmation",
            "warnings",
        ],
        "BatchManifest": ["targets", "subdir"],
        "BatchResult": ["items"],
        "CollectionItem": [
            "kind",
            "list_id",
            "mid",
            "title",
            "total_count",
            "cover_url",
            "description",
            "canonical_url",
        ],
        "CommentDefaults": ["sort", "fields"],
        "CommentDepthBudget": ["max_comments", "reply_top", "reply_limit"],
        "CommentRequest": [
            "output_dir",
            "root_id",
            "sort",
            "limit",
            "fields",
            "conflict",
            "filename_template",
            "with_replies",
            "reply_limit",
            "subdir",
        ],
        "CookieRecord": ["name", "value", "domain", "path", "secure", "expires"],
        "CoverRequest": ["output_dir", "conflict", "filename_template", "subdir"],
        "Credential": ["sessdata", "bili_jct", "dedeuserid", "cookies"],
        "DigestRequest": [
            "output_dir",
            "output_format",
            "comment_depth",
            "comment_sort",
            "comment_limit",
            "languages",
            "all_subtitle_tracks",
            "parts",
            "conflict",
            "filename_template",
            "subdir",
        ],
        "DownloadDefaults": [
            "mode",
            "conflict",
            "quality",
            "vcodec",
            "acodec",
            "filename_template",
        ],
        "ErrorInfo": ["code", "message", "status", "details"],
        "LoginResult": ["uname", "auto_renewal_enabled", "warnings"],
        "LogoutResult": ["had_session", "remote_revoked", "warnings"],
        "MediaRequest": [
            "mode",
            "output_dir",
            "audio_dir",
            "conflict",
            "quality",
            "vcodec",
            "acodec",
            "format_override",
            "filename_template",
            "parts",
            "embed_metadata",
            "subdir",
        ],
        "NetworkConfig": ["proxy", "timeout"],
        "PageMeta": ["part", "cid", "title", "duration_seconds"],
        "ParsedReference": ["kind", "canonical_url", "bvid", "aid", "default_part"],
        "PartSelector": ["all_parts", "indices"],
        "PathsConfig": ["output_dir", "audio_dir", "doc_dir", "session_dir"],
        "ProgressEvent": ["task_id", "label", "completed", "total", "unit", "speed", "eta_seconds"],
        "ProgressSnapshot": ["label", "completed", "total", "unit", "speed", "eta_seconds"],
        "QrSession": ["url", "key", "warnings"],
        "QueryScope": ["kind", "canonical_url", "mid", "list_id", "default_type"],
        "QueueEvent": ["kind", "task", "sdk_event"],
        "QueueSnapshot": ["max_workers", "running", "queued", "history"],
        "RenewalState": [
            "refresh_token",
            "session_fingerprint",
            "last_check_utc",
            "pending_confirm_token",
        ],
        "RequestDefaults": ["config"],
        "SearchRequest": [
            "scope",
            "keyword",
            "search_type",
            "sort",
            "max_items",
            "output_dir",
            "output_file",
            "conflict",
        ],
        "SearchResult": [
            "scope",
            "result_kind",
            "keyword",
            "sort",
            "title",
            "owner_name",
            "owner_mid",
            "complete",
            "total_count",
            "truncated",
            "items",
            "warnings",
        ],
        "SessionSnapshot": ["credential", "renewal"],
        "StageEvent": ["task_id", "stage", "detail"],
        "SubtitleDefaults": ["languages"],
        "SubtitleRequest": [
            "output_dir",
            "languages",
            "all_tracks",
            "conflict",
            "filename_template",
            "parts",
            "subdir",
        ],
        "SubtitleTrack": ["lan", "lan_doc", "url", "is_ai"],
        "TaskResult": ["target", "status", "artifacts", "warnings", "error"],
        "TaskSnapshot": [
            "id",
            "group_id",
            "target",
            "action",
            "label",
            "state",
            "stage",
            "detail",
            "progress",
            "artifacts",
            "warnings",
            "error",
        ],
        "TaskSpec": ["target", "request", "action", "label"],
        "UserItem": ["mid", "uname", "fans", "videos", "sign", "avatar_url", "verified_desc"],
        "VideoDigest": ["payload", "warnings"],
        "VideoInspection": ["meta", "subtitles", "subtitle_probed", "subtitle_warning"],
        "VideoItem": [
            "bvid",
            "title",
            "owner_name",
            "owner_mid",
            "duration_seconds",
            "pubdate",
            "play_count",
            "cover_url",
            "invalid",
            "invalid_reason",
        ],
        "VideoMeta": [
            "aid",
            "bvid",
            "title",
            "owner_name",
            "pages",
            "selected_parts",
            "cover_url",
            "owner_mid",
            "description",
            "pubdate",
            "tname",
            "duration_seconds",
            "stats",
        ],
        "VideoStats": ["view", "like", "coin", "favorite", "share", "reply", "danmaku"],
        "WarningEvent": ["task_id", "code", "message"],
        "WarningInfo": ["code", "message"],
    }
    actual_dataclasses = {
        name: [f.name for f in dataclasses.fields(getattr(bili_dl, name))]
        for name in sorted(bili_dl.__all__)
        if dataclasses.is_dataclass(getattr(bili_dl, name))
        and isinstance(getattr(bili_dl, name), type)
    }
    assert actual_dataclasses == expected_dataclasses, (
        "Public dataclass fields changed; update EffVer, CHANGELOG, and this snapshot deliberately."
    )

    expected_enums = {
        "ArtifactKind": [
            "video",
            "audio",
            "subtitle",
            "comments",
            "replies",
            "cover",
            "digest",
            "manifest",
        ],
        "TargetKind": ["video"],
        "JobState": [
            "queued",
            "running",
            "succeeded",
            "partial",
            "skipped",
            "cancelled",
            "failed",
        ],
        "TaskStatus": ["succeeded", "partial", "skipped", "cancelled", "failed"],
        "ScopeKind": ["global", "space", "collection", "series", "favorite", "watchlater"],
        "SearchType": ["video", "user", "collection"],
        "SearchSort": ["default", "newest", "views", "favorites"],
        "MediaMode": ["all", "video", "audio", "subtitle"],
        "ConflictPolicy": ["skip", "overwrite", "rename"],
        "StorageBucket": ["video", "audio", "doc"],
    }
    for enum_name, expected_values in expected_enums.items():
        enum_cls = getattr(bili_dl, enum_name)
        actual_values = [member.value for member in enum_cls]
        assert actual_values == expected_values, (
            f"Public enum {enum_name} members changed; update EffVer, CHANGELOG, and this snapshot."
        )


def test_staging_and_atomic_publish_propagate_warnings_and_cancel() -> None:
    """Every staging_dir/atomic_publish call in src/ must pass on_warning= and cancel=."""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fname = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
            )
            kws = {kw.arg for kw in node.keywords if kw.arg}
            if fname == "staging_dir" and "on_warning" not in kws:
                offenders.append(
                    f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} staging_dir() missing on_warning="
                )
            elif fname == "atomic_publish" and "cancel" not in kws:
                offenders.append(
                    f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} atomic_publish() missing cancel="
                )
    assert not offenders, "Propagate staging warnings and cancel tokens:\n" + "\n".join(offenders)


def test_no_c901_complexity_suppressions_in_src() -> None:
    """Keep all production functions under the Ruff C901 ceiling without noqa waivers."""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            if "noqa" in line and "C901" in line:
                offenders.append(f"{py_file.relative_to(SRC_ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, (
        "Remove # noqa: C901 waivers by decomposing complex functions:\n" + "\n".join(offenders)
    )


def test_all_stage_events_registered_in_stage_labels() -> None:
    """Every literal StageEvent(stage=...) emitted in src/ must exist in STAGE_LABELS."""
    from bili_dl.core.events import STAGE_LABELS

    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fname = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
            )
            if fname != "StageEvent":
                continue
            stage_arg: ast.expr | None = None
            for kw in node.keywords:
                if kw.arg == "stage":
                    stage_arg = kw.value
                    break
            if stage_arg is None and len(node.args) >= 2:
                stage_arg = node.args[1]
            if (
                isinstance(stage_arg, ast.Constant)
                and isinstance(stage_arg.value, str)
                and stage_arg.value not in STAGE_LABELS
            ):
                offenders.append(
                    f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} stage={stage_arg.value!r}"
                )
    assert not offenders, "Unregistered StageEvent stages (add to STAGE_LABELS):\n" + "\n".join(
        offenders
    )


def test_web_static_assets_match_routes_dom_ids_and_avoid_dom_xss() -> None:
    """Zero-build JS frontend guard: API routes, DOM ids, and zero unsafe DOM XSS sinks."""
    import re

    web_app_src = (SRC_ROOT / "web" / "app.py").read_text(encoding="utf-8")
    registered_api_routes = set(re.findall(r'Route\("(/api/[^"]+)"', web_app_src))
    assert registered_api_routes, "Expected registered /api/* routes in web/app.py"

    static_dir = SRC_ROOT / "web" / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    html_ids = set(re.findall(r'\bid="([^"]+)"', index_html))
    assert html_ids, "Expected DOM ids in web/static/index.html"

    missing_routes: list[str] = []
    missing_ids: list[str] = []
    xss_sinks: list[str] = []
    forbidden_xss = (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write(",
        "eval(",
        "new Function(",
    )

    for js_file in sorted(static_dir.glob("*.js")):
        source = js_file.read_text(encoding="utf-8")
        # 1. Every /api/... endpoint referenced in JS must exist in web/app.py.
        for route in re.findall(r'["\'](/api/[a-zA-Z0-9_/-]+)["\']', source):
            if route not in registered_api_routes:
                missing_routes.append(f"{js_file.name}: {route}")
        # 2. Every static $("...") DOM lookup must exist in index.html.
        for dom_id in re.findall(r'\$\(\s*["\']([a-zA-Z0-9_-]+)["\']\s*\)', source):
            if dom_id not in html_ids:
                missing_ids.append(f"{js_file.name}: #{dom_id}")
        # 3. Forbid DOM XSS sinks across static ES modules.
        for sink in forbidden_xss:
            if sink in source:
                xss_sinks.append(f"{js_file.name}: {sink}")

    assert not missing_routes, "Web JS references unregistered API routes:\n" + "\n".join(
        missing_routes
    )
    assert not missing_ids, "Web JS references missing index.html DOM ids:\n" + "\n".join(
        missing_ids
    )
    assert not xss_sinks, "Unsafe DOM XSS sink in web/static/*.js:\n" + "\n".join(xss_sinks)


def test_cli_commands_do_not_read_raw_global_options_after_merge_overrides() -> None:
    """After merging parent CliContext, commands must read ctx.*/presenter.*, never raw flags."""
    offenders: list[str] = []
    cli_dir = SRC_ROOT / "cli"
    for py_file in sorted(cli_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            merged_raw_names: set[str] = set()
            for stmt in fn.body:
                if merged_raw_names:
                    for node in ast.walk(stmt):
                        if (
                            isinstance(node, ast.Name)
                            and isinstance(node.ctx, ast.Load)
                            and node.id in merged_raw_names
                        ):
                            offenders.append(
                                f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} "
                                f"{fn.name}() reads raw '{node.id}' after merge_overrides()"
                            )
                    continue
                for sub in ast.walk(stmt):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "merge_overrides"
                    ):
                        for kw in sub.keywords:
                            if isinstance(kw.value, ast.Name):
                                merged_raw_names.add(kw.value.id)
    assert not offenders, (
        "Read merged ctx.*/presenter.* instead of shadowed raw option parameters:\n"
        + "\n".join(offenders)
    )


def test_conftest_isolates_all_platformdirs_user_dirs_used_in_paths() -> None:
    """Global test fixture must monkeypatch every platformdirs.user_*_dir called by core/paths.py."""
    paths_tree = ast.parse((SRC_ROOT / "core" / "paths.py").read_text(encoding="utf-8"))
    used_funcs: set[str] = set()
    for node in ast.walk(paths_tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "platformdirs"
            and node.func.attr.startswith("user_")
        ):
            used_funcs.add(node.func.attr)
    assert used_funcs, "Expected platformdirs.user_* calls in core/paths.py"

    conftest_path = Path(__file__).resolve().parent / "conftest.py"
    conftest_tree = ast.parse(conftest_path.read_text(encoding="utf-8"))
    patched_funcs: set[str] = set()
    for node in ast.walk(conftest_tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "platformdirs"
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            patched_funcs.add(node.args[1].value)

    missing = sorted(used_funcs - patched_funcs)
    assert not missing, (
        f"tests/conftest.py leaks host OS directories for platformdirs functions: {missing}"
    )


def test_web_app_does_not_coerce_json_body_flags_with_raw_bool() -> None:
    """Web JSON boolean fields must be strictly type-checked instead of coerced with bool(body.get(...))."""
    web_app = SRC_ROOT / "web" / "app.py"
    tree = ast.parse(web_app.read_text(encoding="utf-8"), filename=str(web_app))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "bool"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Call)
            and isinstance(node.args[0].func, ast.Attribute)
            and node.args[0].func.attr == "get"
            and isinstance(node.args[0].func.value, ast.Name)
            and node.args[0].func.value.id == "body"
        ):
            offenders.append(f"web/app.py:{node.lineno} {ast.unparse(node)}")
    assert not offenders, (
        "Use strict boolean JSON helper (_opt_bool) instead of raw bool(body.get(...)):\n"
        + "\n".join(offenders)
    )
