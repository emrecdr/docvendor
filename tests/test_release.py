"""Checks of what a release promises: the install commands and the licence."""

import re
import tomllib
from importlib.metadata import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL_REF_RE = re.compile(r"github\.com/emrecdr/docvendor@([^\"\s]+)")


@pytest.mark.parametrize(
    "path",
    ["README.md", "examples/ci/github-actions-sync.yml", "examples/ci/azure-pipelines.yml"],
)
def test_install_commands_name_the_current_release(path: str) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    refs = INSTALL_REF_RE.findall((ROOT / path).read_text(encoding="utf-8"))
    assert set(refs) == {f"v{project['version']}"}


def test_package_has_the_licence() -> None:
    package = metadata("docvendor")
    assert package["License-Expression"] == "MIT"
    assert package.get_all("License-File") == ["LICENSE"]
