"""Shared HTTP retry helpers (equal jitter, RFC 9110 Retry-After, and error mapping)."""

import logging
import random
import ssl
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import SplitResult

import certifi
import httpx
import truststore
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.adapters.validation import format_validation_error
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
    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    ssl_cert_file: str | None = Field(default=None, validation_alias="SSL_CERT_FILE")
    use_system_ca: bool | None = Field(default=None, validation_alias="DOCVENDOR_USE_SYSTEM_CA")


def _tls_settings() -> _TlsSettings:
    try:
        return _TlsSettings()
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid certificate settings (environment variables):\n" + format_validation_error(exc)
        ) from exc


def ssl_cert_file() -> str | None:
    """Return SSL_CERT_FILE from the environment or the working-directory `.env` file."""
    value = (_tls_settings().ssl_cert_file or "").strip()
    return value or None


def trusts_system_ca(*, forced: bool) -> bool:
    """True when the certificates of the computer count. `forced` is the option --use-system-ca."""
    return forced or _tls_settings().use_system_ca is not False


def build_ssl_context(*, use_system_ca: bool = False) -> ssl.SSLContext | bool:
    """Trust the certificates of the computer, unless DOCVENDOR_USE_SYSTEM_CA turns that off."""
    cafile = ssl_cert_file()
    trusts_computer = trusts_system_ca(forced=use_system_ca)
    is_default = not use_system_ca and _tls_settings().use_system_ca is None
    try:
        if not trusts_computer:
            return ssl.create_default_context(cafile=cafile) if cafile else True
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # Python allows this for a certificate file: it can have only an intermediate certificate.
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if cafile:
            ctx.load_verify_locations(cafile=cafile)
        elif is_default:  # a small container can have no certificates
            ctx.load_verify_locations(cafile=certifi.where())
        return ctx
    except OSError as exc:
        raise ConfigurationError(f"Invalid SSL_CERT_FILE ({cafile}): {exc}") from exc


def untrusted_certificate_message(reason: object, *, own_variable: str | None = None) -> str:
    """Say what helps. `own_variable` names the certificate file of a program that has its own."""
    variable = own_variable or ("SSL_CERT_FILE" if ssl_cert_file() else None)
    if variable is None:
        advice = "set SSL_CERT_FILE to a PEM file with the certificate of your company"
    else:
        advice = f"check that the file in {variable} has the certificate of your company"
        if trusts_system_ca(forced=False):
            advice += (
                "; if it has, set DOCVENDOR_USE_SYSTEM_CA=false, because the rules of an "
                "operating system are stricter than those for a file"
            )
    return f"this computer does not trust the certificate of the server ({reason}); {advice}"


def _is_certificate_error(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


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
            if _is_certificate_error(exc):
                raise error_cls(untrusted_certificate_message(exc)) from exc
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
