"""End-to-end tests for `run_fetch`, from the options to the files on disk."""

import json
import logging
import re
import time
from collections.abc import Callable, Generator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from docvendor.adapters.sources.confluence.cme_exporter import resolve_cme_command
from docvendor.adapters.sources.confluence.source import ConfluenceSource
from docvendor.application import progress
from docvendor.bootstrap import (
    FetchOptions,
    StatusOptions,
    default_fetch_folder,
    run_fetch,
    run_status,
)
from docvendor.cli import app
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, OriginStatus, RemoteDocument, SyncStatus
from tests.confluence_server import TITLE, ConfluenceServer
from tests.office_files import (
    make_docx,
    make_pptx,
    make_xlsx,
    paragraph,
    picture,
    relationships,
    sheet_xml,
)

ORG = "https://dev.azure.com/myorg"
REPO_API = f"{ORG}/proj/_apis/git/repositories/repo"
URL = f"{ORG}/proj/_git/repo?path=/docs/guide.md&version=GBmain"
OTHER_URL = f"{ORG}/proj/_git/repo?path=/docs/other.md&version=GBmain"
SHAREPOINT_URL = "https://contoso.sharepoint.com/sites/home/Release%20guideline.docx"


class FakeRepo:
    """Azure DevOps answers for one file; tests change `revision`, `more` or `blob_status`."""

    def __init__(self, router: respx.MockRouter) -> None:
        self.router = router
        self.revision = "sha-1"
        self.more = ""
        self.blob_status = 200
        router.get(f"{REPO_API}/items").mock(side_effect=self._item)
        router.get(url__startswith=f"{REPO_API}/blobs/").mock(side_effect=self._blob)

    def _item(self, request: httpx.Request) -> httpx.Response:
        if not request.url.params["path"].endswith(".md"):
            return httpx.Response(404)
        return httpx.Response(
            200, json={"objectId": self.revision, "path": request.url.params["path"]}
        )

    def _blob(self, request: httpx.Request) -> httpx.Response:
        revision = request.url.path.rpartition("/")[2]
        content = f"# Guide {revision}\n\n![Flow](img/flow.png)\n{self.more}"
        return httpx.Response(self.blob_status, content=content.encode())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[FakeRepo]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")
    with respx.mock(assert_all_called=False) as router:
        yield FakeRepo(router)


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / ".local/migration/MIG-001"


def _files(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_fetch_writes_the_result(repo: FakeRepo, out: Path) -> None:
    report = run_fetch(FetchOptions(URL, out))

    assert report.result.status is SyncStatus.CREATED
    assert report.output_dir == out
    assert sorted(path.name for path in out.iterdir()) == [
        "conversion-report.md",
        "provenance.json",
        "source.md",
    ]
    assert (out / "source.md").read_bytes() == b"# Guide sha-1\n\n![Flow](img/flow.png)\n"
    provenance = json.loads((out / "provenance.json").read_bytes())
    assert (provenance["url"], provenance["revision"]) == (URL, "sha-1")
    assert (provenance["file"], provenance["title"]) == ("source.md", "Guide sha-1")
    assert provenance["tools"]["docvendor"]
    assert "img/flow.png" in report.result.findings[0].text
    assert report.result.message == f"1 point(s) to check, see {out / 'conversion-report.md'}"
    assert "- [ ] Image is not saved: `img/flow.png`" in (out / "conversion-report.md").read_text(
        encoding="utf-8"
    )


def test_the_report_has_the_warnings_of_the_cleanup(
    repo: FakeRepo, out: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo.more = "\n### Ste\U000e0041ps\n"
    report = run_fetch(FetchOptions(URL, out))

    removed, skipped, image = [finding.text for finding in report.result.findings]
    assert removed.startswith("Removed 1 invisible tag character(s) from source.md")
    assert skipped.endswith("heading level skipped (H1 -> H3: Steps)")
    assert image == "Image is not saved: `img/flow.png`"
    assert report.result.message.startswith("3 point(s) to check")
    text = (out / "conversion-report.md").read_text(encoding="utf-8")
    assert f"- [ ] {removed}\n- [ ] {skipped}\n- [ ] {image}\n" in text
    assert {removed, skipped} <= set(caplog.messages)


def test_unchanged_document_is_skipped_and_hand_edits_stay(repo: FakeRepo, out: Path) -> None:
    run_fetch(FetchOptions(URL, out))
    (out / "source.md").write_text("edited by hand", encoding="utf-8")
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    before = _files(out)

    assert run_fetch(FetchOptions(URL, out)).result.status is SyncStatus.SKIPPED
    assert _files(out) == before

    forced = run_fetch(FetchOptions(URL, out, force=True))
    assert forced.result.status is SyncStatus.UPDATED
    assert (out / "source.md").read_bytes().startswith(b"# Guide sha-1")
    assert (out / "notes.txt").read_bytes() == b"mine"


@pytest.mark.parametrize(
    ("damage", "revision", "message"),
    [
        ([], "sha-2", r"sha-1 -> sha-2"),
        (["conversion-report.md"], "sha-1", r"conversion-report\.md"),
        (["source.md"], "sha-1", r"source\.md"),
        (["provenance.json"], "sha-1", r"provenance\.json"),
    ],
    ids=["changed", "no-report", "no-source", "no-provenance"],
)
def test_nothing_is_replaced_without_force(
    repo: FakeRepo, out: Path, damage: list[str], revision: str, message: str
) -> None:
    run_fetch(FetchOptions(URL, out))
    for name in damage:
        (out / name).unlink()
    stale = out / "attachments/old/stale.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    repo.revision = revision
    before = _files(out)

    with pytest.raises(ConfigurationError, match=message):
        run_fetch(FetchOptions(URL, out))
    assert _files(out) == before

    forced = run_fetch(FetchOptions(URL, out, force=True))
    assert forced.result.status is SyncStatus.UPDATED
    assert sorted(_files(out)) == [
        "conversion-report.md",
        "notes.txt",
        "provenance.json",
        "source.md",
    ]
    assert json.loads((out / "provenance.json").read_bytes())["revision"] == revision


@pytest.mark.parametrize("force", [False, True])
def test_another_document_always_stops(repo: FakeRepo, out: Path, force: bool) -> None:
    run_fetch(FetchOptions(URL, out))
    before = _files(out)
    with pytest.raises(ConfigurationError) as stopped:
        run_fetch(FetchOptions(OTHER_URL, out, force=force))
    assert URL in str(stopped.value)
    assert _files(out) == before


def test_same_document_under_another_url(repo: FakeRepo, out: Path) -> None:
    run_fetch(FetchOptions(URL, out))
    spelling = URL.replace("/docs/guide.md", "%2Fdocs%2Fguide.md")
    assert run_fetch(FetchOptions(spelling, out)).result.status is SyncStatus.SKIPPED

    run_fetch(FetchOptions(spelling, out, force=True))
    assert json.loads((out / "provenance.json").read_bytes())["url"] == URL


def test_a_failed_fetch_keeps_the_old_result(repo: FakeRepo, out: Path) -> None:
    run_fetch(FetchOptions(URL, out))
    before = _files(out)
    repo.blob_status = 403
    report = run_fetch(FetchOptions(URL, out, force=True))
    assert report.result.status is SyncStatus.FAILED
    assert "403" in report.result.message
    assert _files(out) == before


def test_a_blocked_file_keeps_the_old_result(
    repo: FakeRepo, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_fetch(FetchOptions(URL, out))
    before = _files(out)
    real_replace = Path.replace

    def _source_is_open(self: Path, target: Path) -> Path:
        if self == out / "source.md":
            raise PermissionError("file is open")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _source_is_open)
    monkeypatch.setattr("docvendor.adapters.filesystem._LOCK_WAITS_SECONDS", ())
    report = run_fetch(FetchOptions(URL, out, force=True))
    assert report.result.status is SyncStatus.FAILED
    assert "file is open" in report.result.message
    assert _files(out) == before


def test_a_broken_symlink_is_not_replaced_without_force(
    repo: FakeRepo, out: Path, make_symlink: Callable[[Path, Path], None]
) -> None:
    out.mkdir(parents=True)
    make_symlink(out / "source.md", out / "missing.md")
    with pytest.raises(ConfigurationError, match=r"source\.md"):
        run_fetch(FetchOptions(URL, out))
    assert (out / "source.md").is_symlink()


def test_status_reads_the_record_of_a_fetch(repo: FakeRepo, out: Path) -> None:
    def _status() -> OriginStatus:
        (result,) = run_status(StatusOptions((out.parent,))).results
        return result.status

    run_fetch(FetchOptions(URL, out))
    assert _status() is OriginStatus.UNCHANGED
    repo.revision = "sha-2"
    assert _status() is OriginStatus.CHANGED
    repo.router.get(f"{REPO_API}/items").mock(return_value=httpx.Response(404))
    assert _status() is OriginStatus.NOT_FOUND


def test_a_document_that_cannot_be_checked_fails(repo: FakeRepo, out: Path) -> None:
    run_fetch(FetchOptions(URL, out))
    repo.router.get(f"{REPO_API}/items").mock(return_value=httpx.Response(404))
    assert run_fetch(FetchOptions(URL, out)).result.status is SyncStatus.FAILED


@pytest.mark.parametrize(
    ("target", "source_url", "message"),
    [
        (URL.replace("/myorg/", "/other/"), None, "AZURE_DEVOPS_ORG_URL"),
        (URL, SHAREPOINT_URL, "--source-url"),
        (SHAREPOINT_URL, None, "--source-url"),
        (f"{ORG}/proj/_wiki/wikis/proj.wiki/1/Home", None, "/_git/"),
        ("https://[broken", None, "Invalid URL"),
        (URL.replace("https://", "https://me:hunter2@"), None, "user name or password"),
        ("https://me:hunter2@[broken", None, "Invalid URL"),
        ("https://me:hunter2\uff20x@example.com/x", None, "Invalid URL"),
        ("https://example.com/pages/1?os_password=hunter2", None, "os_password"),
        ("missing.docx", SHAREPOINT_URL, "not found"),
        ("table.xls", SHAREPOINT_URL, r"'\.xls' files; use \.docx, \.pdf, \.pptx, \.xlsx"),
        ("guide.docx", None, "--source-url"),
        ("guide.docx", "contoso/guide.docx", "--source-url"),
        ("guide.docx", "https://me:hunter2@contoso.com/guide.docx", "--source-url"),
        ("guide.docx", f"{SHAREPOINT_URL}?web=1&TempAuth=hunter2", "tempauth"),
        ("guide.docx", f"{SHAREPOINT_URL}?sig=hunter2", "sig"),
        ("guide.docx", f"{SHAREPOINT_URL}?guestaccesstoken=hunter2", "guestaccesstoken"),
        ("guide.docx", f"{SHAREPOINT_URL}?X-Amz-Signature=hunter2", "x-amz-signature"),
        ("guide.docx", f"{SHAREPOINT_URL}#access_token=hunter2", "access_token"),
        ("guide.docx", f"{SHAREPOINT_URL}?pwd=hunter2", "pwd"),
    ],
)
def test_fetch_refuses_bad_input(
    repo: FakeRepo, out: Path, target: str, source_url: str | None, message: str
) -> None:
    for name in ("guide.docx", "table.xls"):
        Path(name).write_bytes(b"file")
    with pytest.raises(ConfigurationError, match=message) as refused:
        run_fetch(FetchOptions(target, out, source_url=source_url))
    assert "hunter2" not in str(refused.value)
    assert not repo.router.calls
    assert not out.exists()


def test_a_name_that_is_too_long_is_a_user_error(repo: FakeRepo, out: Path) -> None:
    name = "x" * 5000
    with pytest.raises(ConfigurationError, match="File not found"):
        run_fetch(FetchOptions(f"{name}.docx", out, source_url=SHAREPOINT_URL))
    with pytest.raises(ConfigurationError, match="Cannot"):
        run_fetch(FetchOptions(URL, out / name))


def test_fetch_needs_the_organization_and_a_folder(
    repo: FakeRepo, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out.parent.mkdir(parents=True)
    out.write_text("a file", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="not a folder"):
        run_fetch(FetchOptions(URL, out))

    monkeypatch.delenv("AZURE_DEVOPS_ORG_URL")
    with pytest.raises(ConfigurationError, match="AZURE_DEVOPS_ORG_URL"):
        run_fetch(FetchOptions(URL, out.with_name("new")))
    assert not repo.router.calls


def test_fetch_file(repo: FakeRepo, out: Path) -> None:
    file = Path("Release guideline.docx")
    links = relationships({"one-image": "file://server/flow.png"})
    body = paragraph("Hello") + picture('r:link="one-image"')
    file.write_bytes(make_docx(body, {"word/_rels/document.xml.rels": links}))
    options = FetchOptions(str(file), out, source_url=f"{SHAREPOINT_URL}#token-refresh")
    report = run_fetch(options)

    assert report.result.status is SyncStatus.CREATED
    assert (out / "source.md").read_bytes() == b"Hello\n"
    assert "Images that are not saved" in (out / "conversion-report.md").read_text("utf-8")
    provenance = json.loads((out / "provenance.json").read_bytes())
    assert provenance["url"] == options.source_url
    assert (provenance["source"], provenance["input_file"]) == ("local", file.name)
    assert provenance["document_id"] == "release-guideline-docx"
    assert sorted(provenance["tools"]) == ["docvendor", "markitdown"]
    assert not repo.router.calls

    assert run_fetch(options).result.status is SyncStatus.SKIPPED
    with pytest.raises(ConfigurationError, match="another document"):
        run_fetch(replace(options, source_url=f"{SHAREPOINT_URL}?web=1", force=True))
    file.write_bytes(make_docx(paragraph("Changed")))
    with pytest.raises(ConfigurationError, match="changed at source"):
        run_fetch(options)
    assert run_fetch(replace(options, force=True)).result.status is SyncStatus.UPDATED
    assert (out / "source.md").read_bytes() == b"Changed\n"

    file.write_bytes(b"damaged")
    assert run_fetch(replace(options, force=True)).result.status is SyncStatus.FAILED
    assert (out / "source.md").read_bytes() == b"Changed\n"


def test_fetch_file_saves_the_images(repo: FakeRepo, out: Path) -> None:
    Path("Deck.PPTX").write_bytes(make_pptx())
    report = run_fetch(FetchOptions("Deck.PPTX", out, source_url=SHAREPOINT_URL))
    assert report.result.status is SyncStatus.CREATED
    saved = sorted(name for name in _files(out) if name.startswith("attachments/"))
    assert saved == ["attachments/deck-pptx/image-1.png", "attachments/deck-pptx/image-2.png"]
    assert "Image is not saved" not in (out / "conversion-report.md").read_text("utf-8")


def test_fetch_excel_file(repo: FakeRepo, out: Path) -> None:
    file = Path("Server_list (2026).xlsx")
    cells: dict[str, str | float] = {"A1": "Name", "B1": "Cost", "A2": "app|01", "B2": 1200}
    file.write_bytes(make_xlsx({"Old data": sheet_xml(cells)}, states={"Old data": "hidden"}))
    options = FetchOptions(str(file), out, source_url=SHAREPOINT_URL)
    report = run_fetch(options)

    assert report.result.status is SyncStatus.CREATED, report.result.message
    assert (out / "source.md").read_text(encoding="utf-8") == (
        "# Server_list (2026)\n\n## Old data\n\n"
        "| Name | Cost |\n| --- | --- |\n| app\\|01 | 1200 |\n"
    )
    assert [finding.text for finding in report.result.findings] == [
        "Hidden sheets are included: `Old data`"
    ]
    provenance = json.loads((out / "provenance.json").read_bytes())
    assert provenance["title"] == "Server_list (2026)"
    assert provenance["document_id"] == "server-list-2026-xlsx"
    assert sorted(provenance["tools"]) == ["docvendor", "lxml"]
    assert run_fetch(options).result.status is SyncStatus.SKIPPED


@pytest.fixture
def confluence_env(
    confluence: ConfluenceServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ConfluenceServer:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONFLUENCE_BASE_URL", confluence.url)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "pat")
    return confluence


def test_fetch_confluence_reports_every_loss(confluence_env: ConfluenceServer, out: Path) -> None:
    report = run_fetch(FetchOptions(confluence_env.page_url, out))

    assert report.result.status is SyncStatus.CREATED, report.result.message
    assert "Body text" in (out / "source.md").read_text(encoding="utf-8")
    assert (out / "attachments/123/501.png").read_bytes() == b"png"
    provenance = json.loads((out / "provenance.json").read_bytes())
    assert (provenance["source"], provenance["document_id"]) == ("confluence", "123")
    assert provenance["tools"].keys() == {"docvendor", "confluence-markdown-exporter"}
    assert sorted(finding.text for finding in report.result.findings) == [
        "Attachment is not linked in source.md and not saved: `unused.png`",
        "Attachment is not saved: `gone.png`",
        "Comments: at least 2. They are not copied.",
        "Image is not saved: `attachments/123/502.png`",
        "Macro `roadmap`: 1",
        "Words or numbers that are not in the Markdown file: 2, for example `caption`, `checklist`",
    ]

    assert run_fetch(FetchOptions(confluence_env.page_url, out)).result.status is SyncStatus.SKIPPED


@pytest.mark.parametrize(
    ("setting", "option", "reaches"),
    [(None, False, True), ("false", False, False), ("false", True, True)],
)
def test_the_certificates_of_the_computer_reach_cme(
    confluence_env: ConfluenceServer,
    out: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    setting: str | None,
    option: bool,
    reaches: bool,
) -> None:
    """cme has a connection of its own, so docvendor can work while cme refuses the server."""
    monkeypatch.delenv("DOCVENDOR_USE_SYSTEM_CA", raising=False)
    if setting is not None:
        monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", setting)
    used: list[bool] = []

    def _record(*, use_system_ca: bool) -> list[str]:
        used.append(use_system_ca)
        return resolve_cme_command(use_system_ca=use_system_ca)

    monkeypatch.setattr("docvendor.adapters.sources.confluence.source.resolve_cme_command", _record)
    report = run_fetch(FetchOptions(confluence_env.page_url, out, use_system_ca=option))
    assert report.result.status is SyncStatus.CREATED, report.result.message
    assert used == [reaches]


def test_fetch_shows_what_it_does(confluence_env: ConfluenceServer, out: Path) -> None:
    url = confluence_env.page_url

    def _steps(*options: str) -> list[str]:
        result = CliRunner().invoke(app, ["fetch", url, "--out", str(out), "--force", *options])
        assert result.exit_code == 0, result.output
        return [line for line in result.stderr.splitlines() if not line.startswith("WARNING")]

    assert _steps() == [
        "Starting the Confluence exporter",
        f"Checking {url}",
        f'Fetching "{TITLE}"',
        f'Reformatting "{TITLE}"',
        f'Saving "{TITLE}"',
    ]
    assert _steps("--quiet") == []
    assert _steps("--format", "json") == []


def test_a_slow_check_of_a_saved_document_shows_that_it_still_runs(
    confluence_env: ConfluenceServer,
    out: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    options = FetchOptions(confluence_env.page_url, out)
    run_fetch(options)
    fetch_remote = ConfluenceSource.fetch_remote

    def _slow(source: ConfluenceSource, entry: DocumentEntry) -> RemoteDocument:
        time.sleep(0.2)
        return fetch_remote(source, entry)

    monkeypatch.setattr(ConfluenceSource, "fetch_remote", _slow)
    monkeypatch.setattr(progress, "REPEAT_SECONDS", 0.01)
    caplog.set_level(logging.INFO, logger=progress.logger.name)
    assert run_fetch(options).result.status is SyncStatus.SKIPPED
    assert f"Checking {options.target} (still running, 0 s)" in caplog.messages


def test_a_check_that_fails_is_in_the_report(confluence_env: ConfluenceServer, out: Path) -> None:
    confluence_env.comments_status = 403
    report = run_fetch(FetchOptions(confluence_env.page_url, out))
    assert report.result.status is SyncStatus.CREATED, report.result.message
    texts = [finding.text for finding in report.result.findings]
    assert any(text.startswith("Not checked: comments (HTTP 403") for text in texts)
    assert "Macro `roadmap`: 1" in texts


@pytest.mark.parametrize("force", [False, True])
def test_the_same_page_id_on_another_server_is_another_document(
    confluence_env: ConfluenceServer, out: Path, force: bool
) -> None:
    run_fetch(FetchOptions(confluence_env.page_url, out))
    provenance = out / "provenance.json"
    text = provenance.read_text(encoding="utf-8")
    other = text.replace(confluence_env.url, "https://old.example.com")
    provenance.write_text(other, encoding="utf-8", newline="\n")
    before = _files(out)
    with pytest.raises(ConfigurationError, match=r"another document: https://old\.example\.com"):
        run_fetch(FetchOptions(confluence_env.page_url, out, force=force))
    assert _files(out) == before


def test_fetch_refuses_another_confluence_host(confluence_env: ConfluenceServer, out: Path) -> None:
    with pytest.raises(ConfigurationError, match="CONFLUENCE_BASE_URL"):
        run_fetch(FetchOptions("https://other.example.com/pages/viewpage.action?pageId=1", out))
    assert not out.exists()


@pytest.fixture
def app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "app data"
    monkeypatch.setattr("docvendor.bootstrap.app_data_folder", lambda: folder)
    return folder


@pytest.mark.parametrize(
    ("target", "name"),
    [
        (URL, "guide"),
        ("https://wiki.example.com/spaces/ENG/pages/123/Architecture+Overview%3A+2026", None),
        ("https://wiki.example.com/display/ENG/Architecture+Overview:+2026", None),
        ("https://wiki.example.com/pages/viewpage.action?pageId=123", "page-123"),
        ("https://wiki.example.com/spaces/ENG/pages/123", "page-123"),
        ("https://wiki.example.com/display/ENG/%E6%A6%82%E8%A6%81", "doc"),
        ("https://wiki.example.com/display/ENG/..%2F..%2Fetc", "..-..-etc"),
    ],
)
@pytest.mark.usefixtures("repo")
def test_the_default_folder_has_a_safe_name_from_the_address(
    app_data: Path, target: str, name: str | None
) -> None:
    folder = default_fetch_folder(target)
    assert folder.parent == app_data / "fetched"
    assert re.fullmatch(
        rf"{re.escape(name or 'Architecture-Overview-2026')}-[0-9a-f]{{10}}", folder.name
    )
    assert default_fetch_folder(target) == folder


@pytest.mark.usefixtures("repo")
def test_the_default_folder_differs_for_each_document(app_data: Path) -> None:
    page = "https://wiki.example.com/spaces/ENG/pages/123/Guide"
    folders = [
        default_fetch_folder(url)
        for url in (
            URL,
            URL.replace("GBmain", "GBold"),
            URL.replace("/docs/", "/other/"),
            page,
            page.replace("123", "124"),
            page.replace("wiki.", "other."),
        )
    ]
    assert len(set(folders)) == len(folders)
    assert default_fetch_folder(f"{page}?focusedCommentId=7") == default_fetch_folder(page)


@pytest.mark.usefixtures("app_data")
def test_the_default_folder_of_a_downloaded_file_has_its_name(tmp_path: Path) -> None:
    file = tmp_path / "Release guideline.docx"
    file.write_bytes(make_docx(paragraph("Text")))
    assert default_fetch_folder(str(file), SHAREPOINT_URL).name.startswith("Release-guideline-")


@pytest.mark.usefixtures("repo")
def test_a_renamed_page_keeps_its_default_folder(app_data: Path) -> None:
    """Otherwise a second copy would hide that the first one is out of date."""
    page = "https://wiki.example.com/spaces/ENG/pages/123"
    first = default_fetch_folder(f"{page}/Guide")
    first.mkdir(parents=True)
    for address in (f"{page}/User+Guide", page, "https://wiki.example.com/x.action?pageId=123"):
        assert default_fetch_folder(address) == first
    assert default_fetch_folder(f"{page}4/Guide") != first


def test_a_new_download_of_a_file_finds_the_earlier_result(app_data: Path, tmp_path: Path) -> None:
    """A browser changes the name of a second download."""
    first, second = tmp_path / "Guide.docx", tmp_path / "Guide (1).docx"
    first.write_bytes(make_docx(paragraph("Old text")))
    second.write_bytes(make_docx(paragraph("New text")))
    folder = default_fetch_folder(str(first), SHAREPOINT_URL)
    run_fetch(FetchOptions(str(first), folder, SHAREPOINT_URL))
    assert default_fetch_folder(str(second), SHAREPOINT_URL) == folder
    with pytest.raises(ConfigurationError, match="changed"):
        run_fetch(FetchOptions(str(second), folder, SHAREPOINT_URL))


@pytest.mark.usefixtures("repo")
def test_a_computer_without_a_home_folder_needs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", _no_home)
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigurationError, match="--out"):
        default_fetch_folder(URL)


@pytest.mark.parametrize("answer", ["y\n", "\n"])
def test_fetch_asks_for_the_default_folder(
    repo: FakeRepo, app_data: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr("docvendor.cli._can_ask", lambda: True)
    result = CliRunner().invoke(app, ["fetch", URL, "--format", "json"], input=answer)
    folder = default_fetch_folder(URL)
    assert result.exit_code == 0, result.output
    assert str(folder) in result.stderr
    assert "agree" not in result.stdout  # a program can read it as JSON
    # The test runner repeats the answer on stdout.
    output = json.loads(result.stdout[result.stdout.index("{") :])
    assert output["output_dir"] == folder.as_posix()  # the same form on Windows
    assert (folder / "source.md").is_file()

    again = CliRunner().invoke(app, ["fetch", URL], input=answer)
    assert "SKIPPED" in again.stdout


def test_fetch_writes_nothing_when_the_user_refuses_the_folder(
    repo: FakeRepo,
    app_data: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("docvendor.cli._can_ask", lambda: True)
    result = CliRunner().invoke(app, ["fetch", URL], input="n\n")
    assert result.exit_code == 2
    assert "Name a folder for the result with --out" in result.stderr
    assert not app_data.exists()
    assert not repo.router.calls

    stopped = CliRunner().invoke(app, ["fetch", URL], input="")  # Ctrl+C or the end of the input
    assert stopped.exit_code == 130


def test_fetch_does_not_ask_without_a_terminal(repo: FakeRepo, app_data: Path) -> None:
    """An AI agent or a pipeline cannot answer, and would wait for ever."""
    result = CliRunner().invoke(app, ["fetch", URL], input="y\n")
    assert result.exit_code == 2
    assert f'--out "{default_fetch_folder(URL)}"' in result.stderr
    assert not app_data.exists()
    assert not repo.router.calls


@pytest.mark.usefixtures("repo", "app_data")
def test_a_wrong_address_is_an_error_before_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("docvendor.cli._can_ask", lambda: pytest.fail("asked"))
    result = CliRunner().invoke(app, ["fetch", "https://wiki.example.com/x/AbC"])
    assert result.exit_code == 2
    assert "short link" in result.stderr
