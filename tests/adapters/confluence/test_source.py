"""Unit tests for ConfluenceSource."""

import sys
from pathlib import Path, PurePosixPath

import httpx
import pytest
import respx
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.api_client import ConfluenceApiClient
from docvendor.adapters.sources.confluence.cme_exporter import CmeExporter
from docvendor.adapters.sources.confluence.settings import AuthType, ConfluenceSettings
from docvendor.adapters.sources.confluence.source import ConfluenceSource
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, SourceKind

BASE = "https://company.atlassian.net"
FAKE_CME = Path(__file__).with_name("fake_cme.py")


def _make_source(
    tmp_path: Path, auth_type: AuthType = "cloud"
) -> tuple[ConfluenceSource, httpx.Client]:
    settings = ConfluenceSettings(
        base_url=BASE,
        auth_type=auth_type,
        username="bot@example.com" if auth_type == "cloud" else None,
        api_token=SecretStr("tok") if auth_type == "cloud" else None,
        pat=SecretStr("pat") if auth_type == "datacenter" else None,
    )
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    client = httpx.Client(base_url=BASE)
    source = ConfluenceSource(
        settings,
        ConfluenceApiClient(client, settings.auth_type),
        CmeExporter([sys.executable, str(FAKE_CME)], cfg),
    )
    return source, client


def test_validate_cloud_and_datacenter(tmp_path: Path) -> None:
    cloud_src, cloud_client = _make_source(tmp_path, "cloud")
    try:
        cloud_src.validate(
            DocumentEntry(
                SourceKind.CONFLUENCE,
                f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
                PurePosixPath("docs/a.md"),
            )
        )
        with pytest.raises(ConfigurationError, match="CONFLUENCE_BASE_URL origin"):
            cloud_src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    "https://other.atlassian.net/wiki/spaces/ENG/pages/123/Hello",
                    PurePosixPath("docs/a.md"),
                )
            )
        with pytest.raises(ConfigurationError, match="CONFLUENCE_BASE_URL origin"):
            cloud_src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    "http://company.atlassian.net/wiki/spaces/ENG/pages/123/Hello",
                    PurePosixPath("docs/a.md"),
                )
            )
        with pytest.raises(ConfigurationError, match="CONFLUENCE_BASE_URL origin"):
            cloud_src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    "https://company.atlassian.net:8443/wiki/spaces/ENG/pages/123/Hello",
                    PurePosixPath("docs/a.md"),
                )
            )
        with pytest.raises(ConfigurationError, match=r"/display/"):
            cloud_src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    f"{BASE}/display/ENG/Hello",
                    PurePosixPath("docs/a.md"),
                )
            )
        with pytest.raises(ConfigurationError, match="Unsupported Confluence page URL"):
            cloud_src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    f"{BASE}/wiki/spaces/ENG/overview",
                    PurePosixPath("docs/a.md"),
                )
            )
    finally:
        cloud_client.close()

    dc_src, dc_client = _make_source(tmp_path, "datacenter")
    try:
        dc_src.validate(
            DocumentEntry(
                SourceKind.CONFLUENCE,
                f"{BASE}/display/ENG/Hello",
                PurePosixPath("docs/a.md"),
            )
        )
    finally:
        dc_client.close()


def test_fetch_remote_and_export(tmp_path: Path) -> None:
    src, client = _make_source(tmp_path, "cloud")
    entry = DocumentEntry(
        SourceKind.CONFLUENCE,
        f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
        PurePosixPath("docs/a.md"),
    )
    staging = tmp_path / "staging"
    staging.mkdir()

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "123",
                    "title": "Hello",
                    "version": {"number": 5, "createdAt": "2026-12-10T14:00:00Z"},
                },
            )
        )
        try:
            remote = src.fetch_remote(entry)
            staged = src.export(entry, remote, staging, PurePosixPath("assets/123"))
        finally:
            client.close()

    assert remote.document_id == "123"
    assert staged.markdown_file == staging / "123.md"


def test_validate_datacenter_context_path(tmp_path: Path) -> None:
    dc_base = "https://intranet.corp/confluence"
    settings = ConfluenceSettings(
        base_url=dc_base,
        auth_type="datacenter",
        pat=SecretStr("pat"),
    )
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    client = httpx.Client(base_url=dc_base)
    src = ConfluenceSource(
        settings,
        ConfluenceApiClient(client, "datacenter"),
        CmeExporter([sys.executable, str(FAKE_CME)], cfg),
    )
    try:
        src.validate(
            DocumentEntry(
                SourceKind.CONFLUENCE,
                f"{dc_base}/display/ENG/Hello",
                PurePosixPath("docs/a.md"),
            )
        )
        with pytest.raises(ConfigurationError, match="base path"):
            src.validate(
                DocumentEntry(
                    SourceKind.CONFLUENCE,
                    "https://intranet.corp/otherapp/display/ENG/Hello",
                    PurePosixPath("docs/a.md"),
                )
            )
    finally:
        client.close()
