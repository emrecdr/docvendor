"""End-to-end tests for `docvendor status`, from provenance.json files to the exit code."""

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from docvendor.adapters.provenance_json import ProvenanceRepository
from docvendor.bootstrap import OriginResult, StatusOptions, StatusReport, run_status
from docvendor.cli import OutputFormat, app, format_status_report
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import OriginStatus, SourceKind, SyncState
from tests.fakes import DEFAULT_MODIFIED, make_record, make_remote

BASE = "https://company.atlassian.net"
PAGE_API = f"{BASE}/wiki/api/v2/pages"
WIKI = "https://wiki.example.com"
ORG = "https://dev.azure.com/myorg"
WHEN = DEFAULT_MODIFIED.isoformat()

runner = CliRunner()


@pytest.fixture(autouse=True)
def _settings(confluence_cloud: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")


def _use_data_center(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", WIKI)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "pat")


def _page_url(page_id: str) -> str:
    return f"{BASE}/wiki/spaces/ENG/pages/{page_id}/Page"


def _save(
    file: Path,
    url: str,
    *,
    source: str = "confluence",
    revision: str = "7",
    input_file: str | None = None,
) -> Path:
    """Write a record, as `docvendor fetch` does."""
    record = make_record(make_remote("123", revision, title="Release steps"), "source.md")
    record = replace(record, source=SourceKind(source))
    ProvenanceRepository(file, input_file=input_file).save(SyncState({url: record}))
    return file


def _answer(number: int, **fields: str) -> httpx.Response:
    version = {"number": number, "createdAt": WHEN, "when": WHEN}
    return httpx.Response(200, json={"id": "123", "title": "New", "version": version, **fields})


def _check(*paths: Path) -> tuple[OriginResult, ...]:
    return run_status(StatusOptions(paths)).results


@pytest.mark.parametrize("auth_type", ["cloud", "datacenter"])
@pytest.mark.parametrize(
    ("answer", "status", "message"),
    [
        (_answer(7), OriginStatus.UNCHANGED, ""),
        (_answer(7, status="current"), OriginStatus.UNCHANGED, ""),
        (_answer(9, status="current"), OriginStatus.CHANGED, "revision 7 -> 9"),
        (_answer(7, status="trashed"), OriginStatus.INACTIVE, "trashed"),
        (_answer(9, status="archived"), OriginStatus.INACTIVE, "archived"),
        (httpx.Response(404), OriginStatus.NOT_FOUND, "deleted, moved or no access"),
        (httpx.Response(401), OriginStatus.FAILED, "authentication"),
        (httpx.Response(200, json={"id": "123"}), OriginStatus.FAILED, "unexpected response"),
    ],
)
def test_status_of_a_confluence_page(
    monkeypatch: pytest.MonkeyPatch,
    auth_type: str,
    answer: httpx.Response,
    status: OriginStatus,
    message: str,
) -> None:
    page_url, api_url = _page_url("123"), f"{PAGE_API}/123"
    if auth_type == "datacenter":
        _use_data_center(monkeypatch)
        page_url = f"{WIKI}/pages/viewpage.action?pageId=123"
        api_url = f"{WIKI}/rest/api/content/123"
    file = _save(Path("provenance.json"), page_url)
    with respx.mock as router:
        router.get(api_url).mock(return_value=answer)
        (result,) = _check(file)
    assert (result.file, result.title, result.status) == (file, "Release steps", status)
    assert message in result.message


def test_a_renamed_page_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_data_center(monkeypatch)
    file = _save(Path("provenance.json"), f"{WIKI}/display/ENG/Old+name")
    with respx.mock as router:
        router.get(f"{WIKI}/rest/api/content").mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        (result,) = _check(file)
    assert result.status is OriginStatus.NOT_FOUND


def test_one_problem_does_not_hide_the_other_documents() -> None:
    home = Path("migration")
    broken = home / "MIG-001/provenance.json"
    broken.parent.mkdir(parents=True)
    broken.write_text('{"version": 1, "url": "https://me:hunter2@x"', encoding="utf-8")
    _save(home / "MIG-002/provenance.json", _page_url("404"))
    _save(home / "MIG-003/provenance.json", "https://x.sharepoint.com/a.docx", source="local")
    _save(home / "MIG-004/deeper/provenance.json", _page_url("123"))
    _save(home / "MIG-004/deeper/.docvendor-a-old/provenance.json", _page_url("5"))
    _save(home / "MIG-006/.docvendor-b-old/provenance.json", _page_url("5"))  # a killed `fetch`
    named = _save(Path("records/MIG-005.json"), _page_url("123"))
    before = {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}

    with respx.mock as router:
        router.get(f"{PAGE_API}/404").mock(return_value=httpx.Response(404))
        router.get(f"{PAGE_API}/123").mock(return_value=_answer(7))
        results = _check(home, named, home / "MIG-002")
        as_json = runner.invoke(app, ["status", "migration", "--format", "json"])

    assert [(result.file.as_posix(), result.status.value) for result in results] == [
        ("migration/MIG-001/provenance.json", "FAILED"),
        ("migration/MIG-002/provenance.json", "NOT_FOUND"),
        ("migration/MIG-003/provenance.json", "NOT_CHECKED"),
        ("migration/MIG-004/deeper/provenance.json", "UNCHANGED"),
        ("migration/MIG-006/provenance.json", "FAILED"),
        ("records/MIG-005.json", "UNCHANGED"),
    ]
    assert "hunter2" not in results[0].message
    assert "did not finish" in results[4].message
    assert before == {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}

    assert as_json.exit_code == 1
    assert json.loads(as_json.stdout)["results"][2] == {
        "status": "NOT_CHECKED",
        "file": "migration/MIG-003/provenance.json",
        "title": "Release steps",
        "message": "a downloaded file; download it again, and name its folder with --files",
    }


@pytest.mark.parametrize(
    ("url", "source", "message"),
    [
        ("https://evil.example.com/wiki/spaces/ENG/pages/123/Page", "confluence", "BASE_URL"),
        ("https://dev.azure.com/other/p/_git/r?path=/a.md", "azure_devops", "ORG_URL"),
        ("https://evil.example.com/p/_git/r?path=/a.md", "azure_devops", "ORG_URL"),
        (f"{ORG}/p/_git/r?path=/a.md", "confluence", "source"),
        (_page_url("123"), "azure_devops", "source"),
        (_page_url("123").replace("//", "//me:hunter2@", 1), "confluence", "password"),
        (f"{_page_url('123')}?os_password=hunter2", "confluence", "os_password"),
        ("https://me:hunter2@[broken", "confluence", "Invalid URL"),
        ("https://company.atlassian.net:99999/wiki/spaces/E/pages/1/P", "confluence", "Invalid"),
        ("https://dev.azure.com:abc/myorg/p/_git/r?path=/a.md", "azure_devops", "Invalid URL"),
        pytest.param(_page_url("1" * 70_000), "confluence", "URL too long", id="long"),
    ],
)
def test_an_untrusted_url_gets_no_request(url: str, source: str, message: str) -> None:
    file = _save(Path("provenance.json"), url, source=source)
    with respx.mock as router:
        result = runner.invoke(app, ["status", str(file), "--format", "json"])
        assert not router.calls
    assert result.exit_code == 1
    assert "hunter2" not in result.output
    (document,) = json.loads(result.stdout)["results"]
    assert document["status"] == "FAILED"
    assert message in document["message"]


@pytest.mark.parametrize("missing", ["CONFLUENCE_BASE_URL", "AZURE_DEVOPS_ORG_URL"])
def test_missing_settings_stop_before_the_first_request(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.delenv(missing)
    _save(Path("a/provenance.json"), _page_url("123"))
    _save(Path("b/provenance.json"), f"{ORG}/p/_git/r?path=/a.md", source="azure_devops")
    with respx.mock as router:
        with pytest.raises(ConfigurationError, match=r"(?i)base_url|AZURE_DEVOPS_ORG_URL"):
            _check(Path())
        assert not router.calls


def test_downloaded_files_need_no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CONFLUENCE_BASE_URL", "AZURE_DEVOPS_ORG_URL"):
        monkeypatch.delenv(name)
    _save(Path("provenance.json"), "https://x.sharepoint.com/a.docx", source="local")
    assert [result.status for result in _check(Path())] == [OriginStatus.NOT_CHECKED]


def _save_downloaded(name: str | None, content: bytes = b"copy") -> Path:
    url, revision = "https://x.sharepoint.com/a.docx", hashlib.sha256(content).hexdigest()
    file = Path("provenance.json")
    return _save(file, url, source="local", revision=revision, input_file=name)


@pytest.mark.parametrize(
    ("files", "status", "message"),
    [
        ({"Team/Résumé.docx": b"copy"}, OriginStatus.UNCHANGED, "Résumé.docx"),
        # Windows and macOS ignore the case, and macOS can use another form of "é".
        ({"RE\u0301SUME\u0301.docx": b"copy"}, OriginStatus.UNCHANGED, ""),
        ({"Résumé.docx": b"new"}, OriginStatus.CHANGED, "Résumé.docx"),
        # An old copy must not hide a new one. A browser adds a number to the name of the new one.
        ({"a/Résumé.docx": b"new", "b/Résumé.docx": b"copy"}, OriginStatus.CHANGED, "Résumé.docx"),
        ({"Résumé (1).docx": b"new", "Résumé.docx": b"copy"}, OriginStatus.CHANGED, "(1).docx"),
        ({"Résumé(12).docx": b"copy"}, OriginStatus.UNCHANGED, "Résumé(12).docx"),
        ({"Résumé (2026).docx": b"copy"}, OriginStatus.NOT_FOUND, "no file `Résumé.docx`"),
    ],
)
def test_a_downloaded_file_is_compared_with_a_folder(
    files: dict[str, bytes], status: OriginStatus, message: str
) -> None:
    file = _save_downloaded("Résumé.docx")
    for name, content in files.items():
        path = Path("downloads", name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    before = set(Path().rglob("*"))
    (result,) = run_status(StatusOptions((file,), files=Path("downloads"))).results
    assert result.status is status
    assert message in result.message
    assert set(Path().rglob("*")) == before


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ignores the mode of a folder")
def test_a_folder_that_cannot_be_read_is_not_a_missing_file() -> None:
    file = _save_downloaded("a.docx")
    locked = Path("downloads/locked")
    locked.mkdir(parents=True)
    locked.chmod(0)
    try:
        (result,) = run_status(StatusOptions((file,), files=Path("downloads"))).results
    finally:
        locked.chmod(0o700)
    assert result.status is OriginStatus.FAILED
    assert "locked" in result.message


def test_the_folder_for_downloaded_files_must_exist() -> None:
    file = _save_downloaded("a.docx")
    with pytest.raises(ConfigurationError, match="--files is not a folder: missing"):
        run_status(StatusOptions((file,), files=Path("missing")))


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("../secret.docx", OriginStatus.NOT_FOUND),
        ("secret.docx/../../secret.docx", OriginStatus.NOT_FOUND),
        (None, OriginStatus.FAILED),
    ],
)
def test_a_record_cannot_name_a_file_outside_the_folder(
    name: str | None, status: OriginStatus
) -> None:
    Path("secret.docx").write_bytes(b"copy")
    Path("downloads").mkdir()
    file = _save_downloaded(name)
    (result,) = run_status(StatusOptions((file,), files=Path("downloads"))).results
    assert result.status is status


@pytest.mark.parametrize("path", ["empty", "missing", "x" * 5000])
def test_a_path_without_a_record_is_a_user_error(path: str) -> None:
    Path("empty").mkdir()
    _save(Path("good/provenance.json"), _page_url("123"))
    with respx.mock, pytest.raises(ConfigurationError, match=r"provenance\.json"):
        _check(Path("good"), Path(path))


def test_a_folder_with_other_record_names_says_how_to_check_them() -> None:
    record = _save(Path("migration/MIG-001.json"), "https://x.sharepoint.com/a", source="local")
    with pytest.raises(ConfigurationError) as error:
        _check(Path("migration"))
    assert str(error.value) == (
        "No provenance.json found in migration. A folder search finds only this file name. "
        "Name a file with another name directly: "
        f"docvendor status {Path('migration/<name>.json')}"
    )
    assert [result.status for result in _check(record)] == [OriginStatus.NOT_CHECKED]


@pytest.mark.parametrize(
    ("statuses", "exit_code"),
    [
        (["UNCHANGED", "NOT_CHECKED"], 0),
        (["UNCHANGED", "CHANGED"], 3),
        (["INACTIVE"], 3),
        (["NOT_FOUND"], 3),
        (["CHANGED", "FAILED"], 1),
    ],
)
def test_status_command(
    monkeypatch: pytest.MonkeyPatch, statuses: list[str], exit_code: int
) -> None:
    seen: list[StatusOptions] = []

    def _fake_status(options: StatusOptions) -> StatusReport:
        seen.append(options)
        return StatusReport(
            tuple(OriginResult(Path("a"), OriginStatus(name), "Guide", name) for name in statuses)
        )

    monkeypatch.setattr("docvendor.cli.run_status", _fake_status)
    table = runner.invoke(app, ["status", "a", "b"])
    assert table.exit_code == exit_code, table.output
    title, header, *rows = table.stdout.splitlines()
    assert title == "Status of the originals"
    assert [row.index("a ") for row in rows] == [header.index("FILE")] * len(rows)

    markdown = runner.invoke(app, ["status", "a", "--format", "markdown", "--use-system-ca"])
    assert markdown.exit_code == exit_code
    assert f"| {statuses[0]} | `a` | Guide: {statuses[0]} |" in markdown.stdout
    runner.invoke(app, ["status", "a", "--files", "downloads"])
    assert seen.pop() == StatusOptions((Path("a"),), files=Path("downloads"))
    assert seen == [
        StatusOptions((Path("a"), Path("b"))),
        StatusOptions((Path("a"),), use_system_ca=True),
    ]


@pytest.mark.parametrize("output_format", [OutputFormat.TABLE, OutputFormat.MARKDOWN])
def test_a_record_cannot_hide_or_fake_a_row(output_format: OutputFormat) -> None:
    title = "x\x1b[1A\x1b[2K\u202eUNCHANGED\u2028b"
    result = OriginResult(Path("a\nUNCHANGED  fake"), OriginStatus.CHANGED, title, "b\r\nc")
    safe = format_status_report(StatusReport((result,)), output_format).splitlines()
    plain = replace(result, file=Path("a"), title="x", message="")
    assert len(safe) == len(format_status_report(StatusReport((plain,)), output_format).split("\n"))
    assert all(character.isprintable() for line in safe for character in line)
    assert "a UNCHANGED  fake" in safe[-1]
    assert "b c" in safe[-1]


def test_a_title_that_the_console_cannot_show_does_not_stop_the_command() -> None:
    """Windows uses such an encoding when the output goes to a file."""
    record = make_record(make_remote(title="Überblick → 概要"), "source.md")
    record = replace(record, source=SourceKind.LOCAL)
    ProvenanceRepository(Path("a.json")).save(SyncState({"https://example.com/a": record}))
    result = CliRunner(charset="cp1252").invoke(app, ["status", "a.json"])
    assert result.exit_code == 0, result.exception
    assert "Überblick \\u2192 \\u6982\\u8981" in result.stdout


def test_status_command_stops() -> None:
    assert runner.invoke(app, ["status"]).exit_code == 2
    assert runner.invoke(app, ["--force", "status", "a"]).exit_code == 2
    missing = runner.invoke(app, ["status", "missing", "--format", "json"])
    assert missing.exit_code == 2
    assert json.loads(missing.stdout)["ok"] is False
