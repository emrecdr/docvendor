"""Runs the installed `cme` against a local HTTP server.

`fake_cme.py` cannot show how the real program behaves on a Windows console.
"""

import sys
from pathlib import Path, PurePosixPath

import pytest
import trustme
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    _run_cme,
    check_page_version,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings
from docvendor.adapters.validation import scrubbed_child_env
from docvendor.domain.errors import ExportError
from tests.confluence_server import TITLE, ConfluenceServer


def _export(
    server: ConfluenceServer, staging: Path, *, use_system_ca: bool, fail_on_missing: bool = False
) -> str:
    settings = ConfluenceSettings(base_url=server.url, auth_type="datacenter", pat=SecretStr("pat"))
    with cme_config_file(settings) as config_path:
        exporter = CmeExporter(
            resolve_cme_command(use_system_ca=use_system_ca),
            config_path,
            timeout_seconds=60,
            fail_on_missing_attachments=fail_on_missing,
        )
        staged = exporter.export(server.page_url, "123", staging, PurePosixPath("assets/123"))
    return staged.markdown_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("fail_on_missing", [False, True])
def test_real_cme_exports_with_a_windows_console_encoding(
    confluence: ConfluenceServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_on_missing: bool,
) -> None:
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")  # the usual Windows encoding
    if fail_on_missing:
        with pytest.raises(ExportError, match=r"assets/123/502\.png"):
            _export(confluence, tmp_path, use_system_ca=False, fail_on_missing=True)
        return
    markdown = _export(confluence, tmp_path, use_system_ca=False)
    assert f"# {TITLE}" in markdown
    assert "Body text" in markdown
    check_page_version(tmp_path, "123", "1")
    with pytest.raises(ExportError, match="cme read version 1 of the page"):
        check_page_version(tmp_path, "123", "2")


@pytest.mark.parametrize("use_system_ca", [False, True])
def test_cme_stops_when_it_does_not_trust_the_certificate(
    confluence_https: ConfluenceServer, tmp_path: Path, use_system_ca: bool
) -> None:
    """Without a limit, the library of cme tries again for ever, and shows nothing."""
    with pytest.raises(
        ExportError,
        match=r"does not trust the certificate.*SSLCertVerificationError.*SSL_CERT_FILE",
    ):
        _export(confluence_https, tmp_path, use_system_ca=use_system_ca)


def test_a_wrong_certificate_file_of_cme_is_named(
    confluence_https: ConfluenceServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cme uses its own variable instead of SSL_CERT_FILE."""
    other = tmp_path / "other.pem"
    trustme.CA().cert_pem.write_to_path(other)
    monkeypatch.setenv("CME_CONNECTION_CONFIG__CA_BUNDLE", str(other))
    with pytest.raises(ExportError, match="the file in CME_CONNECTION_CONFIG__CA_BUNDLE"):
        _export(confluence_https, tmp_path, use_system_ca=False)


@pytest.mark.parametrize("use_system_ca", [False, True])
def test_cme_trusts_the_certificate_file(
    confluence_https: ConfluenceServer,
    company_ca: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_system_ca: bool,
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(company_ca))
    assert "Body text" in _export(confluence_https, tmp_path, use_system_ca=use_system_ca)


@pytest.mark.usefixtures("company_ca")
def test_cme_stops_when_the_server_does_not_answer(tmp_path: Path) -> None:
    """cme then says that the credentials are wrong, so the message must have the cause too."""
    with ConfluenceServer() as closed_server:
        pass
    with pytest.raises(ExportError, match=r"code 1: ConnectionError.*Max retries exceeded"):
        _export(closed_server, tmp_path, use_system_ca=False)


@pytest.mark.parametrize(
    "paths",
    [
        ["/rest/api/content/123"],
        ["/rest/api/space/ENG"],
        ["/rest/api/space", "/rest/api/content/123"],  # already the first request of cme fails
    ],
)
def test_an_address_that_confluence_removed_is_named(
    confluence: ConfluenceServer, tmp_path: Path, paths: list[str]
) -> None:
    """cme itself says only that it could not access the page, or that the credentials are wrong."""
    confluence.errors.update(dict.fromkeys(paths, 410))
    with pytest.raises(
        ExportError,
        match=r"cme \d+\.\S+ .*removed.*\(HTTP 410 for /rest/api/.*uv tool upgrade docvendor",
    ) as caught:
        _export(confluence, tmp_path, use_system_ca=False)
    assert "credentials" not in str(caught.value)


@pytest.mark.parametrize("status", [403, 404])
def test_the_http_error_of_a_page_is_named(
    confluence: ConfluenceServer, tmp_path: Path, status: int
) -> None:
    confluence.errors["/rest/api/content/123"] = status
    with pytest.raises(
        ExportError, match=rf"did not create 123\.md: HTTP {status} for /rest/api/content/123$"
    ):
        _export(confluence, tmp_path, use_system_ca=False)


@pytest.mark.parametrize("use_system_ca", [False, True])
def test_cme_uses_the_certificates_of_the_computer(tmp_path: Path, use_system_ca: bool) -> None:
    """A test cannot add a certificate to the computer, so this checks which library cme uses."""
    module, *options = resolve_cme_command(use_system_ca=use_system_ca)[3:]
    code = (
        f"import ssl, sys\nfrom {module} import main\nsys.argv[1:] = {[*options, 'version']}\n"
        "try: main()\nexcept SystemExit: pass\nprint(ssl.SSLContext.__module__)"
    )
    env = {**scrubbed_child_env(), "CME_CONFIG_PATH": str(tmp_path / "app_data.json")}
    done = _run_cme([sys.executable, "-c", code], env, timeout_seconds=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split()[-1].startswith("truststore") is use_system_ca
