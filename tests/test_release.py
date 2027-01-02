"""Checks of what a release promises: the install commands and the licence."""

import re
import tomllib
from importlib.metadata import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL_REF_RE = re.compile(r"github\.com/emrecdr/docvendor@([^\"\s]+)")
INSTALL_COMMAND_RE = re.compile(r"uv tool install .*")
USER_FILES = (
    "README.md",
    "examples/ci/github-actions-sync.yml",
    "examples/ci/azure-pipelines.yml",
)


@pytest.mark.parametrize("path", USER_FILES)
def test_install_commands_name_the_current_release(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert set(INSTALL_REF_RE.findall(text)) == {f"v{config['project']['version']}"}


@pytest.mark.parametrize("path", [*USER_FILES, ".github/workflows/install.yml"])
def test_install_commands_have_the_python_and_the_waiting_time_of_the_project(path: str) -> None:
    """`uv tool install` reads neither `uv.lock` nor `[tool.uv]` of this project."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = config["project"]
    commands = INSTALL_COMMAND_RE.findall((ROOT / path).read_text(encoding="utf-8"))
    assert commands
    days = config["tool"]["uv"]["exclude-newer"].removeprefix("P").removesuffix("D")
    assert [c for c in commands if f'--exclude-newer "{days} days"' not in c] == []
    # An older Python than `requires-python` would stop the installation.
    python = project["requires-python"].removeprefix(">=")
    assert [c for c in commands if f"--python {python} " not in c] == []


def test_every_setting_names_the_same_python() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    python = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert config["project"]["requires-python"] == f">={python}"
    assert config["tool"]["pyrefly"]["python-version"] == python


def test_package_has_the_licence() -> None:
    package = metadata("docvendor")
    assert package["License-Expression"] == "MIT"
    assert package.get_all("License-File") == ["LICENSE"]
