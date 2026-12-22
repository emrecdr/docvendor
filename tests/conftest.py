"""Fixtures shared by all test modules."""

from collections.abc import Callable, Generator
from pathlib import Path

import pytest

from tests.confluence_server import ConfluenceServer, running_server


@pytest.fixture
def make_symlink() -> Callable[[Path, Path], None]:
    """Return ``make_symlink(link, target)``; skip the test when the OS refuses symlinks."""

    def _make(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError) as exc:  # e.g. Windows without Developer Mode
            pytest.skip(f"cannot create symlinks here: {exc}")

    return _make


@pytest.fixture
def confluence() -> Generator[ConfluenceServer]:
    with running_server() as server:
        yield server
