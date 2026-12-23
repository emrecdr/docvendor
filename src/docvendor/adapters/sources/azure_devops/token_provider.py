"""Acquires and refreshes Azure DevOps Entra ID access tokens via Azure CLI (`az`)."""

import logging
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, Field, ValidationError

from docvendor.adapters.validation import scrubbed_child_env
from docvendor.domain.errors import ConfigurationError

logger = logging.getLogger(__name__)

# Well-known Microsoft Entra ID application/resource ID for Azure DevOps Services.
AZURE_DEVOPS_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798"
DEFAULT_TIMEOUT_SECONDS = 30.0
_OUTPUT_TAIL_CHARS = 1000


class _AzTokenResponse(BaseModel):
    access_token: str = Field(alias="accessToken", min_length=1)
    expires_on: int | None = None


@dataclass(frozen=True, slots=True)
class AccessToken:
    """Bearer token paired with optional POSIX epoch expiry timestamp."""

    token: str
    expires_at: float | None = None


def resolve_az_command() -> list[str]:
    """Find the `az` executable on PATH."""
    executable = shutil.which("az")
    if executable is None:
        raise ConfigurationError(
            "'az' executable not found; install Azure CLI and run 'az login', "
            "or set AZURE_DEVOPS_PAT / AZURE_DEVOPS_EXT_PAT"
        )
    return [executable]


def fetch_az_cli_token_info(
    command: Sequence[str],
    *,
    tenant: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> AccessToken:
    """Run `az account get-access-token` once and return token + optional expiry epoch."""
    full_cmd = [
        *command,
        "account",
        "get-access-token",
        "--resource",
        AZURE_DEVOPS_RESOURCE_ID,
        "--output",
        "json",
        "--only-show-errors",
    ]
    if tenant:
        full_cmd.extend(["--tenant", tenant])

    logger.debug("Acquiring Azure DevOps access token via Azure CLI")
    try:
        completed = subprocess.run(  # noqa: S603 - fixed executable, no shell
            full_cmd,
            env=scrubbed_child_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",  # undecodable output must not escape as UnicodeDecodeError
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigurationError(f"cannot run Azure CLI: {exc}") from exc

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()[-_OUTPUT_TAIL_CHARS:]
        raise ConfigurationError(
            f"Azure CLI authentication failed (run 'az login' or set AZURE_DEVOPS_PAT): {detail}"
        )

    try:
        parsed = _AzTokenResponse.model_validate_json(completed.stdout)
    except ValidationError as exc:
        raise ConfigurationError(
            "Azure CLI returned an unexpected token response (missing accessToken)"
        ) from exc
    return AccessToken(
        token=parsed.access_token,
        expires_at=float(parsed.expires_on) if parsed.expires_on is not None else None,
    )


def fetch_az_cli_token(
    command: Sequence[str],
    *,
    tenant: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Run `az account get-access-token` once and return the bearer token string."""
    return fetch_az_cli_token_info(command, tenant=tenant, timeout_seconds=timeout_seconds).token


class AzCliBearerAuth(httpx.Auth):
    """Thread-safe httpx.Auth that refreshes Azure CLI bearer tokens near expiry or on 401/203."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        tenant: str | None = None,
        initial_token: AccessToken | None = None,
        refresh_margin_seconds: float = 60.0,
        clock: Callable[[], float] = time.time,
        fetcher: Callable[..., AccessToken] = fetch_az_cli_token_info,
    ) -> None:
        self._command = list(command)
        self._tenant = tenant
        self._current = initial_token
        self._refresh_margin_seconds = refresh_margin_seconds
        self._clock = clock
        self._fetcher = fetcher
        self._lock = threading.Lock()
        self._unrefreshable_token: str | None = None  # az already failed to replace it

    def _get_token(self, *, failed_token: str | None = None) -> str:
        with self._lock:
            now = self._clock()
            current = self._current
            rejected = current is not None and current.token == failed_token
            if rejected and failed_token == self._unrefreshable_token:
                # Fail fast: rerunning az for every remaining document would only repeat it.
                raise ConfigurationError("Azure CLI token refresh already failed in this run")
            if (
                current is None
                or rejected
                or (
                    current.expires_at is not None
                    and now >= current.expires_at - self._refresh_margin_seconds
                    and current.token != self._unrefreshable_token
                )
            ):
                try:
                    fresh = self._fetcher(self._command, tenant=self._tenant)
                except ConfigurationError as exc:
                    if current is None:
                        raise
                    self._unrefreshable_token = current.token
                    if rejected:
                        raise
                    # Send the old token: it can still be valid, and when it is not, the server
                    # answers 401. Then only this document fails, and the run reports the others.
                    logger.warning("Azure CLI token refresh failed: %s", exc)
                    return current.token
                self._current = current = fresh
            return current.token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        token = self._get_token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code in {203, 401}:
            try:
                fresh_token = self._get_token(failed_token=token)
            except ConfigurationError as exc:
                # Keep the 401/203 response so the caller fails this document only.
                logger.warning("Azure CLI token refresh failed: %s", exc)
                return
            request.headers["Authorization"] = f"Bearer {fresh_token}"
            yield request
