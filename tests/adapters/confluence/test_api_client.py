"""Unit tests for Confluence REST API heartbeat client."""

from datetime import UTC, datetime

import httpx
import pytest
import respx
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.api_client import (
    ConfluenceApiClient,
    create_http_client,
)
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings
from docvendor.adapters.sources.confluence.url_parser import PageIdRef, SpaceTitleRef
from docvendor.domain.errors import RemoteDocumentError

BASE = "https://company.atlassian.net"


def test_cloud_get_page_by_id() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "123",
                    "title": "T",
                    "version": {"number": 14, "createdAt": "2026-12-10T14:22:11.000Z"},
                },
            )
        )
        with httpx.Client(base_url=BASE) as client:
            remote = ConfluenceApiClient(client, "cloud").get_page(PageIdRef("123"))

    assert remote.document_id == "123"
    assert remote.title == "T"
    assert remote.revision == "14"
    assert remote.last_modified == datetime(2026, 12, 10, 14, 22, 11, tzinfo=UTC)


def test_datacenter_get_page_by_id_converts_timezone() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get("/rest/api/content/123", params={"expand": "version"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "123",
                    "title": "T",
                    "version": {"number": 7, "when": "2026-12-10T15:22:11.000+01:00"},
                },
            )
        )
        with httpx.Client(base_url=BASE) as client:
            remote = ConfluenceApiClient(client, "datacenter").get_page(PageIdRef("123"))

    assert remote.revision == "7"
    assert remote.last_modified == datetime(2026, 12, 10, 14, 22, 11, tzinfo=UTC)


def test_datacenter_get_page_by_title_found_and_not_found() -> None:
    with respx.mock(base_url=BASE) as mock:
        route = mock.get(
            "/rest/api/content",
            params={
                "spaceKey": "ENG",
                "title": "My Page",
                "type": "page",
                "expand": "version",
            },
        ).mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "45",
                                "title": "My Page",
                                "version": {
                                    "number": 3,
                                    "when": "2026-12-10T14:22:11.000Z",
                                },
                            }
                        ]
                    },
                ),
                httpx.Response(200, json={"results": []}),
            ]
        )
        with httpx.Client(base_url=BASE) as client:
            api = ConfluenceApiClient(client, "datacenter")
            found = api.get_page(SpaceTitleRef("ENG", "My Page"))
            assert found.document_id == "45"
            with pytest.raises(RemoteDocumentError, match="not found"):
                api.get_page(SpaceTitleRef("ENG", "My Page"))
        assert route.call_count == 2


def test_cloud_rejects_space_title_ref() -> None:
    with (
        httpx.Client(base_url=BASE) as client,
        pytest.raises(RemoteDocumentError, match=r"/display/"),
    ):
        ConfluenceApiClient(client, "cloud").get_page(SpaceTitleRef("ENG", "Page"))


@pytest.mark.parametrize("status_code", [401, 403, 404])
def test_non_retryable_status_codes(status_code: int) -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/123").mock(return_value=httpx.Response(status_code))
        with (
            httpx.Client(base_url=BASE) as client,
            pytest.raises(RemoteDocumentError, match=f"HTTP {status_code}"),
        ):
            ConfluenceApiClient(client, "cloud", sleep=sleeps.append).get_page(PageIdRef("123"))

    assert route.call_count == 1
    assert sleeps == []


def test_retries_on_503_then_succeeds() -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(
                    200,
                    json={
                        "id": "123",
                        "title": "T",
                        "version": {"number": 1, "createdAt": "2026-12-10T14:22:11Z"},
                    },
                ),
            ]
        )
        with httpx.Client(base_url=BASE) as client:
            remote = ConfluenceApiClient(
                client, "cloud", sleep=sleeps.append, jitter=lambda: 1.0
            ).get_page(PageIdRef("123"))

    assert remote.document_id == "123"
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]


def test_retries_on_429_respects_retry_after() -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(
                    200,
                    json={
                        "id": "123",
                        "title": "T",
                        "version": {"number": 1, "createdAt": "2026-12-10T14:22:11Z"},
                    },
                ),
            ]
        )
        with httpx.Client(base_url=BASE) as client:
            ConfluenceApiClient(client, "cloud", sleep=sleeps.append).get_page(PageIdRef("123"))

    assert sleeps == [7.0]


def test_500_exhausts_retries() -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/123").mock(return_value=httpx.Response(500))
        with (
            httpx.Client(base_url=BASE) as client,
            pytest.raises(RemoteDocumentError, match="HTTP 500"),
        ):
            ConfluenceApiClient(client, "cloud", sleep=sleeps.append, jitter=lambda: 1.0).get_page(
                PageIdRef("123")
            )

    assert route.call_count == 4
    assert sleeps == [1.0, 2.0, 4.0]


def test_transport_error_exhausts_retries() -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/123").mock(side_effect=httpx.ConnectError("boom"))
        with (
            httpx.Client(base_url=BASE) as client,
            pytest.raises(RemoteDocumentError, match="network error"),
        ):
            ConfluenceApiClient(client, "cloud", sleep=sleeps.append, jitter=lambda: 1.0).get_page(
                PageIdRef("123")
            )

    assert route.call_count == 4
    assert sleeps == [1.0, 2.0, 4.0]


def test_unexpected_json_shape_and_invalid_json() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get("/wiki/api/v2/pages/123").mock(
            side_effect=[
                httpx.Response(200, json={"wrong": "shape"}),
                httpx.Response(200, text="not-json"),
            ]
        )
        with httpx.Client(base_url=BASE) as client:
            api = ConfluenceApiClient(client, "cloud")
            with pytest.raises(RemoteDocumentError, match="unexpected response format"):
                api.get_page(PageIdRef("123"))
            with pytest.raises(RemoteDocumentError, match="invalid JSON"):
                api.get_page(PageIdRef("123"))


def test_create_http_client_sets_auth_headers() -> None:
    cloud_settings = ConfluenceSettings(
        base_url=BASE,
        auth_type="cloud",
        username="bot@example.com",
        api_token=SecretStr("secret-token"),
    )
    dc_settings = ConfluenceSettings(
        base_url=BASE,
        auth_type="datacenter",
        pat=SecretStr("pat-token"),
    )

    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/1").mock(return_value=httpx.Response(200, json={}))
        with create_http_client(cloud_settings) as client:
            client.get("/wiki/api/v2/pages/1")
        assert route.calls[0].request.headers["Authorization"].startswith("Basic ")

        with create_http_client(dc_settings) as client:
            client.get("/wiki/api/v2/pages/1")
        assert route.calls[1].request.headers["Authorization"] == "Bearer pat-token"


def test_redirect_302_raises_without_retrying() -> None:
    sleeps: list[float] = []
    with respx.mock(base_url=BASE) as mock:
        route = mock.get("/wiki/api/v2/pages/123").mock(
            return_value=httpx.Response(302, headers={"Location": "https://sso.example/login"})
        )
        with (
            httpx.Client(base_url=BASE, follow_redirects=False) as client,
            pytest.raises(RemoteDocumentError, match="Unexpected HTTP redirect"),
        ):
            ConfluenceApiClient(client, "cloud", sleep=sleeps.append).get_page(PageIdRef("123"))

    assert route.call_count == 1
    assert sleeps == []
