"""End-to-end CLI tests using Typer CliRunner, respx, and fake_cme."""

import json
import os
import re
import signal
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import httpx
import pytest
import respx
import yaml
from typer.testing import CliRunner

from docvendor.bootstrap import FetchOptions, FetchReport
from docvendor.cli import app, format_doctor_report, format_report
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import (
    DoctorCheck,
    DoctorReport,
    DocumentResult,
    Finding,
    FindingKind,
    SyncReport,
    SyncStatus,
)

BASE = "https://company.atlassian.net"
FAKE_CME = Path(__file__).parent / "adapters" / "confluence" / "fake_cme.py"
URL_123 = f"{BASE}/wiki/spaces/ENG/pages/123/Hello"
URL_404 = f"{BASE}/wiki/spaces/ENG/pages/999/Missing"

runner = CliRunner()


@pytest.fixture(autouse=True)
def _cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONFLUENCE_BASE_URL", BASE)
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "bot@example.com")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "token-value")
    monkeypatch.delenv("CONFLUENCE_PAT", raising=False)
    monkeypatch.delenv("CME_CONFIG_PATH", raising=False)
    monkeypatch.setattr(
        "docvendor.adapters.sources.confluence.source.resolve_cme_command",
        lambda: [sys.executable, str(FAKE_CME)],
    )


def _write_manifest(tmp_path: Path, *urls: tuple[str, str]) -> None:
    docs = "\n".join(f'  - url: "{url}"\n    destination: "{dest}"' for url, dest in urls)
    (tmp_path / "sources.yaml").write_text(f"version: 1\ndocuments:\n{docs}\n", encoding="utf-8")


def _page_json(page_id: str, number: int) -> dict[str, object]:
    return {
        "id": page_id,
        "title": "Hello",
        "version": {"number": number, "createdAt": "2026-12-10T14:22:11.000Z"},
    }


def test_first_run_second_run_skip_and_version_update(tmp_path: Path) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(200, json=_page_json("123", 14)),
                httpx.Response(200, json=_page_json("123", 14)),
                httpx.Response(200, json=_page_json("123", 15)),
            ]
        )

        res1 = runner.invoke(app)
        assert res1.exit_code == 0, res1.output
        assert "CREATED" in res1.stdout
        assert (tmp_path / "docs/a.md").is_file()
        assert (tmp_path / "docs/assets/123/img.png").is_file()
        meta1 = yaml.safe_load((tmp_path / "metadata.yaml").read_text(encoding="utf-8"))
        assert meta1["documents"][URL_123]["revision"] == "14"
        mtime1 = (tmp_path / "docs/a.md").stat().st_mtime_ns

        res2 = runner.invoke(app)
        assert res2.exit_code == 0, res2.output
        assert "SKIPPED" in res2.stdout
        assert (tmp_path / "docs/a.md").stat().st_mtime_ns == mtime1

        res3 = runner.invoke(app)
        assert res3.exit_code == 0, res3.output
        assert "UPDATED" in res3.stdout
        meta3 = yaml.safe_load((tmp_path / "metadata.yaml").read_text(encoding="utf-8"))
        assert meta3["documents"][URL_123]["revision"] == "15"


def test_dry_run_first_run_writes_nothing(tmp_path: Path) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(200, json=_page_json("123", 14))
        )
        res = runner.invoke(app, ["--dry-run"])

    assert res.exit_code == 0, res.output
    assert "CREATED" in res.stdout
    assert "dry run" in res.stdout
    assert not (tmp_path / "docs/a.md").exists()
    assert not (tmp_path / "metadata.yaml").exists()


def test_partial_failure_returns_exit_1(tmp_path: Path) -> None:
    _write_manifest(tmp_path, (URL_404, "docs/missing.md"), (URL_123, "docs/a.md"))

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/999").mock(return_value=httpx.Response(404))
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(200, json=_page_json("123", 14))
        )
        res = runner.invoke(app, ["--verbose"])

    assert res.exit_code == 1, res.output
    assert "FAILED" in res.stdout
    assert "CREATED" in res.stdout


def test_missing_manifest_returns_exit_2() -> None:
    res = runner.invoke(app)
    assert res.exit_code == 2


def test_missing_username_returns_exit_2_without_leaking_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))
    monkeypatch.delenv("CONFLUENCE_USERNAME")

    res = runner.invoke(app)
    assert res.exit_code == 2
    assert "token-value" not in res.output


# Guards RULE-002 in docs/project-records/HARD_RULES.md.
def test_foreign_host_returns_exit_2(tmp_path: Path) -> None:
    _write_manifest(
        tmp_path,
        ("https://other.atlassian.net/wiki/spaces/ENG/pages/123/Hello", "docs/a.md"),
    )

    res = runner.invoke(app)
    assert res.exit_code == 2


def test_keyboard_interrupt_returns_exit_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(_options: object) -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr("docvendor.cli.run_sync", _interrupt)
    res = runner.invoke(app)
    assert res.exit_code == 130


def test_format_report_includes_header_rows_totals_and_stale() -> None:
    report = SyncReport(
        results=(
            DocumentResult(
                URL_123, PurePosixPath("docs/a.md"), SyncStatus.CREATED, "not synced before"
            ),
        ),
        stale_urls=(URL_404,),
        pruned=False,
        dry_run=False,
    )
    text = format_report(report)
    assert "STATUS" in text
    assert "CREATED" in text
    assert "docs/a.md" in text
    assert "Totals: created=1, updated=0, skipped=0, drifted=0, failed=0" in text
    assert "Stale metadata entries found (use --prune-metadata to remove): 1" in text


def test_azure_devops_end_to_end_without_confluence_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "CONFLUENCE_BASE_URL",
        "CONFLUENCE_AUTH_TYPE",
        "CONFLUENCE_USERNAME",
        "CONFLUENCE_API_TOKEN",
        "AZURE_DEVOPS_PAT",
        "AZURE_DEVOPS_EXT_PAT",
        "AZURE_DEVOPS_AUTH_TYPE",
    ):
        monkeypatch.delenv(key, raising=False)

    fake_az = Path(__file__).parent / "adapters" / "azure_devops" / "fake_az.py"
    monkeypatch.setattr(
        "docvendor.adapters.sources.azure_devops.source.resolve_az_command",
        lambda: [sys.executable, str(fake_az)],
    )

    ado_url = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md&version=GBmain"
    ado_items = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/items"
    ado_blob_v1 = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/blobs/sha-v1"
    ado_blob_v2 = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/blobs/sha-v2"
    (tmp_path / "sources.yaml").write_text(
        f'version: 1\ndocuments:\n  - source: azure_devops\n    url: "{ado_url}"\n'
        '    destination: "docs/guide.md"\n',
        encoding="utf-8",
    )

    with respx.mock() as mock:
        items_route = mock.get(ado_items).mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "objectId": "sha-v1",
                        "path": "/docs/guide.md",
                        "latestProcessedChange": {"committer": {"date": "2026-12-10T14:00:00Z"}},
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "objectId": "sha-v1",
                        "path": "/docs/guide.md",
                        "latestProcessedChange": {"committer": {"date": "2026-12-10T14:00:00Z"}},
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "objectId": "sha-v2",
                        "path": "/docs/guide.md",
                        "latestProcessedChange": {"committer": {"date": "2026-12-11T09:00:00Z"}},
                    },
                ),
            ]
        )
        mock.get(ado_blob_v1).mock(return_value=httpx.Response(200, content=b"# Guide v1\n"))
        mock.get(ado_blob_v2).mock(return_value=httpx.Response(200, content=b"# Guide v2\n"))

        r1 = runner.invoke(app)
        assert r1.exit_code == 0, r1.output
        assert "CREATED" in r1.stdout
        assert (tmp_path / "docs/guide.md").read_bytes() == b"# Guide v1\n"
        meta1 = yaml.safe_load((tmp_path / "metadata.yaml").read_text(encoding="utf-8"))
        assert meta1["documents"][ado_url]["source"] == "azure_devops"
        assert meta1["documents"][ado_url]["revision"] == "sha-v1"

        r2 = runner.invoke(app)
        assert r2.exit_code == 0, r2.output
        assert "SKIPPED" in r2.stdout
        assert items_route.call_count == 2  # metadata check only, no blob download on r2

        r3 = runner.invoke(app)
        assert r3.exit_code == 0, r3.output
        assert "UPDATED" in r3.stdout
        assert (tmp_path / "docs/guide.md").read_bytes() == b"# Guide v2\n"
        meta3 = yaml.safe_load((tmp_path / "metadata.yaml").read_text(encoding="utf-8"))
        assert meta3["documents"][ado_url]["revision"] == "sha-v2"


def test_default_metadata_resolves_beside_sources(tmp_path: Path) -> None:
    sub = tmp_path / "docs"
    sub.mkdir()
    sources = sub / "sources.yaml"
    sources.write_text(
        f'version: 1\ndocuments:\n  - url: "{URL_123}"\n    destination: "guide.md"\n',
        encoding="utf-8",
    )

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(200, json=_page_json("123", 1))
        )
        res = runner.invoke(app, ["--sources", str(sources)])

    assert res.exit_code == 0, res.output
    assert (sub / "guide.md").is_file()
    assert (sub / "metadata.yaml").is_file()
    assert not (tmp_path / "metadata.yaml").exists()


def test_entry_validation_aggregates_all_errors(tmp_path: Path) -> None:
    _write_manifest(
        tmp_path,
        ("https://wrong1.atlassian.net/wiki/spaces/ENG/pages/1/A", "docs/a.md"),
        ("https://wrong2.atlassian.net/wiki/spaces/ENG/pages/2/B", "docs/b.md"),
    )

    res = runner.invoke(app)

    assert res.exit_code == 2
    assert "docs/a.md" in res.output
    assert "docs/b.md" in res.output


def test_provenance_and_llms_txt_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "defaults:\n"
        "  provenance_frontmatter: true\n"
        "outputs:\n"
        '  llms_txt: "llms.txt"\n'
        "documents:\n"
        f'  - url: "{URL_123}"\n'
        '    destination: "docs/a.md"\n',
        encoding="utf-8",
    )

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(200, json=_page_json("123", 5)),
                httpx.Response(200, json=_page_json("123", 6)),
            ]
        )
        dry = runner.invoke(app, ["--dry-run"])
        assert dry.exit_code == 0, dry.output
        assert not (tmp_path / "llms.txt").exists()

        res = runner.invoke(app)
        assert res.exit_code == 0, res.output

    doc_text = (tmp_path / "docs/a.md").read_text(encoding="utf-8")
    assert doc_text.startswith("---\n")
    assert f"<!-- Generated by docvendor; edit upstream at {URL_123} -->" in doc_text
    llms_text = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert "# Documentation Index" in llms_text
    assert "[Hello](docs/a.md):" in llms_text


def test_format_report_dynamic_width_and_single_line_details() -> None:
    long_dest = PurePosixPath("docs/very/deeply/nested/architecture/guide-with-long-name.md")
    report = SyncReport(
        results=(
            DocumentResult(
                url=URL_123,
                destination=long_dest,
                status=SyncStatus.FAILED,
                message="line one\nline two",
            ),
        )
    )
    rendered = format_report(report)
    lines = rendered.splitlines()
    assert lines[1].index("DETAILS") == lines[2].index("line one line two")


def test_sigterm_exits_130_and_restores_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))
    before = signal.getsignal(signal.SIGTERM)

    def _raise_sigterm(options: object) -> SyncReport:
        del options
        signal.raise_signal(signal.SIGTERM)
        raise AssertionError("unreachable")

    monkeypatch.setattr("docvendor.cli.run_sync", _raise_sigterm)
    res = runner.invoke(app)

    assert res.exit_code == 130
    assert signal.getsignal(signal.SIGTERM) is before


def test_source_and_only_filters_and_no_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "CONFLUENCE_BASE_URL",
        "CONFLUENCE_AUTH_TYPE",
        "CONFLUENCE_USERNAME",
        "CONFLUENCE_API_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "ci-pat")

    ado_url = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md&version=GBmain"
    ado_other = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/other.md&version=GBmain"
    ado_items = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/items"
    ado_blob = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/blobs/sha-1"
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "documents:\n"
        f'  - source: confluence\n    url: "{URL_123}"\n    destination: "docs/conf.md"\n'
        f'  - source: azure_devops\n    url: "{ado_url}"\n    destination: "docs/guide.md"\n'
        f'  - source: azure_devops\n    url: "{ado_other}"\n    destination: "docs/other.md"\n',
        encoding="utf-8",
    )

    no_match = runner.invoke(app, ["--only", "docs/missing/*.md"])
    assert no_match.exit_code == 2

    with respx.mock() as mock:
        mock.get(ado_items).mock(
            return_value=httpx.Response(200, json={"objectId": "sha-1", "path": "/docs/guide.md"})
        )
        mock.get(ado_blob).mock(return_value=httpx.Response(200, content=b"# Filtered Guide\n"))
        res = runner.invoke(app, ["--source", "azure_devops", "--only", "docs/g*.md"])

    assert res.exit_code == 0, res.output
    assert (tmp_path / "docs/guide.md").read_text(encoding="utf-8") == "# Filtered Guide\n"
    assert not (tmp_path / "docs/other.md").exists()
    assert not (tmp_path / "docs/conf.md").exists()


def test_check_flag_exits_0_when_clean_and_3_on_changes_or_drift(tmp_path: Path) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(200, json=_page_json("123", 1)),
                httpx.Response(200, json=_page_json("123", 1)),
                httpx.Response(200, json=_page_json("123", 1)),
                httpx.Response(200, json=_page_json("123", 1)),
            ]
        )

        # First run with --check detects pending creation -> exit 3, writes nothing
        c1 = runner.invoke(app, ["--check"])
        assert c1.exit_code == 3, c1.output
        assert not (tmp_path / "docs/a.md").exists()

        # Normal sync writes file
        sync_res = runner.invoke(app)
        assert sync_res.exit_code == 0, sync_res.output

        # Clean --check -> exit 0
        c2 = runner.invoke(app, ["--check"])
        assert c2.exit_code == 0, c2.output

        # Modify local file -> drift detected by --check -> exit 3
        (tmp_path / "docs/a.md").write_text("# Locally edited\n", encoding="utf-8")
        c3 = runner.invoke(app, ["--check"])
        assert c3.exit_code == 3, c3.output
        assert "DRIFTED" in c3.stdout


def test_format_json_and_markdown_outputs(tmp_path: Path) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))
    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(200, json=_page_json("123", 2)),
                httpx.Response(200, json=_page_json("123", 2)),
            ]
        )
        res_json = runner.invoke(app, ["--dry-run", "--format", "json"])
        assert res_json.exit_code == 0, res_json.output
        parsed = json.loads(res_json.stdout)
        assert parsed["dry_run"] is True
        assert parsed["totals"]["created"] == 1
        assert parsed["results"][0]["destination"] == "docs/a.md"

        res_md = runner.invoke(app, ["--dry-run", "--format", "markdown"])
        assert res_md.exit_code == 0, res_md.output
        assert "| Status | Destination | Details |" in res_md.stdout
        assert "| CREATED | `docs/a.md` |" in res_md.stdout


def test_examples_ci_yaml_valid() -> None:
    ci_dir = Path(__file__).resolve().parents[1] / "examples" / "ci"
    files = sorted(ci_dir.glob("*.yml"))
    assert len(files) >= 2
    for path in files:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)


def test_duplicate_logical_documents_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        tmp_path,
        (f"{BASE}/wiki/spaces/ENG/pages/123/Old+Title", "docs/a.md"),
        (f"{BASE}/wiki/spaces/ENG/pages/123/New+Title", "docs/b.md"),
    )
    res_conf = runner.invoke(app)
    assert res_conf.exit_code == 2
    assert "docs/b.md" in res_conf.output
    assert "duplicates logical document" in res_conf.output

    monkeypatch.setenv("AZURE_DEVOPS_PAT", "ci-pat")
    ado_raw = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md"
    ado_enc = "https://dev.azure.com/myorg/myproj/_git/myrepo?path=%2Fdocs%2Fguide.md"
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "documents:\n"
        f'  - source: azure_devops\n    url: "{ado_raw}"\n    destination: "docs/a.md"\n'
        f'  - source: azure_devops\n    url: "{ado_enc}"\n    destination: "docs/b.md"\n',
        encoding="utf-8",
    )
    res_ado = runner.invoke(app)
    assert res_ado.exit_code == 2
    assert "duplicates logical document" in res_ado.output


def test_doctor_and_sync_report_a_cme_that_cannot_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))
    monkeypatch.setattr(
        "docvendor.adapters.sources.confluence.source.resolve_cme_command",
        lambda: [str(tmp_path / "deleted-python")],
    )

    doctor = runner.invoke(app, ["--doctor", "--format", "json"])
    assert doctor.exit_code == 2
    checks = {c["name"]: c for c in json.loads(doctor.stdout)["checks"]}
    assert checks["source:confluence"]["ok"] is False
    assert "uv sync" in checks["source:confluence"]["detail"]

    with respx.mock(base_url=BASE, assert_all_called=False) as mock:
        page = mock.get("/wiki/api/v2/pages/123")
        res = runner.invoke(app)
    assert res.exit_code == 2
    assert not page.called


def test_doctor_command_checks_and_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))

    ok_table = runner.invoke(app, ["--doctor"])
    assert ok_table.exit_code == 0, ok_table.output
    assert "Pre-flight doctor report" in ok_table.stdout
    assert "OK" in ok_table.stdout

    ok_json = runner.invoke(app, ["--doctor", "--format", "json"])
    assert ok_json.exit_code == 0, ok_json.output
    data = json.loads(ok_json.stdout)
    assert data["ok"] is True
    assert [c["name"] for c in data["checks"]] == [
        "manifest",
        "metadata",
        "source:confluence",
        "entries",
    ]

    ok_md = runner.invoke(app, ["--doctor", "--format", "markdown"])
    assert ok_md.exit_code == 0, ok_md.output
    assert "| Status | Check | Details |" in ok_md.stdout

    monkeypatch.delenv("CONFLUENCE_API_TOKEN", raising=False)
    bad_creds = runner.invoke(app, ["--doctor", "--format", "json"])
    assert bad_creds.exit_code == 2
    assert json.loads(bad_creds.stdout)["ok"] is False

    missing_manifest = runner.invoke(app, ["--doctor", "--sources", "missing.yaml"])
    assert missing_manifest.exit_code == 2
    assert "FAIL" in missing_manifest.stdout


def test_concurrency_and_use_system_ca_cli_flags(tmp_path: Path) -> None:
    url_2 = f"{BASE}/wiki/spaces/ENG/pages/456/World"
    _write_manifest(tmp_path, (URL_123, "docs/a.md"), (url_2, "docs/b.md"))

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(200, json=_page_json("123", 1))
        )
        mock.get("/wiki/api/v2/pages/456").mock(
            return_value=httpx.Response(200, json=_page_json("456", 2))
        )
        res = runner.invoke(app, ["--concurrency", "2", "--use-system-ca"])

    assert res.exit_code == 0, res.output
    assert (tmp_path / "docs/a.md").is_file()
    assert (tmp_path / "docs/b.md").is_file()


def test_doctor_validates_healthy_source_entries_on_partial_source_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CONFLUENCE_API_TOKEN", raising=False)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "ci-pat")
    bad_ado_url = "https://attacker.example/org/proj/_git/repo?path=/docs/guide.md"
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "documents:\n"
        f'  - source: confluence\n    url: "{URL_123}"\n    destination: "docs/a.md"\n'
        f'  - source: azure_devops\n    url: "{bad_ado_url}"\n    destination: "docs/b.md"\n',
        encoding="utf-8",
    )

    res = runner.invoke(app, ["--doctor", "--format", "json"])
    assert res.exit_code == 2
    data = json.loads(res.stdout)
    checks_by_name = {c["name"]: c for c in data["checks"]}
    assert checks_by_name["source:confluence"]["ok"] is False
    assert checks_by_name["source:azure_devops"]["ok"] is True
    assert checks_by_name["entries"]["ok"] is False
    assert "Untrusted Azure DevOps host" in checks_by_name["entries"]["detail"]


def test_doctor_keyboard_interrupt_exits_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(tmp_path, (URL_123, "docs/a.md"))

    def _interrupt(_options: object) -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr("docvendor.cli.run_doctor", _interrupt)
    res = runner.invoke(app, ["--doctor"])
    assert res.exit_code == 130


def test_format_empty_reports_do_not_crash() -> None:
    empty_sync = format_report(SyncReport(results=()))
    assert "STATUS    DESTINATION  DETAILS" in empty_sync
    empty_doctor = format_doctor_report(DoctorReport(checks=()))
    assert "STATUS    CHECK  DETAILS" in empty_doctor


def test_cli_json_errors_and_color_and_doctor_ca_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_json = runner.invoke(app, ["--format", "json"])
    assert missing_json.exit_code == 2
    err_payload = json.loads(missing_json.stdout)
    assert err_payload["ok"] is False
    assert err_payload["exit_code"] == 2
    assert "sources.example.yaml" in err_payload["error"]

    _write_manifest(tmp_path, (URL_123, "docs/a.md"))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("CME_CONNECTION_CONFIG__CA_BUNDLE", raising=False)
    doc_ca = runner.invoke(app, ["--doctor", "--use-system-ca", "--format", "json"])
    assert doc_ca.exit_code == 0, doc_ca.output
    checks_by_name = {c["name"]: c for c in json.loads(doc_ca.stdout)["checks"]}
    assert (
        "set SSL_CERT_FILE if cme needs a custom CA"
        in checks_by_name["source:confluence"]["detail"]
    )

    def _interrupt(_options: object) -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr("docvendor.cli.run_sync", _interrupt)
    interrupted_json = runner.invoke(app, ["--format", "json"])
    assert interrupted_json.exit_code == 130
    int_payload = json.loads(interrupted_json.stdout)
    assert int_payload["ok"] is False
    assert int_payload["exit_code"] == 130

    colored_sync = format_report(
        SyncReport(
            results=(DocumentResult(URL_123, PurePosixPath("docs/a.md"), SyncStatus.CREATED),)
        ),
        color=True,
    )
    assert "\x1b[" in colored_sync
    colored_doctor = format_doctor_report(
        DoctorReport(checks=(DoctorCheck("manifest", True, "ok"),)),
        color=True,
    )
    assert "\x1b[" in colored_doctor


def _clear_source_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "CONFLUENCE_BASE_URL",
        "CONFLUENCE_AUTH_TYPE",
        "CONFLUENCE_USERNAME",
        "CONFLUENCE_API_TOKEN",
        "AZURE_DEVOPS_PAT",
        "AZURE_DEVOPS_EXT_PAT",
        "LOCAL_DOCS_ROOT",
    ):
        monkeypatch.delenv(var, raising=False)


def test_local_source_end_to_end_tracking_formatting_and_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_source_env(monkeypatch)

    (tmp_path / "raw/img").mkdir(parents=True)
    diagram = tmp_path / "raw/img/flow.png"
    diagram.write_bytes(b"png-1")
    src_a = tmp_path / "raw/guide.md"
    src_a.write_text(
        "Team Guide\n==========\n* Step one\n\nSee [Notes](notes.md) and ![Flow](img/flow.png).\n",
        encoding="utf-8",
    )
    src_b = tmp_path / "raw/notes.md"
    src_b.write_text(
        "# Runbook Notes\n\n| K   | V   |\n| --- | --- |\n| a   | b   |\n", encoding="utf-8"
    )

    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "defaults:\n"
        "  provenance_frontmatter: true\n"
        "outputs:\n"
        '  llms_txt: "llms.txt"\n'
        "documents:\n"
        '  - source: local\n    path: "raw/guide.md"\n    destination: "docs/guide.md"\n'
        '  - source: local\n    path: "raw/notes.md"\n    destination: "docs/ops/notes.md"\n',
        encoding="utf-8",
    )

    doc_res = runner.invoke(app, ["--doctor", "--format", "json"])
    assert doc_res.exit_code == 0, doc_res.output
    checks = {c["name"]: c for c in json.loads(doc_res.stdout)["checks"]}
    assert checks["source:local"]["ok"] is True

    # 1. Initial import formats Markdown, copies asset, rewrites cross-links, writes llms.txt
    first = runner.invoke(app, ["--format", "json"])
    assert first.exit_code == 0, first.output
    first_data = json.loads(first.stdout)
    assert first_data["totals"]["created"] == 2

    migrated_a = (tmp_path / "docs/guide.md").read_text(encoding="utf-8")
    assert "# Team Guide\n" in migrated_a
    assert "- Step one\n" in migrated_a
    assert "[Notes](ops/notes.md)" in migrated_a
    assert "source: local" in migrated_a
    assert "source_url: local:raw/guide.md" in migrated_a
    assert (
        (tmp_path / "docs/ops/notes.md")
        .read_text(encoding="utf-8")
        .endswith("| K | V |\n| --- | --- |\n| a | b |\n")
    )
    llms = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert "[Team Guide](docs/guide.md):" in llms
    assert "[Runbook Notes](docs/ops/notes.md):" in llms

    # 2. Touching mtime without content edits is still SKIPPED (content_addressed SHA-256)
    os.utime(src_a, None)
    second = runner.invoke(app, ["--format", "json"])
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["totals"]["skipped"] == 2

    # 3. Updating source Markdown triggers UPDATED
    src_b.write_text("# Runbook Notes\n\nUpdated body.\n", encoding="utf-8")
    third = runner.invoke(app, ["--format", "json"])
    assert third.exit_code == 0, third.output
    third_statuses = {r["destination"]: r["status"] for r in json.loads(third.stdout)["results"]}
    assert third_statuses == {"docs/guide.md": "SKIPPED", "docs/ops/notes.md": "UPDATED"}

    # 4. Updating referenced image triggers UPDATED on src_a
    diagram.write_bytes(b"png-2")
    fourth = runner.invoke(app, ["--format", "json"])
    assert fourth.exit_code == 0, fourth.output
    fourth_statuses = {r["destination"]: r["status"] for r in json.loads(fourth.stdout)["results"]}
    assert fourth_statuses == {"docs/guide.md": "UPDATED", "docs/ops/notes.md": "SKIPPED"}

    # 5. Direct manual edit to migrated file triggers DRIFTED and --check exit code 3
    dest_b = tmp_path / "docs/ops/notes.md"
    dest_b.write_text(dest_b.read_text(encoding="utf-8") + "\nManual edit.\n", encoding="utf-8")
    check_res = runner.invoke(app, ["--check"])
    assert check_res.exit_code == 3
    assert "DRIFTED" in check_res.stdout


def test_doctor_local_files_check_and_bulk_collections_with_llms_full_txt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_source_env(monkeypatch)

    # 1. --doctor flags missing local source file offline via `local_files`
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "documents:\n"
        '  - source: local\n    path: "raw/missing.md"\n    destination: "docs/missing.md"\n',
        encoding="utf-8",
    )
    missing_doc = runner.invoke(app, ["--doctor", "--format", "json"])
    assert missing_doc.exit_code == 2
    missing_checks = {c["name"]: c for c in json.loads(missing_doc.stdout)["checks"]}
    assert missing_checks["local_files"]["ok"] is False
    assert "raw/missing.md" in missing_checks["local_files"]["detail"]

    # 2. Bulk collections + llms_txt + llms_full_txt end-to-end
    (tmp_path / "raw/nested").mkdir(parents=True)
    (tmp_path / "raw/overview.md").write_text(
        "# Overview\n\nSee [Runbook](nested/runbook.md).\n", encoding="utf-8"
    )
    (tmp_path / "raw/nested/runbook.md").write_text(
        "# Runbook\n\nDeploy steps.\n", encoding="utf-8"
    )
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "defaults:\n"
        "  provenance_frontmatter: true\n"
        "outputs:\n"
        '  llms_txt: "llms.txt"\n'
        '  llms_full_txt: "llms-full.txt"\n'
        "collections:\n"
        '  - source: local\n    source_dir: "raw"\n    destination_dir: "docs/local"\n',
        encoding="utf-8",
    )

    doc_res = runner.invoke(app, ["--doctor", "--format", "json"])
    assert doc_res.exit_code == 0, doc_res.output
    checks = {c["name"]: c for c in json.loads(doc_res.stdout)["checks"]}
    assert checks["collections"]["ok"] is True
    assert checks["local_files"]["ok"] is True

    sync_res = runner.invoke(app, ["--format", "json"])
    assert sync_res.exit_code == 0, sync_res.output
    assert json.loads(sync_res.stdout)["totals"]["created"] == 2
    assert "[Runbook](nested/runbook.md)" in (tmp_path / "docs/local/overview.md").read_text(
        encoding="utf-8"
    )
    assert (tmp_path / "llms.txt").is_file()
    assert "> Document: `docs/local/overview.md`" in (tmp_path / "llms-full.txt").read_text(
        encoding="utf-8"
    )

    resync_noop = runner.invoke(app, ["--format", "json"])
    assert resync_noop.exit_code == 0, resync_noop.output
    assert json.loads(resync_noop.stdout)["totals"]["skipped"] == 2

    (tmp_path / "raw/nested/runbook.md").write_text(
        "# Runbook\n\nUpdated deploy steps.\n", encoding="utf-8"
    )
    resync_edit = runner.invoke(app, ["--format", "json"])
    assert resync_edit.exit_code == 0, resync_edit.output
    statuses = {r["destination"]: r["status"] for r in json.loads(resync_edit.stdout)["results"]}
    assert statuses == {
        "docs/local/overview.md": "SKIPPED",
        "docs/local/nested/runbook.md": "UPDATED",
    }
    assert "Updated deploy steps." in (tmp_path / "llms-full.txt").read_text(encoding="utf-8")


def test_source_filter_skips_collections_and_preserves_llms_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "raw/nested").mkdir(parents=True)
    (tmp_path / "raw/overview.md").write_text("# Overview\n\nIntro.\n", encoding="utf-8")
    (tmp_path / "raw/nested/runbook.md").write_text(
        "# Runbook\n\nDeploy steps.\n", encoding="utf-8"
    )
    (tmp_path / "sources.yaml").write_text(
        "version: 1\n"
        "outputs:\n"
        '  llms_txt: "llms.txt"\n'
        '  llms_full_txt: "llms-full.txt"\n'
        "documents:\n"
        f'  - url: "{URL_123}"\n    destination: "docs/conf/hello.md"\n'
        "collections:\n"
        '  - source: local\n    source_dir: "raw"\n    destination_dir: "docs/local"\n',
        encoding="utf-8",
    )
    assert runner.invoke(app, ["--source", "local", "--format", "json"]).exit_code == 0

    monkeypatch.setenv("LOCAL_DOCS_ROOT", str(tmp_path / "nonexistent-local-root"))
    conf_doc = runner.invoke(app, ["--doctor", "--source", "confluence", "--format", "json"])
    assert conf_doc.exit_code == 0, conf_doc.output
    conf_checks = {c["name"]: c for c in json.loads(conf_doc.stdout)["checks"]}
    assert "collections" not in conf_checks
    assert "local_files" not in conf_checks
    assert conf_checks["manifest"]["detail"] == "1 entries valid"

    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(200, json=_page_json("123", 1))
        )
        conf_sync = runner.invoke(app, ["--source", "confluence", "--format", "json"])
    assert conf_sync.exit_code == 0, conf_sync.output
    assert (tmp_path / "docs/conf/hello.md").is_file()
    preserved_index = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert "docs/local/overview.md" in preserved_index
    assert "docs/local/nested/runbook.md" in preserved_index
    preserved_bundle = (tmp_path / "llms-full.txt").read_text(encoding="utf-8")
    assert "> Document: `docs/local/overview.md`" in preserved_bundle
    assert "Deploy steps." in preserved_bundle


def test_doctor_error_reporting_for_collections_metadata_symlinks_and_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_symlink: Callable[[Path, Path], None],
) -> None:
    _clear_source_env(monkeypatch)

    # 1. collections-only failure + corrupt metadata reports manifest OK, metadata FAIL
    (tmp_path / "sources.yaml").write_text(
        "version: 1\ncollections:\n"
        '  - source: local\n    source_dir: "missing"\n    destination_dir: "docs/out"\n',
        encoding="utf-8",
    )
    (tmp_path / "metadata.yaml").write_text("version: 999\n", encoding="utf-8")
    col_fail = runner.invoke(app, ["--doctor", "--format", "json"])
    assert col_fail.exit_code == 2
    col_checks = {c["name"]: c for c in json.loads(col_fail.stdout)["checks"]}
    assert col_checks["manifest"]["ok"] is True
    assert col_checks["collections"]["ok"] is False
    assert col_checks["metadata"]["ok"] is False
    (tmp_path / "metadata.yaml").unlink()

    # 2. Mixed manifest + broken collections does not spuriously emit source:local OK
    (tmp_path / "sources.yaml").write_text(
        "version: 1\ndocuments:\n"
        f'  - url: "{URL_123}"\n    destination: "docs/a.md"\n'
        "collections:\n"
        '  - source: local\n    source_dir: "missing"\n    destination_dir: "docs/out"\n',
        encoding="utf-8",
    )
    mixed = runner.invoke(app, ["--doctor", "--format", "json"])
    assert mixed.exit_code == 2
    mixed_checks = {c["name"]: c for c in json.loads(mixed.stdout)["checks"]}
    assert mixed_checks["collections"]["ok"] is False
    assert "source:local" not in mixed_checks

    # 3. Symlink-escaping local entry fails under entries only (not mislabeled in local_files)
    outside = tmp_path.parent / f"{tmp_path.name}-outside.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    (tmp_path / "raw").mkdir()
    make_symlink(tmp_path / "raw/escape.md", outside)
    (tmp_path / "sources.yaml").write_text(
        "version: 1\ndocuments:\n"
        '  - source: local\n    path: "raw/escape.md"\n    destination: "docs/a.md"\n',
        encoding="utf-8",
    )
    sym = runner.invoke(app, ["--doctor", "--format", "json"])
    assert sym.exit_code == 2
    sym_checks = {c["name"]: c for c in json.loads(sym.stdout)["checks"]}
    assert sym_checks["entries"]["ok"] is False
    assert "escapes target root" in sym_checks["entries"]["detail"]
    assert "local_files" not in sym_checks

    # 4. --doctor with unmatched --only glob reports manifest FAIL and metadata OK
    no_match = runner.invoke(app, ["--doctor", "--only", "no-match/*.md", "--format", "json"])
    assert no_match.exit_code == 2
    no_match_checks = {c["name"]: c for c in json.loads(no_match.stdout)["checks"]}
    assert no_match_checks["manifest"]["ok"] is False
    assert no_match_checks["metadata"]["ok"] is True


def test_llms_full_txt_only_output_without_llms_txt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_source_env(monkeypatch)
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw/note.md").write_text("# Only Full\n\nBody text.\n", encoding="utf-8")
    (tmp_path / "sources.yaml").write_text(
        "version: 1\noutputs:\n"
        '  llms_full_txt: "llms-full.txt"\n'
        "documents:\n"
        '  - source: local\n    path: "raw/note.md"\n    destination: "docs/note.md"\n',
        encoding="utf-8",
    )
    res = runner.invoke(app, ["--format", "json"])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "llms-full.txt").is_file()
    assert not (tmp_path / "llms.txt").exists()


def _write_local_manifest_with_index(tmp_path: Path, *extra_docs: tuple[str, str]) -> None:
    (tmp_path / "raw").mkdir(exist_ok=True)
    (tmp_path / "raw/note.md").write_text("# Note\n\nBody text.\n", encoding="utf-8")
    docs = [("raw/note.md", "docs/note.md"), *extra_docs]
    entries = "".join(
        f'  - source: local\n    path: "{path}"\n    destination: "{dest}"\n' for path, dest in docs
    )
    (tmp_path / "sources.yaml").write_text(
        f'version: 1\noutputs:\n  llms_txt: "llms.txt"\ndocuments:\n{entries}',
        encoding="utf-8",
    )


def test_index_write_failure_still_prints_summary_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_source_env(monkeypatch)
    _write_local_manifest_with_index(tmp_path)
    (tmp_path / "llms.txt").mkdir()  # the index path cannot be read or written as a file

    res = runner.invoke(app)

    assert res.exit_code == 2, res.output
    assert "Sync summary" in res.stdout
    assert "CREATED" in res.stdout
    assert "Index not updated: Cannot read index file" in res.stdout
    assert (tmp_path / "docs/note.md").is_file()
    assert "docs/note.md" in (tmp_path / "metadata.yaml").read_text(encoding="utf-8")


def test_index_write_failure_does_not_hide_document_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_source_env(monkeypatch)
    _write_local_manifest_with_index(tmp_path, ("raw/gone.md", "docs/gone.md"))
    (tmp_path / "llms.txt").mkdir()

    res = runner.invoke(app, ["--format", "json"])

    assert res.exit_code == 1, res.output
    payload = json.loads(res.stdout)
    assert payload["totals"]["failed"] == 1
    assert payload["totals"]["created"] == 1
    assert payload["index_error"].startswith("Cannot read index file")


@pytest.mark.parametrize(
    ("status", "exit_code"),
    [
        (SyncStatus.CREATED, 0),
        (SyncStatus.UPDATED, 0),
        (SyncStatus.SKIPPED, 0),
        (SyncStatus.FAILED, 1),
    ],
)
def test_fetch_command_reports_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: SyncStatus, exit_code: int
) -> None:
    out = tmp_path / "MIG-001"
    seen: list[FetchOptions] = []

    def _fake_fetch(options: FetchOptions) -> FetchReport:
        seen.append(options)
        return FetchReport(
            DocumentResult(options.target, PurePosixPath("source.md"), status, "2 point(s)"),
            options.out,
            (Finding(FindingKind.CHECK, "Header"), Finding(FindingKind.CHANGED, "Cells")),
        )

    monkeypatch.setattr("docvendor.cli.run_fetch", _fake_fetch)
    args = ["fetch", URL_123, "--out", str(out)]

    table = runner.invoke(app, args)
    assert table.exit_code == exit_code, table.output
    assert status.value in table.stdout
    assert out.as_posix() in table.stdout
    assert "2 point(s)" in table.stdout

    as_json = runner.invoke(
        app,
        [*args, "--format", "json", "--force", "--use-system-ca", "--source-url", "https://x/y"],
    )
    assert as_json.exit_code == exit_code
    assert json.loads(as_json.stdout) == {
        "status": status.value,
        "url": URL_123,
        "output_dir": out.as_posix(),
        "message": "2 point(s)",
        "check_by_hand": ["Header"],
        "changed": ["Cells"],
    }
    assert seen == [
        FetchOptions(URL_123, out),
        FetchOptions(URL_123, out, source_url="https://x/y", force=True, use_system_ca=True),
    ]


@pytest.mark.parametrize(
    ("error", "exit_code", "message"),
    [
        (ConfigurationError("holds another document"), 2, "holds another document"),
        (KeyboardInterrupt(), 130, "Interrupted"),
    ],
)
def test_fetch_command_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    exit_code: int,
    message: str,
) -> None:
    def _stop(_options: FetchOptions) -> FetchReport:
        raise error

    monkeypatch.setattr("docvendor.cli.run_fetch", _stop)
    res = runner.invoke(app, ["fetch", URL_123, "--out", str(tmp_path), "--format", "json"])
    assert res.exit_code == exit_code
    payload = json.loads(res.stdout)
    assert (payload["ok"], payload["exit_code"]) == (False, exit_code)
    assert message in payload["error"]


@pytest.mark.parametrize("option", [["--force"], ["--only", "x"], ["--format", "json"]])
def test_sync_options_before_fetch_are_refused(
    monkeypatch: pytest.MonkeyPatch, option: list[str]
) -> None:
    def _unexpected(_options: object) -> None:
        raise AssertionError("must not run")

    monkeypatch.setattr("docvendor.cli.run_fetch", _unexpected)
    monkeypatch.setattr("docvendor.cli.run_sync", _unexpected)
    res = runner.invoke(app, [*option, "fetch", URL_123, "--out", "x"])
    assert res.exit_code == 2
    # Typer always colors errors on GitHub Actions, also inside an option name.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", res.output)
    assert f"{option[0]} must come after 'fetch'" in plain
