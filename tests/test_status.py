"""End-to-end tests for `docvendor status`, from provenance.json files to the exit code."""

import json
import sys
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from docvendor.bootstrap import OriginResult, StatusOptions, StatusReport, run_status
from docvendor.cli import app
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import OriginStatus

BASE = "https://company.atlassian.net"
PAGE_API = f"{BASE}/wiki/api/v2/pages"
WIKI = "https://wiki.example.com"
ORG = "https://dev.azure.com/myorg"
WHEN = "2026-12-10T14:22:11Z"
FAKE_CME = Path(__file__).parent / "adapters" / "confluence" / "fake_cme.py"

runner = CliRunner()


@pytest.fixture(autouse=True)
def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONFLUENCE_BASE_URL", BASE)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "bot@example.com")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "token-value")
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")
    monkeypatch.setattr(
        "docvendor.adapters.sources.confluence.source.resolve_cme_command",
        lambda: [sys.executable, str(FAKE_CME)],
    )


def _page_url(page_id: str) -> str:
    return f"{BASE}/wiki/spaces/ENG/pages/{page_id}/Page"


def _save(file: Path, url: str, *, source: str = "confluence") -> Path:
    """Write a record of revision 7, as `docvendor fetch` does."""
    record = {
        "version": 1,
        "url": url,
        "source": source,
        "document_id": "123",
        "title": "Release steps",
        "revision": "7",
        "last_modified": WHEN,
        "fetched_at": WHEN,
        "file": "source.md",
        "sha256": None,
        "size_bytes": None,
        "input_file": "guide.docx" if source == "local" else None,
        "tools": {},
    }
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(record), encoding="utf-8")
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
        monkeypatch.setenv("CONFLUENCE_BASE_URL", WIKI)
        monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", auth_type)
        monkeypatch.setenv("CONFLUENCE_PAT", "pat")
        page_url = f"{WIKI}/pages/viewpage.action?pageId=123"
        api_url = f"{WIKI}/rest/api/content/123"
    file = _save(Path("provenance.json"), page_url)
    with respx.mock as router:
        router.get(api_url).mock(return_value=answer)
        (result,) = _check(file)
    assert (result.file, result.title, result.status) == (file, "Release steps", status)
    assert message in result.message


def test_a_renamed_page_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_BASE_URL", WIKI)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "datacenter")
    monkeypatch.setenv("CONFLUENCE_PAT", "pat")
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
    _save(home / "MIG-004/.docvendor-abc-old/provenance.json", _page_url("5"))  # left by `fetch`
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
        ("records/MIG-005.json", "UNCHANGED"),
    ]
    assert "hunter2" not in results[0].message
    assert before == {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}

    assert as_json.exit_code == 1
    assert json.loads(as_json.stdout)["results"][2] == {
        "status": "NOT_CHECKED",
        "file": "migration/MIG-003/provenance.json",
        "title": "Release steps",
        "message": "a downloaded file; compare it with the original by hand",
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


@pytest.mark.parametrize("path", ["empty", "missing", "x" * 5000])
def test_a_path_without_a_record_is_a_user_error(path: str) -> None:
    Path("empty").mkdir()
    _save(Path("good/provenance.json"), _page_url("123"))
    with respx.mock, pytest.raises(ConfigurationError, match=r"provenance\.json"):
        _check(Path("good"), Path(path))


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
    assert seen == [
        StatusOptions((Path("a"), Path("b"))),
        StatusOptions((Path("a"),), use_system_ca=True),
    ]


def test_status_command_stops() -> None:
    assert runner.invoke(app, ["status"]).exit_code == 2
    assert runner.invoke(app, ["--force", "status", "a"]).exit_code == 2
    missing = runner.invoke(app, ["status", "missing", "--format", "json"])
    assert missing.exit_code == 2
    assert json.loads(missing.stdout)["ok"] is False
