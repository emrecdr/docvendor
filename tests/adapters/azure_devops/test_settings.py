"""Unit tests for Azure DevOps environment settings."""

from pathlib import Path

import pytest

from docvendor.adapters.sources.azure_devops.settings import (
    azure_devops_org_url,
    load_azure_devops_settings,
    secret_value,
)
from docvendor.domain.errors import ConfigurationError

ENV_KEYS = (
    "AZURE_DEVOPS_AUTH_TYPE",
    "AZURE_DEVOPS_PAT",
    "AZURE_DEVOPS_EXT_PAT",
    "AZURE_DEVOPS_TENANT",
    "AZURE_DEVOPS_ORG_URL",
)


@pytest.fixture(autouse=True)
def _clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_to_az_cli() -> None:
    settings = load_azure_devops_settings()
    assert settings.auth_type == "az_cli"
    assert secret_value(settings.pat) == ""
    assert settings.org_url is None
    assert settings.tenant is None


def test_pat_auto_selects_pat_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "my-pat")
    settings = load_azure_devops_settings()
    assert settings.auth_type == "pat"
    assert secret_value(settings.pat) == "my-pat"


def test_ext_pat_alias_is_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "ext-pat")
    settings = load_azure_devops_settings()
    assert settings.auth_type == "pat"
    assert secret_value(settings.pat) == "ext-pat"


def test_explicit_az_cli_overrides_pat_auto_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_AUTH_TYPE", "az_cli")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "my-pat")
    settings = load_azure_devops_settings()
    assert settings.auth_type == "az_cli"


def test_pat_auth_without_pat_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_AUTH_TYPE", "pat")
    with pytest.raises(ConfigurationError, match="AZURE_DEVOPS_PAT"):
        load_azure_devops_settings()


def test_org_url_normalization_and_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "https://dev.azure.com/myorg/")
    monkeypatch.setenv("AZURE_DEVOPS_TENANT", "tenant-123")
    settings = load_azure_devops_settings()
    assert settings.org_url == "https://dev.azure.com/myorg"
    assert settings.tenant == "tenant-123"


def test_blank_org_url_becomes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "   ")
    assert load_azure_devops_settings().org_url is None


def test_invalid_org_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "not-a-url")
    with pytest.raises(ConfigurationError, match="org_url"):
        load_azure_devops_settings()


@pytest.mark.parametrize(
    ("value", "org_url"),
    [
        ("https://dev.azure.com/my%20org", "https://dev.azure.com/my%20org"),
        ("https://myorg.visualstudio.com", "https://myorg.visualstudio.com"),
        (
            "https://myorg.visualstudio.com/DefaultCollection",
            "https://myorg.visualstudio.com/DefaultCollection",
        ),
        # Azure DevOps shows this form in the address to clone a repository.
        ("https://myorg@dev.azure.com/myorg", "https://dev.azure.com/myorg"),
        ("https://user:secret@tfs.corp:8080/tfs/A", "https://tfs.corp:8080/tfs/A"),
    ],
)
def test_org_url_has_no_user(monkeypatch: pytest.MonkeyPatch, value: str, org_url: str) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", value)
    assert load_azure_devops_settings().org_url == org_url


@pytest.mark.parametrize(
    "value",
    [
        "https://dev.azure.com",
        "https://dev.azure.com/myorg/myproject",
        "https://myorg.visualstudio.com/myproject",
        "https://user:secret@dev.azure.com/myorg/myproject",
    ],
)
def test_org_url_must_name_the_organization_only(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Azure DevOps lists repositories below a project too, but no document would be accepted."""
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", value)
    with pytest.raises(ConfigurationError, match="without a project") as exc_info:
        load_azure_devops_settings()
    assert "secret" not in str(exc_info.value)


def test_invalid_auth_type_raises_without_leaking_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_AUTH_TYPE", "oauth")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "topsecret-pat")
    with pytest.raises(ConfigurationError, match="auth_type") as exc_info:
        load_azure_devops_settings()
    assert "topsecret-pat" not in str(exc_info.value)


def test_azure_devops_org_url_reads_dotenv_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert azure_devops_org_url() is None

    # Reads .env even when AZURE_DEVOPS_AUTH_TYPE=pat has no PAT configured
    (tmp_path / ".env").write_text(
        "AZURE_DEVOPS_AUTH_TYPE=pat\n"
        "AZURE_DEVOPS_ORG_URL=https://tfs.corp/tfs/DefaultCollection/\n",
        encoding="utf-8",
    )
    assert azure_devops_org_url() == "https://tfs.corp/tfs/DefaultCollection"

    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "https://dev.azure.com/myorg/")
    assert azure_devops_org_url() == "https://dev.azure.com/myorg"

    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "not-a-url")
    assert azure_devops_org_url() is None


def test_warns_about_an_unencrypted_server(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "my-pat")
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "http://tfs.example.com/tfs/Collection")
    load_azure_devops_settings()
    assert "AZURE_DEVOPS_ORG_URL has no encryption" in caplog.text
    assert "my-pat" not in caplog.text
