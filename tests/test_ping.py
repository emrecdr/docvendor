"""End-to-end tests for `docvendor ping`, from the settings to the exit code."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from docvendor.cli import app

CLOUD_USER = "https://company.atlassian.net/wiki/rest/api/user/current"
WIKI = "https://wiki.example.com/confluence"
ORG = "https://dev.azure.com/myorg"
REPOSITORIES = f"{ORG}/_apis/git/repositories"
ADA = httpx.Response(200, json={"type": "known", "displayName": "Ada"})
ONE_REPOSITORY = httpx.Response(200, json={"value": [{"name": "repo"}], "count": 1})

runner = CliRunner()


@pytest.fixture(autouse=True)
def _confluence_only(confluence_cloud: None, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AUTH_TYPE", "EXT_PAT", "ORG_URL", "PAT"):
        monkeypatch.delenv(f"AZURE_DEVOPS_{name}", raising=False)

    def _refuse(**_: object) -> list[str]:
        raise AssertionError("ping must not start cme")

    monkeypatch.setattr("docvendor.adapters.sources.confluence.source.resolve_cme_command", _refuse)


def _use_azure_devops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")


def _ping() -> tuple[int, dict[str, tuple[str, str]]]:
    """Return the exit code, and the status and message of each connection."""
    result = runner.invoke(app, ["ping", "--format", "json"])
    connections = json.loads(result.stdout)["connections"]
    return result.exit_code, {
        item["connection"]: (item["status"], item["message"]) for item in connections
    }


def test_ping_signs_in_and_reads_no_document(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_azure_devops(monkeypatch)
    with respx.mock as router:
        user = router.get(CLOUD_USER).mock(return_value=ADA)
        repositories = router.get(REPOSITORIES).mock(return_value=ONE_REPOSITORY)
        result = runner.invoke(app, ["ping"])
        assert router.calls.call_count == 2
    assert result.exit_code == 0, result.output
    title, header, *rows = result.stdout.splitlines()
    assert title == "Connections"
    assert header.split() == ["STATUS", "CONNECTION", "DETAILS"]
    assert [row.split(maxsplit=2) for row in rows] == [
        ["OK", "azure_devops", "signed in, repositories that you can read: 1"],
        ["OK", "confluence", "signed in as Ada"],
    ]
    for route in (user, repositories):
        assert route.calls.last.request.headers["Authorization"].startswith("Basic ")
    assert list(Path().iterdir()) == []


def test_ping_data_center_with_settings_from_the_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BASE_URL", "AUTH_TYPE", "USERNAME", "API_TOKEN"):
        monkeypatch.delenv(f"CONFLUENCE_{name}")
    Path(".env").write_text(
        f"CONFLUENCE_BASE_URL={WIKI}\nCONFLUENCE_AUTH_TYPE=datacenter\nCONFLUENCE_PAT=pat\n",
        encoding="utf-8",
    )
    with respx.mock as router:
        user = router.get(f"{WIKI}/rest/api/user/current").mock(return_value=ADA)
        exit_code, connections = _ping()
    assert (exit_code, connections["confluence"]) == (0, ("OK", "signed in as Ada"))
    assert user.calls.last.request.headers["Authorization"] == "Bearer pat"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(401), "authentication failed"),
        (httpx.Response(302), "CONFLUENCE_BASE_URL or SSO"),
        (httpx.Response(404), "no Confluence at this address (check CONFLUENCE_BASE_URL)"),
        (httpx.Response(200, text="<html>"), "invalid JSON"),
        (httpx.Response(200, json=[]), "unexpected response"),
        # A public server answers a wrong token like a visitor, so a missing page is no surprise.
        (
            httpx.Response(200, json={"type": "anonymous", "displayName": "Anonymous"}),
            "did not accept the credentials",
        ),
    ],
)
def test_ping_shows_why_confluence_refuses(answer: httpx.Response, message: str) -> None:
    with respx.mock as router:
        router.get(CLOUD_USER).mock(return_value=answer)
        exit_code, connections = _ping()
    assert exit_code == 1
    status, details = connections["confluence"]
    assert status == "FAILED"
    assert message in details


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(203), "az login"),
        (httpx.Response(302), "AZURE_DEVOPS_ORG_URL"),
        (httpx.Response(404), "no organization at this address (check AZURE_DEVOPS_ORG_URL)"),
        (httpx.Response(200, text="<html>"), "invalid JSON"),
        (httpx.Response(200, json=[]), "unexpected response"),
        (httpx.Response(200, json={"value": [], "count": 0}), "cannot read any repository"),
    ],
)
def test_ping_shows_why_azure_devops_refuses(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response, message: str
) -> None:
    _use_azure_devops(monkeypatch)
    with respx.mock as router:
        router.get(CLOUD_USER).mock(return_value=ADA)
        router.get(REPOSITORIES).mock(return_value=answer)
        exit_code, connections = _ping()
    assert exit_code == 1
    assert connections["confluence"][0] == "OK"
    status, details = connections["azure_devops"]
    assert status == "FAILED"
    assert message in details


def test_a_wrong_setting_does_not_hide_the_other_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_azure_devops(monkeypatch)
    monkeypatch.delenv("CONFLUENCE_API_TOKEN")
    with respx.mock as router:
        router.get(REPOSITORIES).mock(return_value=ONE_REPOSITORY)
        exit_code, connections = _ping()
    assert exit_code == 1
    assert connections["azure_devops"][0] == "OK"
    assert connections["confluence"][0] == "FAILED"
    assert "CONFLUENCE_API_TOKEN" in connections["confluence"][1]


def test_a_connection_without_an_address_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    with respx.mock as router:
        router.get(CLOUD_USER).mock(return_value=ADA)
        exit_code, connections = _ping()
    assert exit_code == 0
    assert connections["azure_devops"] == ("NOT_SET", "AZURE_DEVOPS_ORG_URL has no value")

    monkeypatch.setenv("CONFLUENCE_BASE_URL", " ")
    nothing = runner.invoke(app, ["ping", "--format", "json"])
    assert nothing.exit_code == 2
    error = json.loads(nothing.stdout)["error"]
    assert "CONFLUENCE_BASE_URL" in error
    assert "AZURE_DEVOPS_ORG_URL" in error
