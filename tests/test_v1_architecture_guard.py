"""AST import-boundary guard enforcing v1.0 Clean Architecture layering across the entire package."""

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
        "bili_dl.cli",
        "bili_dl.tui",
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
