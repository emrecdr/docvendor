"""Checks of what a release promises: the install commands and the licence."""

import re
import tomllib
from importlib.metadata import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL_REF_RE = re.compile(r"github\.com/emrecdr/docvendor@([^\"\s]+)")
INSTALL_COMMAND_RE = re.compile(r"uv tool install .*")


@pytest.mark.parametrize(
    "path",
    ["README.md", "examples/ci/github-actions-sync.yml", "examples/ci/azure-pipelines.yml"],
)
def test_install_commands_name_the_current_release_and_a_waiting_time(path: str) -> None:
    """`uv tool install` reads neither `uv.lock` nor `[tool.uv]` of this project."""
    text = (ROOT / path).read_text(encoding="utf-8")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert set(INSTALL_REF_RE.findall(text)) == {f"v{project['version']}"}
    commands = INSTALL_COMMAND_RE.findall(text)
    assert commands
    assert [c for c in commands if '--exclude-newer "3 days"' not in c] == []


def test_package_has_the_licence() -> None:
    package = metadata("docvendor")
    assert package["License-Expression"] == "MIT"
    assert package.get_all("License-File") == ["LICENSE"]
