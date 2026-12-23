"""Unit tests for Azure CLI token provider."""

import sys
from pathlib import Path

import httpx
import pytest
import respx

from docvendor.adapters.sources.azure_devops.token_provider import (
    AccessToken,
    AzCliBearerAuth,
    fetch_az_cli_token,
    fetch_az_cli_token_info,
    resolve_az_command,
)
from docvendor.domain.errors import ConfigurationError

FAKE_AZ = Path(__file__).with_name("fake_az.py")


def test_fetch_az_cli_token_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "ok")
    assert fetch_az_cli_token([sys.executable, str(FAKE_AZ)]) == "az-cli-token"


def test_fetch_az_cli_token_passes_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "ok")
    monkeypatch.setenv("FAKE_AZ_EXPECT_TENANT", "my-tenant")
    assert fetch_az_cli_token([sys.executable, str(FAKE_AZ)], tenant="my-tenant") == "az-cli-token"


def test_fetch_az_cli_token_strips_secret_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "ok")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "secret")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "secret")
    assert fetch_az_cli_token([sys.executable, str(FAKE_AZ)]) == "az-cli-token"


def test_az_cli_bearer_auth_refresh_failure_after_401_keeps_response() -> None:
    fetches: list[str] = []

    def failing_fetcher(_cmd: list[str], *, tenant: str | None = None) -> AccessToken:
        fetches.append("az")
        raise ConfigurationError("Azure CLI authentication failed")

    auth = AzCliBearerAuth(
        ["az"], initial_token=AccessToken(token="tok-1"), fetcher=failing_fetcher
    )
    with respx.mock() as mock:
        route = mock.get("https://dev.azure.com/org/proj/_apis/git").mock(
            return_value=httpx.Response(401)
        )
        with httpx.Client(auth=auth) as client:
            # Two documents: the second must not rerun az for the same rejected token.
            responses = [client.get("https://dev.azure.com/org/proj/_apis/git") for _ in range(2)]

    assert [resp.status_code for resp in responses] == [401, 401]
    assert route.call_count == 2
    assert fetches == ["az"]


def test_fetch_az_cli_token_fail_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "fail")
    with pytest.raises(ConfigurationError, match="az login"):
        fetch_az_cli_token([sys.executable, str(FAKE_AZ)])


@pytest.mark.parametrize("mode", ["badjson", "notjson"])
def test_fetch_az_cli_token_invalid_json(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", mode)
    with pytest.raises(ConfigurationError, match="unexpected token response"):
        fetch_az_cli_token([sys.executable, str(FAKE_AZ)])


def test_fetch_az_cli_token_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "sleep")
    with pytest.raises(ConfigurationError, match="cannot run Azure CLI"):
        fetch_az_cli_token([sys.executable, str(FAKE_AZ)], timeout_seconds=0.2)


def test_fetch_az_cli_token_missing_binary() -> None:
    with pytest.raises(ConfigurationError, match="cannot run Azure CLI"):
        fetch_az_cli_token(["/nonexistent/az"])


def test_resolve_az_command_found_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: "/opt/homebrew/bin/az")
    assert resolve_az_command() == ["/opt/homebrew/bin/az"]

    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(ConfigurationError, match="'az' executable not found"):
        resolve_az_command()


def test_az_cli_bearer_auth_proactive_expiry_and_401_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AZ_MODE", "ok")
    info = fetch_az_cli_token_info([sys.executable, str(FAKE_AZ)])
    assert info == AccessToken(token="az-cli-token", expires_at=None)

    now = [1000.0]
    issued = iter(
        [
            AccessToken(token="tok-2", expires_at=1200.0),
            AccessToken(token="tok-3", expires_at=1500.0),
            AccessToken(token="tok-4", expires_at=1800.0),
        ]
    )
    calls: list[tuple[list[str], str | None]] = []

    def fake_fetcher(cmd: list[str], *, tenant: str | None = None) -> AccessToken:
        calls.append((cmd, tenant))
        return next(issued)

    auth = AzCliBearerAuth(
        ["az"],
        tenant="t-1",
        initial_token=AccessToken(token="tok-1", expires_at=1050.0),
        refresh_margin_seconds=60.0,
        clock=lambda: now[0],
        fetcher=fake_fetcher,
    )

    with respx.mock() as mock:
        route = mock.get("https://dev.azure.com/org/proj/_apis/git").mock(
            side_effect=[
                httpx.Response(401),
                httpx.Response(200, text="ok"),
                httpx.Response(203),
                httpx.Response(200, text="ok-203"),
            ]
        )
        with httpx.Client(auth=auth) as client:
            resp = client.get("https://dev.azure.com/org/proj/_apis/git")
            resp_203 = client.get("https://dev.azure.com/org/proj/_apis/git")

    assert resp.status_code == 200
    assert resp_203.status_code == 200
    assert route.calls[0].request.headers["Authorization"] == "Bearer tok-2"
    assert route.calls[1].request.headers["Authorization"] == "Bearer tok-3"
    assert route.calls[2].request.headers["Authorization"] == "Bearer tok-3"
    assert route.calls[3].request.headers["Authorization"] == "Bearer tok-4"
    assert calls == [(["az"], "t-1"), (["az"], "t-1"), (["az"], "t-1")]


def test_az_cli_bearer_auth_sends_the_old_token_when_an_early_refresh_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = [1000.0]
    fetches: list[str] = []

    def failing_fetcher(_cmd: list[str], *, tenant: str | None = None) -> AccessToken:
        fetches.append("az")
        raise ConfigurationError("Azure CLI authentication failed")

    auth = AzCliBearerAuth(
        ["az"],
        initial_token=AccessToken(token="tok-1", expires_at=1050.0),
        clock=lambda: now[0],
        fetcher=failing_fetcher,
    )
    with respx.mock() as mock:
        route = mock.get("https://dev.azure.com/org/proj/_apis/git").mock(
            side_effect=[httpx.Response(200), httpx.Response(401), httpx.Response(401)]
        )
        with httpx.Client(auth=auth) as client:
            statuses = [client.get("https://dev.azure.com/org/proj/_apis/git").status_code]
            now[0] = 1100.0  # expired: the server refuses the token, and each document fails
            statuses += [
                client.get("https://dev.azure.com/org/proj/_apis/git").status_code for _ in range(2)
            ]

    assert statuses == [200, 401, 401]
    assert route.calls[0].request.headers["Authorization"] == "Bearer tok-1"
    assert fetches == ["az"]
    assert "Azure CLI token refresh failed" in caplog.text


def test_az_cli_bearer_auth_without_any_token_fails() -> None:
    def failing_fetcher(_cmd: list[str], *, tenant: str | None = None) -> AccessToken:
        raise ConfigurationError("Azure CLI authentication failed")

    auth = AzCliBearerAuth(["az"], fetcher=failing_fetcher)
    with (
        httpx.Client(auth=auth) as client,
        pytest.raises(ConfigurationError, match="authentication failed"),
    ):
        client.get("https://dev.azure.com/org/proj/_apis/git")
