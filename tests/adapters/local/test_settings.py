"""Unit tests for local source settings (LOCAL_DOCS_ROOT)."""

from pathlib import Path

import pytest

from docvendor.adapters.sources.local.settings import load_local_settings
from docvendor.domain.errors import ConfigurationError


def test_local_settings_unset_and_blank(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOCAL_DOCS_ROOT", raising=False)
    assert load_local_settings().root is None

    monkeypatch.setenv("LOCAL_DOCS_ROOT", "   ")
    assert load_local_settings().root is None


def test_local_settings_resolves_dir_and_home_expansion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    docs_root = tmp_path / "vault"
    docs_root.mkdir()
    monkeypatch.setenv("LOCAL_DOCS_ROOT", str(docs_root))
    assert load_local_settings().root == docs_root.resolve()

    home_sub = tmp_path / "home" / "notes"
    home_sub.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # "~" on Windows
    monkeypatch.setenv("LOCAL_DOCS_ROOT", "~/notes")
    assert load_local_settings().root == home_sub.resolve()


def test_local_settings_missing_directory_raises_configuration_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    missing = tmp_path / "does-not-exist"
    monkeypatch.setenv("LOCAL_DOCS_ROOT", str(missing))
    with pytest.raises(ConfigurationError, match="LOCAL_DOCS_ROOT directory does not exist"):
        load_local_settings()
