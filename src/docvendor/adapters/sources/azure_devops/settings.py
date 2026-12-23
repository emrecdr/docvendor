"""Azure DevOps settings read from environment variables (and an optional .env file)."""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.adapters.validation import (
    format_validation_error,
    secret_value,
    validate_http_url,
    warn_if_unencrypted,
)
from docvendor.domain.errors import ConfigurationError

type AzureDevOpsAuthType = Literal["az_cli", "pat"]


def _clean_org_url(value: str | None) -> str | None:
    """Remove a user name or password too: they are not used, and messages show the address."""
    if value is None:
        return None
    url = value.strip().rstrip("/")
    if not url:
        return None
    parts = urlsplit(validate_http_url(url))
    host = (parts.hostname or "").lower()
    folders = [folder.lower() for folder in parts.path.split("/") if folder]
    if (host == "dev.azure.com" and len(folders) != 1) or (
        host.endswith(".visualstudio.com") and folders not in ([], ["defaultcollection"])
    ):
        raise ValueError(
            "must be the address of the organization, such as https://dev.azure.com/myorg, "
            "without a project"
        )
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


class _OrgUrlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AZURE_DEVOPS_", env_file=".env", extra="ignore")

    org_url: str | None = None

    @field_validator("org_url")
    @classmethod
    def _normalize_org_url(cls, value: str | None) -> str | None:
        return _clean_org_url(value)


def azure_devops_org_url() -> str | None:
    """Return AZURE_DEVOPS_ORG_URL from env or `.env` without requiring ADO auth settings."""
    try:
        return _OrgUrlSettings().org_url
    except ValidationError:
        return None


class AzureDevOpsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AZURE_DEVOPS_", env_file=".env", extra="ignore")

    auth_type: AzureDevOpsAuthType | None = None
    pat: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT"),
    )
    tenant: str | None = None
    org_url: str | None = None

    @field_validator("org_url")
    @classmethod
    def _normalize_org_url(cls, value: str | None) -> str | None:
        return _clean_org_url(value)

    @model_validator(mode="after")
    def _resolve_auth(self) -> Self:
        has_pat = bool(secret_value(self.pat))
        if self.auth_type is None:
            self.auth_type = "pat" if has_pat else "az_cli"
        elif self.auth_type == "pat" and not has_pat:
            raise ValueError("pat auth needs AZURE_DEVOPS_PAT or AZURE_DEVOPS_EXT_PAT")
        return self


def load_azure_devops_settings() -> AzureDevOpsSettings:
    """Read settings from the environment. Raise ConfigurationError without leaking secrets."""
    try:
        settings = AzureDevOpsSettings()
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid Azure DevOps configuration (environment variables):\n"
            + format_validation_error(exc)
        ) from exc
    if settings.org_url is not None:
        warn_if_unencrypted("AZURE_DEVOPS_ORG_URL", settings.org_url)
    return settings
