"""Guards the dependency rule: inner layers never import outer layers or infrastructure."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from docvendor.bootstrap import CONNECTION_CHECKS, SOURCE_FACTORIES
from docvendor.domain.models import SourceKind

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "docvendor"
OUTER = ("docvendor.adapters", "docvendor.bootstrap", "docvendor.cli")
INFRASTRUCTURE = (
    "atlassian",
    "certifi",
    "httpx",
    "yaml",
    "pydantic",
    "pydantic_settings",
    "typer",
    "subprocess",
    "truststore",
    "confluence_markdown_exporter",
    "lxml",
    "markdown_it",
    "markitdown",
    "pdfplumber",
    "pypdfium2",
    "pptx",
)
OFFICE_PACKAGES = ("lxml", "markitdown", "pdfplumber", "pptx", "pypdfium2")
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "domain": ("docvendor.application", *OUTER, *INFRASTRUCTURE),
    "application": (*OUTER, *INFRASTRUCTURE),
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


# Guards RULE-001 in docs/project-records/HARD_RULES.md.
@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_layer_does_not_import_outer_layers(layer: str) -> None:
    violations = [
        f"{file.relative_to(PACKAGE_ROOT)} imports {module}"
        for file in (PACKAGE_ROOT / layer).rglob("*.py")
        for module in _imported_modules(file)
        if any(module == bad or module.startswith(f"{bad}.") for bad in FORBIDDEN[layer])
    ]
    assert violations == []


def test_docvendor_starts_without_the_optional_packages() -> None:
    """The development environment always has them, so no other test shows a wrong import."""
    code = f"import sys; sys.modules.update(dict.fromkeys({OFFICE_PACKAGES})); import docvendor.cli"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_every_source_kind_has_a_factory() -> None:
    assert set(SOURCE_FACTORIES) == set(SourceKind)


def test_ping_checks_every_source_with_a_sign_in() -> None:
    assert set(CONNECTION_CHECKS) == set(SourceKind) - {SourceKind.LOCAL}


def test_text_files_are_written_with_lf_line_endings() -> None:
    """Without `newline`, Windows writes CRLF, so the same document gets another SHA-256 there."""
    violations = [
        f"{file.relative_to(PACKAGE_ROOT)}:{node.lineno}"
        for file in PACKAGE_ROOT.rglob("*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write_text"
        and not any(
            keyword.arg == "newline"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "\n"
            for keyword in node.keywords
        )
    ]
    assert violations == []


def test_only_load_yaml_reads_yaml() -> None:
    """PyYAML raises all kinds of errors for a wrong value, and only `load_yaml` knows them."""
    readers = {
        file.relative_to(PACKAGE_ROOT).as_posix()
        for file in PACKAGE_ROOT.rglob("*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "yaml"
        and "load" in node.attr
    }
    assert readers == {"adapters/validation.py"}
