"""Unit tests for cme exporter wrapper and config file generator."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
from confluence_markdown_exporter.utils.lockfile import (
    AttachmentEntry,
    ConfluenceLock,
    OrgEntry,
    PageEntry,
    SpaceEntry,
)
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    _check_attachments_downloaded,
    _error_text,
    _failure,
    check_cme_starts,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import AttachmentsExportMode

FAKE_CME = Path(__file__).with_name("fake_cme.py")
BASE = "https://company.atlassian.net"


def test_cme_exporter_ok_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "secret-confluence")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "secret-ado")
    monkeypatch.setenv("CME_EXPORT__INCLUDE_TOC", "true")
    monkeypatch.setenv("CME_EXPORT__EMBED_IMAGES", "true")
    monkeypatch.setenv("CME_EXPORT__LOCKFILE_NAME", "elsewhere.json")

    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter(
        [sys.executable, str(FAKE_CME)],
        cfg,
        attachments_export=AttachmentsExportMode.DISABLED,
    )
    staged = exporter.export(
        f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
        "123",
        staging,
        PurePosixPath("assets/123"),
    )

    assert staged.markdown_file == staging / "123.md"
    assert "assets/123/img.png" in staged.markdown_file.read_text(encoding="utf-8")
    assert staged.assets_dir == staging / "assets/123"
    assert (staged.assets_dir / "img.png").is_file()

    env = json.loads((staging / "env.json").read_text(encoding="utf-8"))
    assert env["CME_EXPORT__SKIP_UNCHANGED"] == "false"
    assert env["CME_EXPORT__ENABLE_JIRA_ENRICHMENT"] == "false"
    assert env["CME_EXPORT__PAGE_HREF"] == "relative"
    assert env["CME_EXPORT__PAGE_HREF_RELATIVE_ONLY_IF_ANCESTOR_OF"] == "0"
    assert env["CME_EXPORT__PAGE_PROPERTIES_FORMAT"] == "table"
    assert env["CME_EXPORT__PAGE_PROPERTIES_REPORT_FORMAT"] == "frozen"
    assert env["CME_EXPORT__INCLUDE_DOCUMENT_TITLE"] == "true"
    assert env["CME_EXPORT__COMMENTS_EXPORT"] == "none"
    assert env["CME_EXPORT__PAGE_METADATA_IN_FRONTMATTER"] == "false"
    assert env["CME_EXPORT__CONFLUENCE_URL_IN_FRONTMATTER"] == "none"
    assert env["CME_EXPORT__ATTACHMENT_HREF"] == "relative"
    assert env["CME_EXPORT__PAGE_BREADCRUMBS"] == "false"
    assert env["CME_EXPORT__TABLE_COLUMN_WIDTH"] == "compact"
    assert env["CME_EXPORT__EMBED_IMAGES"] == "false"  # forced off despite env override
    assert env["CME_EXPORT__INCLUDE_TOC"] == "true"  # setdefault honors explicit user opt-in
    assert env["CME_EXPORT__ATTACHMENTS_EXPORT"] == "disabled"
    assert env["CME_CONNECTION_CONFIG__MAX_WORKERS"] == "4"
    assert env["CME_EXPORT__LOCKFILE_NAME"] == "confluence-lock.json"  # owned: user value ignored
    assert "CONFLUENCE_API_TOKEN" not in env
    assert "AZURE_DEVOPS_PAT" not in env
    assert env["CME_CONFIG_PATH"] == str(cfg)


def test_cme_exporter_replaces_dead_links_when_attachments_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "disabled_attachments")
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter(
        [sys.executable, str(FAKE_CME)],
        cfg,
        attachments_export=AttachmentsExportMode.DISABLED,
    )
    staged = exporter.export(
        f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
        "123",
        staging,
        PurePosixPath("assets/123"),
    )

    assert staged.assets_dir is None
    content = staged.markdown_file.read_text(encoding="utf-8")
    assert "[Image omitted: Arch]\n" in content
    assert "[Image omitted]\n" in content
    assert "[Attachment omitted: Spec]\n" in content
    assert "[Attachment omitted]\n" in content
    assert "[External](https://example.com/assets/123/doc.pdf)\n" in content
    assert "Inline: `![keep](assets/123/img.png)`\n" in content
    assert "```markdown\n![fence](assets/123/img.png)\n```" in content


@pytest.mark.parametrize("exit_code", ["0", "1"])
def test_cme_exporter_fails_when_an_attempted_attachment_download_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: str
) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "missing_attachments")
    monkeypatch.setenv("FAKE_CME_EXIT_CODE", exit_code)
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()
    exporter = CmeExporter([sys.executable, str(FAKE_CME)], cfg)

    with pytest.raises(ExportError, match=r"could not download 2 attachment\(s\)") as exc_info:
        exporter.export(
            f"{BASE}/wiki/spaces/ENG/pages/123/Hello",
            "123",
            staging,
            PurePosixPath("assets/123"),
        )

    message = str(exc_info.value)
    assert "assets/123/gone.png" in message
    assert "assets/123/spec.pdf" in message
    # Downloaded, never attempted (cme's selection missed it), or outside the page's folder.
    for unchecked in ("arch.png", "unselected.png", "elsewhere"):
        assert unchecked not in message


@pytest.mark.parametrize("exit_code", ["0", "1"])
def test_cme_exporter_can_keep_a_page_without_all_its_attachments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: str
) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "missing_attachments")
    monkeypatch.setenv("FAKE_CME_EXIT_CODE", exit_code)
    exporter = CmeExporter(
        [sys.executable, str(FAKE_CME)], tmp_path / "cfg.json", fail_on_missing_attachments=False
    )

    staged = exporter.export(f"{BASE}/pages/123", "123", tmp_path, PurePosixPath("assets/123"))

    assert staged.markdown_file.is_file()
    assert [path.name for path in (tmp_path / "assets/123").iterdir()] == ["arch.png"]


def test_cme_exporter_fails_on_an_exit_code_that_no_attachment_explains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CME_EXIT_CODE", "1")
    exporter = CmeExporter(
        [sys.executable, str(FAKE_CME)], tmp_path / "cfg.json", fail_on_missing_attachments=False
    )

    with pytest.raises(ExportError, match="exited with code 1"):
        exporter.export(f"{BASE}/pages/123", "123", tmp_path, PurePosixPath("assets/123"))


def _lockfile_with(*paths: str) -> str:
    """Build a lockfile with cme's own models, so a format change in cme fails here."""
    attachments = {f"att{n}": AttachmentEntry(version=1, path=p) for n, p in enumerate(paths)}
    page = PageEntry(title="T", version=1, export_path="123.md", attachments=attachments)
    lock = ConfluenceLock(orgs={BASE: OrgEntry(spaces={"ENG": SpaceEntry(pages={"123": page})})})
    return json.dumps(lock.model_dump())


def test_attachment_check_reads_cme_lockfile_and_shortens_long_lists(tmp_path: Path) -> None:
    too_long = "x" * 5000  # Path.is_file() raises OSError for this instead of returning False
    paths = [f"assets/123/{name}.png" for name in ("a", "b", "c", "d", "e", too_long)]
    (tmp_path / "confluence-lock.json").write_text(_lockfile_with(*paths), encoding="utf-8")

    with pytest.raises(ExportError, match=r"6 attachment\(s\).*\(\+1 more\)"):
        _check_attachments_downloaded(tmp_path, PurePosixPath("assets/123"))


def test_attachment_check_still_runs_when_an_entry_omits_attachments(tmp_path: Path) -> None:
    # cme's models default every level to {}; a page without "attachments" must not make the
    # whole lockfile unreadable and hide another page's failed download.
    lock = {
        "orgs": {
            BASE: {
                "spaces": {
                    "ENG": {
                        "pages": {
                            "123": {"attachments": {"a": {"path": "assets/123/gone.png"}}},
                            "456": {},
                        }
                    }
                }
            }
        }
    }
    (tmp_path / "confluence-lock.json").write_text(json.dumps(lock), encoding="utf-8")

    with pytest.raises(ExportError, match=r"1 attachment\(s\): assets/123/gone\.png"):
        _check_attachments_downloaded(tmp_path, PurePosixPath("assets/123"))


@pytest.mark.parametrize("lockfile_text", [None, "not json", '{"orgs": []}'])
def test_attachment_check_warns_without_a_readable_lockfile(
    tmp_path: Path, lockfile_text: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    if lockfile_text is not None:
        (tmp_path / "confluence-lock.json").write_text(lockfile_text, encoding="utf-8")

    _check_attachments_downloaded(tmp_path, PurePosixPath("assets/123"))  # does not raise

    assert "Cannot check if all attachments in assets/123 were saved" in caplog.text


def test_cme_exporter_fail_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "fail")
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter([sys.executable, str(FAKE_CME)], cfg)
    with pytest.raises(ExportError, match=r"code 3.*boom"):
        exporter.export(f"{BASE}/pages/1", "1", staging, PurePosixPath("assets/1"))


def test_cme_exporter_nofile_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "nofile")
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter([sys.executable, str(FAKE_CME)], cfg)
    with pytest.raises(ExportError, match=r"did not create 1\.md: .*no reason.*--verbose"):
        exporter.export(f"{BASE}/pages/1", "1", staging, PurePosixPath("assets/1"))


def test_cme_exporter_missing_binary(tmp_path: Path) -> None:
    cfg = tmp_path / "app_data.json"
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter(["/nonexistent/cme"], cfg)
    with pytest.raises(ExportError, match="cannot run cme"):
        exporter.export(f"{BASE}/pages/1", "1", staging, PurePosixPath("assets/1"))


def test_cme_exporter_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CME_MODE", "sleep")
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    exporter = CmeExporter([sys.executable, str(FAKE_CME)], cfg, timeout_seconds=0.2)
    with pytest.raises(ExportError, match="cannot run cme"):
        exporter.export(f"{BASE}/pages/1", "1", staging, PurePosixPath("assets/1"))


def test_cme_config_file_cloud_and_datacenter(tmp_path: Path) -> None:
    cloud = ConfluenceSettings(
        base_url=BASE,
        auth_type="cloud",
        username="bot@example.com",
        api_token=SecretStr("tok"),
    )
    with cme_config_file(cloud) as path:
        captured = path
        if os.name == "posix":  # on Windows the user's private temp folder protects the file
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "auth": {"confluence": {BASE: {"username": "bot@example.com", "api_token": "tok"}}}
        }
    assert not captured.exists()

    dc = ConfluenceSettings(
        base_url=BASE,
        auth_type="datacenter",
        pat=SecretStr("pat-tok"),
    )
    with cme_config_file(dc) as path:
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "auth": {"confluence": {BASE: {"pat": "pat-tok"}}}
        }

    existing = tmp_path / "existing.json"
    existing.write_text("{}", encoding="utf-8")
    with cme_config_file(
        ConfluenceSettings(
            base_url=BASE,
            auth_type="datacenter",
            pat=SecretStr("p"),
            cme_config_path=existing,
        )
    ) as path:
        assert path == existing

    missing = tmp_path / "missing.json"
    with (
        pytest.raises(ConfigurationError, match="CME_CONFIG_PATH does not exist"),
        cme_config_file(
            ConfluenceSettings(
                base_url=BASE,
                auth_type="datacenter",
                pat=SecretStr("p"),
                cme_config_path=missing,
            )
        ),
    ):
        pass


def test_check_cme_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = [sys.executable, str(FAKE_CME)]
    config = tmp_path / "app_data.json"
    check_cme_starts(fake, config)

    with pytest.raises(ConfigurationError, match=r"cme cannot start .*uv sync"):
        check_cme_starts([str(tmp_path / "deleted-python")], config)

    monkeypatch.setenv("FAKE_CME_MODE", "fail")
    with pytest.raises(ConfigurationError, match=r"exit code 3: boom.*uv sync"):
        check_cme_starts(fake, config)

    monkeypatch.setenv("FAKE_CME_MODE", "sleep")
    with pytest.raises(ConfigurationError, match=r"timed out.*uv sync"):
        check_cme_starts(fake, config, timeout_seconds=0.2)


def test_check_cme_starts_leaves_the_home_folder_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    check_cme_starts(resolve_cme_command(use_system_ca=True), tmp_path / "app_data.json")
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("corner", ["╯", "┘"])
def test_the_cause_comes_before_the_error_of_cme(corner: str) -> None:
    stdout = f"╭──╮\n│ x = 1 │\n╰──{corner}\nConnectionError: refused\n   by the server\n"
    completed = subprocess.CompletedProcess(["cme"], 1, stdout, "Error: credentials\n")
    assert _error_text(completed) == "ConnectionError: refused by the server; Error: credentials"


def test_the_advice_for_a_removed_address_keeps_the_other_cause() -> None:
    """cme can go on after HTTP 410, and then stop for another reason."""
    stdout = "╭──╮\n│ x = 1 │\n╰──╯\nOSError: No space left on device\n"
    stderr = "HTTP 410 for /rest/api/space/ENG\nError: credentials\n"
    message = str(_failure(subprocess.CompletedProcess(["cme"], 1, stdout, stderr), "cme failed"))
    assert "uv tool upgrade docvendor" in message
    assert message.endswith("OSError: No space left on device")


def test_a_missing_cme_is_a_user_error(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_cme_command(use_system_ca=False)[0] == sys.executable
    monkeypatch.setattr(
        "docvendor.adapters.sources.confluence.cme_exporter.entry_points", lambda **_: ()
    )
    with pytest.raises(ConfigurationError, match="uv sync"):
        resolve_cme_command(use_system_ca=False)


def test_cme_exporter_forwards_ssl_cert_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "app_data.json"
    cfg.write_text("{}", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()

    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/corp-ca.pem")
    monkeypatch.delenv("CME_CONNECTION_CONFIG__CA_BUNDLE", raising=False)
    exporter = CmeExporter([sys.executable, str(FAKE_CME)], cfg)
    exporter.export(f"{BASE}/wiki/spaces/ENG/pages/123/Hello", "123", staging, PurePosixPath("a/1"))
    env = json.loads((staging / "env.json").read_text(encoding="utf-8"))
    assert env["CME_CONNECTION_CONFIG__CA_BUNDLE"] == "/etc/ssl/corp-ca.pem"

    monkeypatch.setenv("CME_CONNECTION_CONFIG__CA_BUNDLE", "/custom/override.pem")
    exporter.export(f"{BASE}/wiki/spaces/ENG/pages/123/Hello", "123", staging, PurePosixPath("a/1"))
    env2 = json.loads((staging / "env.json").read_text(encoding="utf-8"))
    assert env2["CME_CONNECTION_CONFIG__CA_BUNDLE"] == "/custom/override.pem"
