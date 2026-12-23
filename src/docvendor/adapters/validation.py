"""Shared Pydantic error formatting, configuration validation, and secret-handling helpers."""

import ipaddress
import logging
import os
from urllib.parse import urlsplit

from pydantic import SecretStr, ValidationError

logger = logging.getLogger(__name__)

# Env prefixes of the source settings that hold credentials; child processes never see them.
_SECRET_ENV_PREFIXES = ("CONFLUENCE_", "AZURE_DEVOPS_")


def secret_value(value: SecretStr | None) -> str:
    """Return the plain secret, or an empty string when it's not set."""
    return value.get_secret_value() if value is not None else ""


def scrubbed_child_env() -> dict[str, str]:
    """Return a copy of the environment without this tool's credential variables."""
    return {k: v for k, v in os.environ.items() if not k.startswith(_SECRET_ENV_PREFIXES)}


def validate_http_url(url: str) -> str:
    """Ensure `url` is an absolute http(s) URL with a non-empty host."""
    try:
        parts = urlsplit(url)
        # Reading the port checks it too.
        is_valid = parts.scheme in {"http", "https"} and bool(parts.netloc) and parts.port != 0
    except ValueError:  # its text can repeat a password in the URL
        is_valid = False
    if not is_valid:
        raise ValueError("must be an absolute http(s) URL")
    return url


def is_unencrypted(url: str) -> bool:
    """True when a credential for the valid `url` would cross a network without encryption."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        is_this_computer = ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name, not an address
        is_this_computer = host == "localhost"
    return parts.scheme == "http" and not is_this_computer


def warn_if_unencrypted(setting: str, url: str) -> None:
    """Warn only: a server inside a company network can have no https."""
    if is_unencrypted(url):
        logger.warning(
            "%s has no encryption (http://), so others on the network can read the access token; "
            "use https:// if the server supports it",
            setting,
        )


def format_validation_error(exc: ValidationError) -> str:
    lines: list[str] = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {location}: {error['msg']}")
    return "\n".join(lines)
