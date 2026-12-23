"""Confluence settings read from environment variables (and an optional .env file)."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.adapters.validation import (
    format_validation_error,
    is_unencrypted,
    secret_value,
    validate_http_url,
    warn_if_unencrypted,
)
from docvendor.domain.errors import ConfigurationError

type AuthType = Literal["cloud", "datacenter"]


class ConfluenceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONFLUENCE_", env_file=".env", extra="ignore")

    base_url: str
    auth_type: AuthType
    username: str | None = None
    api_token: SecretStr | None = None
    pat: SecretStr | None = None
    cme_config_path: Path | None = Field(default=None, validation_alias="CME_CONFIG_PATH")

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str) -> str:
        return validate_http_url(value.strip().rstrip("/"))

    @model_validator(mode="after")
    def _check_credentials(self) -> Self:
        if self.auth_type == "cloud":
            self.base_url = self.base_url.removesuffix("/wiki")
            if is_unencrypted(self.base_url):
                raise ValueError("CONFLUENCE_BASE_URL must start with https:// for cloud")
            if not self.username or not secret_value(self.api_token):
                raise ValueError("cloud auth needs CONFLUENCE_USERNAME and CONFLUENCE_API_TOKEN")
        elif not secret_value(self.pat):
            raise ValueError("datacenter auth needs CONFLUENCE_PAT")
        return self

    @property
    def wiki_url(self) -> str:
        """The address of the wiki. On Cloud, `base_url` is also the address of Jira."""
        return f"{self.base_url}/wiki" if self.auth_type == "cloud" else self.base_url


class _BaseUrlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONFLUENCE_", env_file=".env", extra="ignore")

    base_url: str = ""


def has_confluence_address() -> bool:
    """True when CONFLUENCE_BASE_URL has a value, also a wrong one."""
    return bool(_BaseUrlSettings().base_url.strip())


def load_confluence_settings() -> ConfluenceSettings:
    """Read settings from the environment. Raise ConfigurationError without leaking secrets."""
    try:
        settings = ConfluenceSettings()
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid Confluence configuration (environment variables):\n"
            + format_validation_error(exc)
        ) from exc
    warn_if_unencrypted("CONFLUENCE_BASE_URL", settings.base_url)
    return settings
