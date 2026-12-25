"""AST import-boundary guard enforcing v1.0 Clean Architecture layering rules."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "bili_dl"

FORBIDDEN_IN_CORE_DOMAINS = frozenset(
    {
        "click",
        "rich",
        "prompt_toolkit",
        "questionary",
        "qrcode",
        "yt_dlp",
        "imageio_ffmpeg",
        "bili_dl.ui",
        "bili_dl.cli",
        "bili_dl.tui",
        "bili_dl.terminal",
        "bili_dl.interactive",
    }
)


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


def test_core_auth_targets_never_import_ui_or_media_dependencies() -> None:
    for pkg in ("core", "auth", "targets"):
        pkg_dir = SRC_ROOT / pkg
        assert pkg_dir.is_dir()
        for py_file in sorted(pkg_dir.rglob("*.py")):
            violations = _matches_any(_imported_modules(py_file), FORBIDDEN_IN_CORE_DOMAINS)
            assert not violations, (
                f"{py_file.relative_to(SRC_ROOT)} imports forbidden: {violations}"
            )


def test_core_layer_never_imports_higher_domain_packages() -> None:
    forbidden = frozenset({"bili_dl.auth", "bili_dl.targets", "bili_dl.media", "bili_dl.content"})
    for py_file in sorted((SRC_ROOT / "core").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), forbidden)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} violates DAG: {violations}"


def test_targets_layer_never_imports_auth_or_media() -> None:
    forbidden = frozenset({"bili_dl.auth", "bili_dl.media", "bili_dl.content"})
    for py_file in sorted((SRC_ROOT / "targets").rglob("*.py")):
        violations = _matches_any(_imported_modules(py_file), forbidden)
        assert not violations, f"{py_file.relative_to(SRC_ROOT)} violates DAG: {violations}"
