"""Unit tests for Confluence REST API heartbeat client."""

from datetime import UTC, datetime

import httpx
import pytest
import respx
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.api_client import (
    ConfluenceApiClient,
    PageAttachment,
    create_http_client,
)
from docvendor.adapters.sources.confluence.settings import AuthType, ConfluenceSettings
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


@pytest.mark.parametrize(("auth_type", "has_hint"), [("cloud", True), ("datacenter", False)])
@pytest.mark.parametrize(
    "answer",
    [httpx.Response(401), httpx.Response(200, json={"type": "anonymous", "displayName": "A"})],
)
def test_a_refused_sign_in_names_the_right_kind_of_token(
    answer: httpx.Response, auth_type: AuthType, has_hint: bool
) -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get(path__regex=r"/rest/api/user/current$").mock(return_value=answer)
        with httpx.Client(base_url=BASE) as client, pytest.raises(RemoteDocumentError) as error:
            ConfluenceApiClient(client, auth_type).get_user_name()
    assert ("without scopes" in str(error.value)) is has_hint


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


CLOUD_PAGE = "/wiki/api/v2/pages/123"
DATA_CENTER_PAGE = "/rest/api/content/123"


def test_cloud_report_requests() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get(CLOUD_PAGE, params={"body-format": "storage"}).respond(
            json={"id": "123", "body": {"storage": {"value": "<p>stored</p>"}}}
        )
        mock.get(f"{CLOUD_PAGE}/attachments").respond(
            json={"results": [{"id": "att7", "fileId": "f-7", "title": "flow.png"}], "_links": {}}
        )
        mock.get(f"{CLOUD_PAGE}/footer-comments").respond(
            json={"results": [{"id": "1"}, {"id": "2"}]}
        )
        mock.get(f"{CLOUD_PAGE}/inline-comments").respond(json={"results": [{"id": "3"}]})
        with httpx.Client(base_url=BASE) as client:
            api = ConfluenceApiClient(client, "cloud")
            assert api.get_storage_body("123") == "<p>stored</p>"
            assert api.list_attachments("123") == (PageAttachment("att7", "f-7", "flow.png"),)
            assert api.count_comments("123") == 3


def test_data_center_report_requests() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get(DATA_CENTER_PAGE, params={"expand": "body.storage"}).respond(
            json={"id": "123", "body": {"storage": {"value": "<p>stored</p>"}}}
        )
        mock.get(f"{DATA_CENTER_PAGE}/child/attachment").respond(
            json={
                "results": [
                    {"id": "7", "title": "flow.png", "extensions": {"mediaType": "image/png"}},
                    {"id": "8", "title": "a.pdf", "extensions": {"fileId": "f-8"}},
                ],
                "limit": 100,
            }
        )
        comments = mock.get(f"{DATA_CENTER_PAGE}/child/comment").respond(
            json={"results": [{"id": "1"}], "limit": 100}
        )
        with httpx.Client(base_url=BASE) as client:
            api = ConfluenceApiClient(client, "datacenter")
            assert api.get_storage_body("123") == "<p>stored</p>"
            assert api.list_attachments("123") == (
                PageAttachment("7", None, "flow.png"),
                PageAttachment("8", "f-8", "a.pdf"),
            )
            assert api.count_comments("123") == 1
        sent = comments.calls.last.request.url.params
        assert sent.get_list("location") == ["footer", "inline", "resolved"]
        assert sent["depth"] == "all"


def test_cloud_list_reads_every_page_and_stays_on_the_host() -> None:
    def _answer(request: httpx.Request) -> httpx.Response:
        number = {"": 1, "a+b=": 2, "c": 3}[request.url.params.get("cursor", "")]
        links = {
            1: {"next": f"{CLOUD_PAGE}/attachments?limit=1&cursor=a%2Bb%3D"},
            2: {"next": "https://other.example.com/steal?cursor=c"},
        }.get(number, {})
        attachment = {"id": f"att{number}", "fileId": f"f-{number}", "title": f"{number}.png"}
        return httpx.Response(200, json={"results": [attachment], "_links": links})

    with respx.mock(base_url=BASE) as mock:  # a request to another host fails the test
        mock.get(f"{CLOUD_PAGE}/attachments").mock(side_effect=_answer)
        with httpx.Client(base_url=BASE) as client:
            found = ConfluenceApiClient(client, "cloud").list_attachments("123")
    assert [attachment.title for attachment in found] == ["1.png", "2.png", "3.png"]


def test_data_center_list_ends_when_the_server_always_sends_a_next_link() -> None:
    """CONFSERVER-95396. This server also lowers the requested limit."""
    titles = ["1.png", "2.png", "3.png"]

    def _answer(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["start"])
        results = [
            {"id": str(start + index), "title": title}
            for index, title in enumerate(titles[start : start + 2])
        ]
        links = {"next": f"{DATA_CENTER_PAGE}/child/attachment?start={start + 2}"}
        return httpx.Response(200, json={"results": results, "limit": 2, "_links": links})

    with respx.mock(base_url=BASE) as mock:
        route = mock.get(f"{DATA_CENTER_PAGE}/child/attachment").mock(side_effect=_answer)
        with httpx.Client(base_url=BASE) as client:
            found = ConfluenceApiClient(client, "datacenter").list_attachments("123")
        assert route.call_count == 2
    assert [attachment.title for attachment in found] == titles


@pytest.mark.parametrize(
    ("auth_type", "path", "answer"),
    [
        (
            "cloud",
            f"{CLOUD_PAGE}/attachments",
            {"results": [], "_links": {"next": f"{CLOUD_PAGE}/attachments?cursor=same"}},
        ),
        (
            "datacenter",
            f"{DATA_CENTER_PAGE}/child/attachment",
            {"results": [{"id": "1", "title": "same.png"}], "limit": 1},
        ),
    ],
)
def test_a_list_that_never_ends_stops(
    auth_type: AuthType, path: str, answer: dict[str, object]
) -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get(path).respond(json=answer)
        with (
            httpx.Client(base_url=BASE) as client,
            pytest.raises(RemoteDocumentError, match="does not end"),
        ):
            ConfluenceApiClient(client, auth_type).list_attachments("123")


def test_report_requests_with_an_unexpected_answer() -> None:
    with respx.mock(base_url=BASE) as mock:
        mock.get(url__startswith=BASE).respond(json={"results": "no list", "body": {}})
        with httpx.Client(base_url=BASE) as client:
            api = ConfluenceApiClient(client, "datacenter")
            for request in (api.get_storage_body, api.list_attachments, api.count_comments):
                with pytest.raises(RemoteDocumentError, match="unexpected response format"):
                    request("123")
