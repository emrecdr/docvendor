"""Unit tests for shared HTTP retry, equal jitter, and Retry-After helpers."""

import ssl
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
import truststore

from docvendor.adapters.http import (
    MAX_RETRY_AFTER_SECONDS,
    backoff_seconds,
    build_ssl_context,
    ensure_ok_response,
    get_with_retries,
    parse_retry_after,
    ssl_cert_file,
    trusts_system_ca,
    untrusted_certificate_message,
)
from docvendor.domain.errors import (
    ConfigurationError,
    DocumentNotFoundError,
    ExportError,
    RemoteDocumentError,
    SyncError,
)
from tests.confluence_server import ConfluenceServer


def test_backoff_seconds_equal_jitter_bounds() -> None:
    assert backoff_seconds(0, jitter=lambda: 0.0) == 0.5
    assert backoff_seconds(0, jitter=lambda: 1.0) == 1.0
    assert backoff_seconds(2, jitter=lambda: 0.0) == 2.0
    assert backoff_seconds(2, jitter=lambda: 0.5) == 3.0
    assert backoff_seconds(2, jitter=lambda: 1.0) == 4.0


def test_parse_retry_after_integer_and_http_date() -> None:
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)

    resp_int = httpx.Response(429, headers={"Retry-After": "12"})
    assert parse_retry_after(resp_int, now=lambda: now) == 12.0

    resp_capped = httpx.Response(429, headers={"Retry-After": "999"})
    assert parse_retry_after(resp_capped, now=lambda: now) == MAX_RETRY_AFTER_SECONDS

    resp_future_date = httpx.Response(429, headers={"Retry-After": "Fri, 11 Dec 2026 12:00:15 GMT"})
    assert parse_retry_after(resp_future_date, now=lambda: now) == 15.0

    resp_past_date = httpx.Response(429, headers={"Retry-After": "Fri, 11 Dec 2026 11:59:00 GMT"})
    assert parse_retry_after(resp_past_date, now=lambda: now) == 0.0

    resp_bad = httpx.Response(429, headers={"Retry-After": "not-a-date"})
    assert parse_retry_after(resp_bad, now=lambda: now) is None


def test_get_with_retries_handles_500_and_transport_error() -> None:
    sleeps: list[float] = []
    with respx.mock() as mock:
        mock.get("https://example.invalid/item").mock(return_value=httpx.Response(500))
        with httpx.Client() as client:
            resp = get_with_retries(
                client,
                "https://example.invalid/item",
                max_retries=2,
                sleep=sleeps.append,
                jitter=lambda: 1.0,
                error_cls=RemoteDocumentError,
            )
    assert resp.status_code == 500
    assert sleeps == [1.0, 2.0]

    sleeps_net: list[float] = []
    with respx.mock() as mock:
        mock.get("https://example.invalid/item").mock(side_effect=httpx.ConnectError("down"))
        with (
            httpx.Client() as client,
            pytest.raises(RemoteDocumentError, match="network error"),
        ):
            get_with_retries(
                client,
                "https://example.invalid/item",
                max_retries=1,
                sleep=sleeps_net.append,
                jitter=lambda: 0.0,
                error_cls=RemoteDocumentError,
            )
    assert sleeps_net == [0.5]


def test_build_ssl_context(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # isolate from a developer's .env
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "false")
    assert build_ssl_context(use_system_ca=False) is True
    ctx = build_ssl_context(use_system_ca=True)
    assert isinstance(ctx, truststore.SSLContext)

    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/missing-ca.pem")
    with pytest.raises(ConfigurationError, match="Invalid SSL_CERT_FILE"):
        build_ssl_context(use_system_ca=False)
    with pytest.raises(ConfigurationError, match="Invalid SSL_CERT_FILE"):
        build_ssl_context(use_system_ca=True)


def test_the_certificates_of_the_computer_are_trusted_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOCVENDOR_USE_SYSTEM_CA", raising=False)
    assert trusts_system_ca(forced=False)
    Path(".env").write_text("DOCVENDOR_USE_SYSTEM_CA=false\n", encoding="utf-8")
    assert not trusts_system_ca(forced=False)
    assert trusts_system_ca(forced=True)
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "true")
    assert trusts_system_ca(forced=False)
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "")
    assert not trusts_system_ca(forced=False)  # an empty value is no value
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "maybe")
    with pytest.raises(ConfigurationError, match="DOCVENDOR_USE_SYSTEM_CA"):
        trusts_system_ca(forced=False)


@pytest.mark.parametrize("use_system_ca", [False, True])
def test_an_unknown_certificate_gives_advice_at_once(
    confluence_https: ConfluenceServer,
    company_ca: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_system_ca: bool,
) -> None:
    def _no_wait(_seconds: float) -> None:
        raise AssertionError("another try cannot help")

    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "false")
    url = f"{confluence_https.url}/rest/api/content/123"
    with (
        httpx.Client(verify=build_ssl_context(use_system_ca=use_system_ca)) as client,
        pytest.raises(RemoteDocumentError, match=r"does not trust the certificate.*SSL_CERT_FILE"),
    ):
        get_with_retries(client, url, sleep=_no_wait, error_cls=RemoteDocumentError)

    monkeypatch.setenv("SSL_CERT_FILE", str(company_ca))
    with httpx.Client(verify=build_ssl_context(use_system_ca=use_system_ca)) as client:
        assert get_with_retries(client, url, error_cls=RemoteDocumentError).status_code == 200


def test_the_advice_fits_the_settings(
    company_ca: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rules of an operating system are stricter than those for a certificate file."""
    monkeypatch.chdir(tmp_path)
    assert "set SSL_CERT_FILE to a PEM file" in untrusted_certificate_message("expired")
    monkeypatch.setenv("SSL_CERT_FILE", str(company_ca))
    message = untrusted_certificate_message("expired")
    assert "(expired)" in message
    assert "the file in SSL_CERT_FILE" in message
    assert "DOCVENDOR_USE_SYSTEM_CA=false" in message
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "false")
    assert "DOCVENDOR_USE_SYSTEM_CA" not in untrusted_certificate_message("expired")


def test_a_computer_without_certificates_uses_the_list_of_httpx(
    confluence_https: ConfluenceServer, company_ca: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A small container can have no certificates. An explicit choice excludes the list."""
    monkeypatch.setattr("certifi.where", lambda: str(company_ca))
    with httpx.Client(verify=build_ssl_context()) as client:
        assert client.get(confluence_https.url).status_code == 200
    explicit = [build_ssl_context(use_system_ca=True)]
    monkeypatch.setenv("DOCVENDOR_USE_SYSTEM_CA", "true")
    explicit.append(build_ssl_context())
    for context in explicit:
        with httpx.Client(verify=context) as client, pytest.raises(httpx.ConnectError):
            client.get(confluence_https.url)


@pytest.mark.usefixtures("company_ca")
def test_a_file_with_only_an_intermediate_certificate_is_enough() -> None:
    """Python allows this for a certificate file, but not for the context of truststore."""
    context = build_ssl_context()
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN


def test_ssl_cert_file_reads_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    assert ssl_cert_file() is None
    (tmp_path / ".env").write_text("SSL_CERT_FILE=/nonexistent/dotenv-ca.pem\n", encoding="utf-8")
    assert ssl_cert_file() == "/nonexistent/dotenv-ca.pem"
    with pytest.raises(ConfigurationError, match=r"dotenv-ca\.pem"):
        build_ssl_context(use_system_ca=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/env-ca.pem")
    assert ssl_cert_file() == "/nonexistent/env-ca.pem"


def test_ensure_ok_response() -> None:
    ok_resp = httpx.Response(200, content=b"ok")
    assert (
        ensure_ok_response(
            ok_resp,
            status_messages={404: "missing"},
            redirect_hint="check URL",
            error_cls=RemoteDocumentError,
        )
        is ok_resp
    )

    with pytest.raises(RemoteDocumentError, match="Unexpected HTTP redirect \\(302\\); check URL"):
        ensure_ok_response(
            httpx.Response(302),
            status_messages={404: "missing"},
            redirect_hint="check URL",
            error_cls=RemoteDocumentError,
        )

    with pytest.raises(RemoteDocumentError, match="missing"):
        ensure_ok_response(
            httpx.Response(404),
            status_messages={404: "missing"},
            redirect_hint="check URL",
            error_cls=RemoteDocumentError,
        )

    with pytest.raises(RemoteDocumentError, match="HTTP 418: unexpected response"):
        ensure_ok_response(
            httpx.Response(418),
            status_messages={404: "missing"},
            redirect_hint="check URL",
            error_cls=RemoteDocumentError,
        )


def test_only_a_missing_document_is_not_found() -> None:
    def _error(status_code: int, error_cls: type[SyncError]) -> type[BaseException]:
        with pytest.raises(error_cls) as raised:
            ensure_ok_response(
                httpx.Response(status_code),
                status_messages={},
                redirect_hint="",
                error_cls=error_cls,
            )
        return raised.type

    assert _error(404, RemoteDocumentError) is DocumentNotFoundError
    assert _error(403, RemoteDocumentError) is RemoteDocumentError
    assert _error(404, ExportError) is ExportError


@pytest.mark.parametrize("error", [httpx.InvalidURL("URL too long"), httpx.DecodingError("gzip")])
def test_a_request_that_cannot_work_is_not_repeated(error: Exception) -> None:
    calls = []

    def _fail(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise error

    client = httpx.Client(transport=httpx.MockTransport(_fail))
    with pytest.raises(RemoteDocumentError, match=str(error)):
        get_with_retries(client, "https://example.com/", error_cls=RemoteDocumentError)
    assert len(calls) == 1
