"""Unit tests for Confluence environment settings."""

import logging
from pathlib import Path

import pytest

from docvendor.adapters.sources.confluence.settings import (
    load_confluence_settings,
    secret_value,
)
from docvendor.domain.errors import ConfigurationError

ENV_KEYS = (
    "CONFLUENCE_BASE_URL",
    "CONFLUENCE_AUTH_TYPE",
    "CONFLUENCE_USERNAME",
    "CONFLUENCE_API_TOKEN",
    "CONFLUENCE_PAT",
    "CME_CONFIG_PATH",
)


@pytest.fixture(autouse=True)
def _clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_cloud_settings_valid_and_strips_wiki_suffix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://x.atlassian.net/wiki/")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "user@example.com")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "my-token")

    settings = load_confluence_settings()
    assert settings.base_url == "https://x.atlassian.net"
    assert settings.auth_type == "cloud"
    assert settings.username == "user@example.com"
    assert secret_value(settings.api_token) == "my-token"


def test_datacenter_settings_valid_with_context_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://h/confluence/")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "my-pat")

    settings = load_confluence_settings()
    assert settings.base_url == "https://h/confluence"
    assert settings.auth_type == "datacenter"
    assert secret_value(settings.pat) == "my-pat"


def test_cloud_without_token_raises_without_leaking_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://x.atlassian.net")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "user@example.com")
    monkeypatch.setenv("CONFLUENCE_PAT", "topsecret-value")

    with pytest.raises(ConfigurationError, match="CONFLUENCE_API_TOKEN") as exc_info:
        load_confluence_settings()
    assert "topsecret-value" not in str(exc_info.value)


def test_datacenter_without_pat_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://h/confluence")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")

    with pytest.raises(ConfigurationError, match="CONFLUENCE_PAT"):
        load_confluence_settings()


def test_invalid_auth_type_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://x.atlassian.net")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "foo")

    with pytest.raises(ConfigurationError, match="auth_type"):
        load_confluence_settings()


def test_invalid_base_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "not-a-url")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "my-pat")

    with pytest.raises(ConfigurationError, match="base_url"):
        load_confluence_settings()


def test_cme_config_path_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "app_data.json"
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://h/confluence")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "my-pat")
    monkeypatch.setenv("CME_CONFIG_PATH", str(cfg))

    settings = load_confluence_settings()
    assert settings.cme_config_path == cfg


def test_cloud_refuses_an_unencrypted_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "http://x.atlassian.net")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "user@example.com")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "my-token")

    with pytest.raises(ConfigurationError, match="CONFLUENCE_BASE_URL must start with https://"):
        load_confluence_settings()


@pytest.mark.parametrize(
    ("url", "warns"),
    [
        ("http://wiki.example.com", True),
        ("https://wiki.example.com", False),
        ("http://127.0.0.1:8090", False),
        ("http://localhost:8090", False),
        ("http://[::1]:8090", False),
    ],
)
def test_datacenter_warns_about_an_unencrypted_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, url: str, warns: bool
) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", url)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "my-pat")

    with caplog.at_level(logging.WARNING):
        load_confluence_settings()

    assert ("CONFLUENCE_BASE_URL has no encryption" in caplog.text) is warns
