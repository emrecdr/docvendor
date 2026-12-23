"""Unit tests for AzureDevOpsSource and its factory."""

import logging
import sys
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

import httpx
import pytest
import respx

from docvendor.adapters.sources.azure_devops.api_client import AzureDevOpsApiClient
from docvendor.adapters.sources.azure_devops.settings import AzureDevOpsSettings
from docvendor.adapters.sources.azure_devops.source import (
    AzureDevOpsSource,
    create_azure_devops_source,
)
from docvendor.application import progress
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import DocumentEntry, Manifest, SourceKind

FAKE_AZ = Path(__file__).with_name("fake_az.py")
URL = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md&version=GBmain"
ENDPOINT = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/items"
BLOB_ENDPOINT = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/blobs/sha-1"


def test_validate_org_url_matching_and_mismatch() -> None:
    entry = DocumentEntry(SourceKind.AZURE_DEVOPS, URL, PurePosixPath("docs/guide.md"))
    with httpx.Client() as client:
        unscoped = AzureDevOpsSource(
            AzureDevOpsSettings(auth_type="az_cli"), AzureDevOpsApiClient(client)
        )
        unscoped.validate(entry)

        matching = AzureDevOpsSource(
            AzureDevOpsSettings(auth_type="az_cli", org_url="https://dev.azure.com/MYORG"),
            AzureDevOpsApiClient(client),
        )
        matching.validate(entry)

        other = AzureDevOpsSource(
            AzureDevOpsSettings(auth_type="az_cli", org_url="https://dev.azure.com/otherorg"),
            AzureDevOpsApiClient(client),
        )
        with pytest.raises(ConfigurationError, match="AZURE_DEVOPS_ORG_URL"):
            other.validate(entry)


def test_fetch_remote_and_export(tmp_path: Path) -> None:
    entry = DocumentEntry(SourceKind.AZURE_DEVOPS, URL, PurePosixPath("docs/guide.md"))
    staging = tmp_path / "staging"
    staging.mkdir()

    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            return_value=httpx.Response(200, json={"objectId": "sha-1", "path": "/docs/guide.md"})
        )
        blob_route = mock.get(BLOB_ENDPOINT).mock(
            return_value=httpx.Response(200, content=b"# Hello from Azure DevOps\n")
        )
        with httpx.Client() as client:
            src = AzureDevOpsSource(
                AzureDevOpsSettings(auth_type="az_cli"), AzureDevOpsApiClient(client)
            )
            remote = src.fetch_remote(entry)
            staged = src.export(entry, remote, staging, PurePosixPath("assets/id"))

    assert blob_route.call_count == 1
    assert remote.revision == "sha-1"
    assert remote.content_addressed is True
    assert staged.markdown_file == staging / "document.md"
    assert staged.markdown_file.read_bytes() == b"# Hello from Azure DevOps\n"
    assert staged.assets_dir is None
    assert (remote.title, staged.title) == ("guide.md", "Hello from Azure DevOps")


def test_export_raises_export_error_if_staging_fails(tmp_path: Path) -> None:
    entry = DocumentEntry(SourceKind.AZURE_DEVOPS, URL, PurePosixPath("docs/guide.md"))
    missing_dir = tmp_path / "does-not-exist"
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            return_value=httpx.Response(200, json={"objectId": "sha-1", "path": "/docs/guide.md"})
        )
        mock.get(BLOB_ENDPOINT).mock(return_value=httpx.Response(200, content=b"# Hello\n"))
        with httpx.Client() as client:
            src = AzureDevOpsSource(
                AzureDevOpsSettings(auth_type="az_cli"), AzureDevOpsApiClient(client)
            )
            remote = src.fetch_remote(entry)
            with pytest.raises(ExportError, match="cannot stage"):
                src.export(entry, remote, missing_dir, PurePosixPath("assets/id"))


def test_create_azure_devops_source_az_cli_and_pat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=progress.logger.name)
    monkeypatch.chdir(tmp_path)
    for key in ("AZURE_DEVOPS_AUTH_TYPE", "AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT"):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(
        "docvendor.adapters.sources.azure_devops.source.resolve_az_command",
        lambda: [sys.executable, str(FAKE_AZ)],
    )
    manifest = Manifest(entries=(), attachments_dir=PurePosixPath("assets"))
    with ExitStack() as stack:
        src = create_azure_devops_source(stack, manifest)
        assert isinstance(src, AzureDevOpsSource)
    assert caplog.messages == ["Getting a token from the Azure CLI"]  # az can need many seconds

    def _should_not_run() -> list[str]:
        raise AssertionError("az CLI should not be called when PAT is configured")

    monkeypatch.setattr(
        "docvendor.adapters.sources.azure_devops.source.resolve_az_command",
        _should_not_run,
    )
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "ci-pat")
    with ExitStack() as stack:
        src_pat = create_azure_devops_source(stack, manifest)
        assert isinstance(src_pat, AzureDevOpsSource)


def test_validate_allows_custom_server_only_when_org_url_matches() -> None:
    onprem_url = "https://ado.corp:8443/tfs/DefaultCollection/MyProj/_git/Repo?path=/a.md"
    entry = DocumentEntry(SourceKind.AZURE_DEVOPS, onprem_url, PurePosixPath("docs/a.md"))
    with httpx.Client() as client:
        unscoped = AzureDevOpsSource(
            AzureDevOpsSettings(auth_type="az_cli"), AzureDevOpsApiClient(client)
        )
        with pytest.raises(ConfigurationError, match="Untrusted Azure DevOps host"):
            unscoped.validate(entry)

        scoped = AzureDevOpsSource(
            AzureDevOpsSettings(
                auth_type="az_cli", org_url="https://ado.corp:8443/tfs/DefaultCollection"
            ),
            AzureDevOpsApiClient(client),
        )
        scoped.validate(entry)

        encoded_url = "https://ado.corp/tfs/My%20Collection/My%20Proj/_git/Repo?path=/a.md"
        encoded_entry = DocumentEntry(
            SourceKind.AZURE_DEVOPS, encoded_url, PurePosixPath("docs/enc.md")
        )
        for configured_org in (
            "https://ado.corp/tfs/My%20Collection",
            "https://ado.corp/tfs/My Collection",
        ):
            enc_src = AzureDevOpsSource(
                AzureDevOpsSettings(auth_type="az_cli", org_url=configured_org),
                AzureDevOpsApiClient(client),
            )
            enc_src.validate(encoded_entry)
