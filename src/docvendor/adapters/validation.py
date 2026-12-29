"""Shared YAML reading, Pydantic error formatting, configuration validation, and secret handling."""

import ipaddress
import logging
import os
from urllib.parse import urlsplit

import yaml
from pydantic import SecretStr, ValidationError

logger = logging.getLogger(__name__)

# Env prefixes of the source settings that hold credentials; child processes never see them.
_SECRET_ENV_PREFIXES = ("CONFLUENCE_", "AZURE_DEVOPS_")


class _YamlLoader(yaml.SafeLoader):
    """Reads a date that does not exist, such as 2024-02-30, as text. PyYAML stops there."""

    def construct_date_or_text(self, node: yaml.ScalarNode) -> object:
        try:
            return self.construct_yaml_timestamp(node)
        except ValueError:
            return self.construct_scalar(node)


_YamlLoader.add_constructor("tag:yaml.org,2002:timestamp", _YamlLoader.construct_date_or_text)


def load_yaml(text: str) -> object:
    """Read YAML. Raise only yaml.YAMLError, whatever is wrong with the text.

    For a wrong value such as `!!bool maybe`, PyYAML raises the error of its own Python code.
    """
    try:
        return yaml.load(text, Loader=_YamlLoader)  # noqa: S506 - it is a SafeLoader
    except yaml.YAMLError:
        raise
    except Exception as exc:
        raise yaml.YAMLError(f"a value is not valid ({type(exc).__name__}: {exc})") from exc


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


def printable_url(url: str) -> str:
    """For a URL that goes into a report: it must not add a line or a code for the terminal."""
    if not url.isprintable():
        raise ValueError("must have no line break or other character that nobody can see")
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
