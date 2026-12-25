"""Unit tests for ConfluenceSource."""

import sys
from contextlib import nullcontext
from pathlib import Path, PurePosixPath

import httpx
import pytest
import respx
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.api_client import ConfluenceApiClient
from docvendor.adapters.sources.confluence.cme_exporter import CmeExporter
from docvendor.adapters.sources.confluence.settings import AuthType, ConfluenceSettings
from docvendor.adapters.sources.confluence.source import ConfluenceSource
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    SourceKind,
    StagedDocument,
)
from tests.fakes import make_remote

BASE = "https://company.atlassian.net"
FAKE_CME = Path(__file__).with_name("fake_cme.py")


def _make_source(
    tmp_path: Path,
    auth_type: AuthType = "cloud",
    *,
    base_url: str = BASE,
    exporter: CmeExporter | None = None,
    conversion_details: bool = False,
) -> tuple[ConfluenceSource, httpx.Client]:
    settings = ConfluenceSettings(
        base_url=base_url,
        auth_type=auth_type,
        username="bot@example.com" if auth_type == "cloud" else None,
        api_token=SecretStr("tok") if auth_type == "cloud" else None,
        pat=SecretStr("pat") if auth_type == "datacenter" else None,
    )
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    client = httpx.Client(base_url=settings.base_url)
    source = ConfluenceSource(
        settings,
        ConfluenceApiClient(client, settings.auth_type),
        exporter or CmeExporter([sys.executable, str(FAKE_CME)], cfg),
        conversion_details=conversion_details,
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


def test_fetch_remote_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CME_PAGE_VERSION", "5")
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


@pytest.mark.parametrize("version", ["4", "5", "6", "null"])
def test_an_old_text_of_a_page_is_not_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """Just after an edit, a cache of Confluence can still give cme the old page."""
    monkeypatch.setenv("FAKE_CME_PAGE_VERSION", version)
    source, client = _make_source(tmp_path)
    entry = DocumentEntry(
        SourceKind.CONFLUENCE,
        f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
        PurePosixPath("docs/a.md"),
    )
    expected = (
        pytest.raises(ExportError, match="cme read version 4 of the page, but version 5 exists")
        if version == "4"
        else nullcontext()
    )
    with client, respx.mock(base_url=BASE, assert_all_called=version != "4") as mock, expected:
        mock.get("/wiki/api/v2/pages/123").respond(403)
        source.export(
            entry, make_remote("123", revision="5"), tmp_path, PurePosixPath("assets/123")
        )


@pytest.mark.parametrize("conversion_details", [False, True])
def test_a_sync_reports_images_that_were_not_saved(
    tmp_path: Path, conversion_details: bool
) -> None:
    """`fetch` finds them itself: its report names every image that is not saved."""
    exporter = _StubExporter([], tmp_path)
    address = f"{BASE}/wiki/download/attachments/123/a.png"
    exporter.markdown = (
        f"![A]({address}?token=secret) ![A]({address}?token=secret) ![B]({address}2)\n"
        f"![Local](assets/123/1.png) ![Other](https://example.com/b.png) `![Code]({address})`\n"
    )
    source, client = _make_source(
        tmp_path, exporter=exporter, conversion_details=conversion_details
    )
    entry = DocumentEntry(
        SourceKind.CONFLUENCE,
        f"{BASE}/wiki/spaces/A/pages/123/T",
        PurePosixPath("docs/a.md"),
    )
    with client, respx.mock(base_url=BASE, assert_all_called=False) as mock:
        mock.get("/wiki/api/v2/pages/123").respond(json={"body": {"storage": {"value": ""}}})
        mock.get(url__regex=r"/123/(attachments|footer-comments|inline-comments)").respond(
            json={"results": []}
        )
        staged = source.export(entry, make_remote("123"), tmp_path, PurePosixPath("assets/123"))
    text = f"Images that are not saved and still point to Confluence: 2, for example `{address}`"
    assert staged.findings == (() if conversion_details else (Finding(FindingKind.CHECK, text),))


def test_validate_datacenter_context_path(tmp_path: Path) -> None:
    dc_base = "https://intranet.corp/confluence"
    src, client = _make_source(tmp_path, "datacenter", base_url=dc_base)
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


def test_an_error_does_not_show_the_password_in_the_base_url(tmp_path: Path) -> None:
    src, client = _make_source(
        tmp_path, "datacenter", base_url="https://me:secret@intranet.corp/confluence"
    )
    entry = DocumentEntry(
        SourceKind.CONFLUENCE, "https://other.corp/display/ENG/Hello", PurePosixPath("docs/a.md")
    )
    with client, pytest.raises(ConfigurationError, match=r"\(https://intranet\.corp\)") as error:
        src.validate(entry)
    assert "secret" not in str(error.value)


class _StubExporter(CmeExporter):
    """Writes fixed Markdown instead of running cme."""

    markdown = (
        "[Page](https://company.atlassian.net/wiki/spaces/A/pages/1) "
        "[Jira](https://company.atlassian.net/browse/P-1)\n"
    )

    def export(
        self, url: str, page_id: str, staging_dir: Path, assets_prefix: PurePosixPath
    ) -> StagedDocument:
        markdown_file = staging_dir / "123.md"
        markdown_file.write_text(self.markdown, encoding="utf-8", newline="\n")
        return StagedDocument(markdown_file)


@pytest.mark.parametrize("conversion_details", [False, True])
def test_cloud_export_checks_the_stored_page_and_fetch_checks_more(
    tmp_path: Path, conversion_details: bool
) -> None:
    source, client = _make_source(
        tmp_path,
        base_url=f"{BASE}/wiki",
        exporter=_StubExporter([], tmp_path),
        conversion_details=conversion_details,
    )
    entry = DocumentEntry(
        SourceKind.CONFLUENCE,
        "https://company.atlassian.net/wiki/spaces/A/pages/123/T",
        PurePosixPath("source.md"),
    )
    page = "/wiki/api/v2/pages/123"
    with client, respx.mock(base_url=BASE, assert_all_called=conversion_details) as mock:
        stored = '<p>T</p><ac:structured-macro ac:name="roadmap"/>'
        mock.get(page).respond(json={"body": {"storage": {"value": stored}}})
        mock.get(url__regex=rf"{page}/(attachments|footer-comments|inline-comments)").respond(
            json={"results": []}
        )
        staged = source.export(
            entry, make_remote("123"), tmp_path, PurePosixPath("attachments/123")
        )
        assert mock.calls.call_count == (4 if conversion_details else 1)
    link = "https://company.atlassian.net/wiki/spaces/A/pages/1"
    macro = Finding(FindingKind.CHECK, "Macro `roadmap`: 1")
    kept_link = Finding(FindingKind.CHECK, f"Link still points to Confluence: `{link}`")
    assert staged.findings == ((macro, kept_link) if conversion_details else (macro,))


def test_links_without_a_host_get_the_host_of_confluence(tmp_path: Path) -> None:
    """Confluence Data Center writes "/confluence/spaces/..." when its address has a path."""
    page = "/confluence/spaces/A/pages/1/B+(C)"
    kept = (
        "[Asset](assets/123/1.png) [Other host](//example.com/x) [Top](#top) `[Code](/x)`\n"
        "```\n[Code](/x)\n```\n"
    )
    exporter = _StubExporter([], tmp_path)
    exporter.markdown = f'[Page]({page}#part "Title") ![Icon](/confluence/i.png)\n{kept}'
    base = "https://intranet.corp/confluence"
    source, client = _make_source(
        tmp_path,
        "datacenter",
        base_url="https://me:secret@intranet.corp/confluence",  # it must not reach the file
        exporter=exporter,
        conversion_details=True,
    )
    entry = DocumentEntry(
        SourceKind.CONFLUENCE, f"{base}/pages/viewpage.action?pageId=123", PurePosixPath("a.md")
    )
    with client, respx.mock(base_url=base) as mock:
        mock.get(url__startswith=f"{base}/rest/api/content/123").respond(
            json={"body": {"storage": {"value": ""}}, "results": []}
        )
        staged = source.export(entry, make_remote("123"), tmp_path, PurePosixPath("assets/123"))
    assert staged.markdown_file.read_text(encoding="utf-8") == (
        f'[Page](https://intranet.corp{page}#part "Title") '
        f"![Icon](https://intranet.corp/confluence/i.png)\n{kept}"
    )
    link = f"Link still points to Confluence: `https://intranet.corp{page}#part`"
    assert Finding(FindingKind.CHECK, link) in staged.findings


def test_an_export_reports_a_check_that_failed(tmp_path: Path) -> None:
    source, client = _make_source(tmp_path, exporter=_StubExporter([], tmp_path))
    entry = DocumentEntry(
        SourceKind.CONFLUENCE,
        "https://company.atlassian.net/wiki/spaces/A/pages/123/T",
        PurePosixPath("docs/a.md"),
    )
    with client, respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").respond(403)
        staged = source.export(entry, make_remote("123"), tmp_path, PurePosixPath("assets/123"))
    (finding,) = staged.findings
    assert finding.text.startswith("Not checked: macros, merged cells and lost words (HTTP 403")
