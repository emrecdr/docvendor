"""Shared HTTP retry helpers (equal jitter, RFC 9110 Retry-After, and error mapping)."""

import logging
import random
import ssl
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import SplitResult

import httpx
import truststore
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.domain.errors import (
    ConfigurationError,
    DocumentNotFoundError,
    RemoteDocumentError,
    SyncError,
)

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10.0
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0


def effective_port(parts: SplitResult) -> int | None:
    """Return explicit port or default port for HTTP/HTTPS URLs."""
    if parts.port is not None:
        return parts.port
    return {"https": 443, "http": 80}.get(parts.scheme.lower())


def url_origin(parts: SplitResult) -> tuple[str, str, int | None]:
    """Return normalized ``(scheme, hostname, effective_port)`` tuple for origin comparisons."""
    return (parts.scheme.lower(), (parts.hostname or "").lower(), effective_port(parts))


class _TlsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ssl_cert_file: str | None = Field(default=None, validation_alias="SSL_CERT_FILE")


def ssl_cert_file() -> str | None:
    """Return SSL_CERT_FILE from the environment or the working-directory `.env` file."""
    value = (_TlsSettings().ssl_cert_file or "").strip()
    return value or None


def build_ssl_context(*, use_system_ca: bool = False) -> ssl.SSLContext | bool:
    """Return an OS-backed truststore SSLContext when requested, else httpx's default CA verify."""
    cafile = ssl_cert_file()
    if use_system_ca:
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if cafile:
            try:
                ctx.load_verify_locations(cafile=cafile)
            except OSError as exc:
                raise ConfigurationError(f"Invalid SSL_CERT_FILE ({cafile}): {exc}") from exc
        return ctx
    if cafile:
        try:
            return ssl.create_default_context(cafile=cafile)
        except OSError as exc:
            raise ConfigurationError(f"Invalid SSL_CERT_FILE ({cafile}): {exc}") from exc
    return True


def backoff_seconds(attempt: int, *, jitter: Callable[[], float] | None = None) -> float:
    """Exponential backoff with equal jitter in [base/2, base]."""
    base = float(2**attempt)
    rand = jitter() if jitter is not None else random.random()  # noqa: S311 - retry jitter only
    clamped = max(0.0, min(1.0, rand))
    return base / 2.0 + clamped * (base / 2.0)


def parse_retry_after(
    response: httpx.Response, *, now: Callable[[], datetime] | None = None
) -> float | None:
    """Parse numeric or HTTP-date Retry-After header, clamped to [0, MAX_RETRY_AFTER_SECONDS]."""
    header = response.headers.get("Retry-After", "").strip()
    if not header:
        return None
    if header.isdigit():
        return min(float(header), MAX_RETRY_AFTER_SECONDS)
    try:
        target = parsedate_to_datetime(header)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    current = now() if now is not None else datetime.now(UTC)
    delta = (target.astimezone(UTC) - current.astimezone(UTC)).total_seconds()
    return max(0.0, min(delta, MAX_RETRY_AFTER_SECONDS))


def get_with_retries(
    client: httpx.Client,
    url: str,
    *,
    params: Mapping[str, str | list[str]] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: httpx.Timeout | float | None = None,
    max_retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] | None = None,
    error_cls: type[SyncError],
) -> httpx.Response:
    """Execute GET with retries on network errors and retryable HTTP status codes."""
    attempt = 0
    while True:
        try:
            response = (
                client.get(url, params=params, headers=headers, timeout=timeout)
                if timeout is not None
                else client.get(url, params=params, headers=headers)
            )
        except (httpx.InvalidURL, httpx.DecodingError) as exc:
            raise error_cls(f"request failed: {exc}") from exc
        except httpx.TransportError as exc:
            if attempt >= max_retries:
                raise error_cls(f"network error: {exc}") from exc
            delay = backoff_seconds(attempt, jitter=jitter)
        else:
            if response.status_code not in RETRYABLE_STATUS_CODES or attempt >= max_retries:
                return response
            retry_after = parse_retry_after(response)
            delay = (
                retry_after if retry_after is not None else backoff_seconds(attempt, jitter=jitter)
            )
        attempt += 1
        logger.debug("Retrying %s in %.1fs (retry %d/%d)", url, delay, attempt, max_retries)
        sleep(delay)


def ensure_ok_response(
    response: httpx.Response,
    *,
    status_messages: Mapping[int, str],
    redirect_hint: str,
    error_cls: type[SyncError],
) -> httpx.Response:
    """Validate an HTTP response is 200 OK, raising `error_cls` on redirects or errors."""
    if 300 <= response.status_code < 400:
        raise error_cls(f"Unexpected HTTP redirect ({response.status_code}); {redirect_hint}")
    if response.status_code != 200:
        message = status_messages.get(
            response.status_code, f"HTTP {response.status_code}: unexpected response"
        )
        if response.status_code == 404 and error_cls is RemoteDocumentError:
            raise DocumentNotFoundError(message)
        raise error_cls(message)
    return response
