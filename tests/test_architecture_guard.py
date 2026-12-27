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
            "ListService",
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
