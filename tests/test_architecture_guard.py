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
    """CLI, TUI, and Web must orchestrate via BiliClient instead of instantiating domain Services."""
    low_level_services = frozenset(
        {
            "AuthService",
            "MediaService",
            "SubtitleService",
            "CoverService",
            "CommentService",
            "DigestService",
            "SearchService",
        }
    )
    for pkg in ("cli", "tui", "web"):
        for py_file in sorted((SRC_ROOT / pkg).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            leaked: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    leaked.extend(
                        alias.name for alias in node.names if alias.name in low_level_services
                    )
            assert not leaked, (
                f"{py_file.relative_to(SRC_ROOT)} imports low-level Services directly: {leaked}"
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


def test_src_never_branches_on_exception_message_substring() -> None:
    """Branch on typed exceptions or ErrorCode, never ``'...' in str(exc)``."""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for handler in (n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name):
            exc_name = handler.name
            for node in ast.walk(handler):
                if not isinstance(node, ast.Compare):
                    continue
                if not any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
                    continue
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Name)
                        and sub.func.id == "str"
                        and len(sub.args) == 1
                        and isinstance(sub.args[0], ast.Name)
                        and sub.args[0].id == exc_name
                    ):
                        offenders.append(
                            f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} "
                            f"branches on str({exc_name})"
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
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {"wbi", "signer", "_wbi", "_signer"}
            ):
                offenders.append(
                    f"{py_file.relative_to(SRC_ROOT)}:{node.lineno} calls {node.func.value.id}.sign()"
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
    """Public BiliClient methods must return typed domain objects, never bare dicts."""
    client_file = SRC_ROOT / "client.py"
    tree = ast.parse(client_file.read_text(encoding="utf-8"), filename=str(client_file))
    offenders: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "BiliClient":
            continue
        for item in node.body:
            if not isinstance(item, ast.FunctionDef) or item.name.startswith("_"):
                continue
            ret = item.returns
            if ret is None:
                continue
            root_name = (
                ret.id
                if isinstance(ret, ast.Name)
                else (
                    ret.value.id
                    if isinstance(ret, ast.Subscript) and isinstance(ret.value, ast.Name)
                    else ""
                )
            )
            if root_name in {"dict", "Dict", "Mapping"}:
                offenders.append(f"BiliClient.{item.name}() returns bare {root_name}")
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
        "Public bili_dl.__all__ changed; update SemVer, CHANGELOG, and this snapshot deliberately."
    )

    expected_methods = {
        "auth_status": ["self"],
        "build_digest": ["self", "target", "request", "on_event", "cancel"],
        "close": ["self"],
        "complete_qr_login": ["self", "qrcode_key", "wait_seconds", "on_scanned", "cancel"],
        "create_queue": ["self", "max_workers", "max_history", "max_queued"],
        "download_comments": ["self", "target", "request", "on_event", "cancel"],
        "download_cover": ["self", "target", "request", "on_event", "cancel"],
        "download_digest": ["self", "target", "request", "on_event", "cancel"],
        "download_media": ["self", "target", "request", "on_event", "cancel"],
        "download_subtitles": ["self", "target", "request", "on_event", "cancel"],
        "export_search": ["self", "request", "on_event", "cancel"],
        "from_default_config": ["config_path", "proxy", "session_dir", "ffmpeg_bin"],
        "inspect_video": ["self", "target", "parts", "probe_subtitles", "cancel"],
        "list_subtitles": ["self", "target", "parts"],
        "login_qr": ["self", "on_session", "on_scanned", "cancel"],
        "logout": ["self"],
        "resolve_video": ["self", "target", "parts"],
        "run": ["self", "target", "request", "on_event", "cancel"],
        "run_batch": ["self", "targets", "request", "on_event", "cancel", "max_workers"],
        "save_digest": ["self", "digest", "request", "target", "on_event"],
        "save_search": ["self", "result", "request", "target", "on_event"],
        "search": ["self", "request", "on_event", "cancel"],
        "start_qr_login": ["self"],
    }
    actual_methods = {
        name: list(inspect.signature(getattr(bili_dl.BiliClient, name)).parameters)
        for name in dir(bili_dl.BiliClient)
        if not name.startswith("_") and callable(getattr(bili_dl.BiliClient, name))
    }
    assert actual_methods == expected_methods, (
        "Public BiliClient method contract changed; update SemVer, CHANGELOG, and this snapshot."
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
            f"Public enum {enum_name} members changed; update SemVer, CHANGELOG, and this snapshot."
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
