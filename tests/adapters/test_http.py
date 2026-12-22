"""Unit tests for shared HTTP retry, equal jitter, and Retry-After helpers."""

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
)
from docvendor.domain.errors import (
    ConfigurationError,
    DocumentNotFoundError,
    ExportError,
    RemoteDocumentError,
    SyncError,
)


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
    assert build_ssl_context(use_system_ca=False) is True
    ctx = build_ssl_context(use_system_ca=True)
    assert isinstance(ctx, truststore.SSLContext)

    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/missing-ca.pem")
    with pytest.raises(ConfigurationError, match="Invalid SSL_CERT_FILE"):
        build_ssl_context(use_system_ca=False)
    with pytest.raises(ConfigurationError, match="Invalid SSL_CERT_FILE"):
        build_ssl_context(use_system_ca=True)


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
