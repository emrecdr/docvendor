"""Local source settings read from environment variables (and an optional .env file)."""

from pathlib import Path

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.adapters.validation import format_validation_error
from docvendor.domain.errors import ConfigurationError


class LocalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOCAL_DOCS_", env_file=".env", extra="ignore")

    root: Path | None = None

    @field_validator("root", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("root", mode="after")
    @classmethod
    def _validate_root(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        resolved = value.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"LOCAL_DOCS_ROOT directory does not exist: {resolved}")
        return resolved


def load_local_settings() -> LocalSettings:
    """Read local source settings from the environment. Raise ConfigurationError on failure."""
    try:
        return LocalSettings()
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid local source configuration (environment variables):\n"
            + format_validation_error(exc)
        ) from exc
