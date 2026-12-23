"""Fixtures shared by all test modules."""

import ssl
import sys
from collections.abc import Callable, Generator
from pathlib import Path

import pytest
import trustme

from tests.confluence_server import ConfluenceServer, running_server

FAKE_CME = Path(__file__).parent / "adapters" / "confluence" / "fake_cme.py"


@pytest.fixture
def make_symlink() -> Callable[[Path, Path], None]:
    """Return ``make_symlink(link, target)``; skip the test when the OS refuses symlinks."""

    def _make(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError) as exc:  # e.g. Windows without Developer Mode
            pytest.skip(f"cannot create symlinks here: {exc}")

    return _make


@pytest.fixture
def confluence() -> Generator[ConfluenceServer]:
    with running_server() as server:
        yield server


@pytest.fixture
def company_ca(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the certificate file of a company. No program trusts it without a setting."""
    for name in ("SSL_CERT_FILE", "DOCVENDOR_USE_SYSTEM_CA", "CME_CONNECTION_CONFIG__CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CME_CONNECTION_CONFIG__BACKOFF_FACTOR", "0")  # do not wait between tries
    return tmp_path_factory.mktemp("ca") / "company.pem"


@pytest.fixture
def confluence_https(company_ca: Path) -> Generator[ConfluenceServer]:
    """A server whose certificate comes from `company_ca`."""
    ca = trustme.CA()
    ca.cert_pem.write_to_path(company_ca)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("127.0.0.1").configure_cert(tls)
    with running_server(tls) as server:
        yield server


@pytest.fixture
def confluence_cloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Work in an empty folder, with settings for a Confluence Cloud site and the fake `cme`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONFLUENCE_BASE_URL", "https://company.atlassian.net")
    monkeypatch.setenv("CONFLUENCE_AUTH_TYPE", "cloud")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "bot@example.com")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "token-value")
    monkeypatch.delenv("CONFLUENCE_PAT", raising=False)
    monkeypatch.delenv("CME_CONFIG_PATH", raising=False)
    monkeypatch.setattr(
        "docvendor.adapters.sources.confluence.source.resolve_cme_command",
        lambda **_: [sys.executable, str(FAKE_CME)],
    )
