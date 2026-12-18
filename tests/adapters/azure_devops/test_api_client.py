"""Unit tests for Azure DevOps Git Items REST API client."""

import base64
from collections.abc import Generator
from datetime import UTC, datetime

import httpx
import pytest
import respx

from docvendor.adapters.sources.azure_devops.api_client import (
    AzureDevOpsApiClient,
    create_http_client,
)
from docvendor.adapters.sources.azure_devops.url_parser import RepoFileRef
from docvendor.domain.errors import ExportError, RemoteDocumentError

REF = RepoFileRef(
    org_url="https://dev.azure.com/myorg",
    project="myproj",
    repository="myrepo",
    file_path="/docs/guide.md",
    version="main",
    version_type="branch",
)
ENDPOINT = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/items"


def test_get_item_metadata_with_committer_and_version() -> None:
    with respx.mock() as mock:
        route = mock.get(ENDPOINT).mock(
            return_value=httpx.Response(
                200,
                json={
                    "objectId": "obj-123",
                    "gitObjectType": "blob",
                    "path": "/docs/guide.md",
                    "latestProcessedChange": {
                        "commitId": "commit-1",
                        "committer": {"date": "2026-12-10T15:22:11+01:00"},
                    },
                },
            )
        )
        with httpx.Client() as client:
            remote = AzureDevOpsApiClient(client).get_item_metadata(REF)

    params = route.calls[0].request.url.params
    assert params["path"] == "/docs/guide.md"
    assert params["latestProcessedChange"] == "true"
    assert params["versionDescriptor.version"] == "main"
    assert params["versionDescriptor.versionType"] == "branch"
    assert params["api-version"] == "7.1"
    assert remote.document_id == "myorg/myproj/myrepo/docs/guide.md"
    assert remote.title == "guide.md"
    assert remote.revision == "obj-123"
    assert remote.last_modified == datetime(2026, 12, 10, 14, 22, 11, tzinfo=UTC)


def test_get_item_metadata_author_fallback_and_missing_change() -> None:
    ref_no_ver = RepoFileRef(
        org_url="https://dev.azure.com/myorg",
        project="myproj",
        repository="myrepo",
        file_path="/docs/guide.md",
    )
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "objectId": "obj-1",
                        "path": "/docs/guide.md",
                        "latestProcessedChange": {
                            "author": {"date": "2026-12-10T10:00:00Z"},
                        },
                    },
                ),
                httpx.Response(200, json={"objectId": "obj-2", "path": "/docs/guide.md"}),
                httpx.Response(
                    200,
                    json={
                        "objectId": "obj-3",
                        "path": "/docs/guide.md",
                        "latestProcessedChange": {},
                    },
                ),
            ]
        )
        with httpx.Client() as client:
            api = AzureDevOpsApiClient(client)
            r1 = api.get_item_metadata(ref_no_ver)
            r2 = api.get_item_metadata(ref_no_ver)
            r3 = api.get_item_metadata(ref_no_ver)

    assert r1.last_modified == datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    assert r2.last_modified is None
    assert r3.last_modified is None


def test_get_item_metadata_rejects_tree_object() -> None:
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            return_value=httpx.Response(
                200,
                json={"objectId": "tree-1", "gitObjectType": "tree", "path": "/docs"},
            )
        )
        with (
            httpx.Client() as client,
            pytest.raises(RemoteDocumentError, match="expected a file"),
        ):
            AzureDevOpsApiClient(client).get_item_metadata(REF)


@pytest.mark.parametrize("status_code", [203, 401, 403, 404])
def test_non_retryable_status_codes(status_code: int) -> None:
    sleeps: list[float] = []
    with respx.mock() as mock:
        route = mock.get(ENDPOINT).mock(return_value=httpx.Response(status_code))
        with (
            httpx.Client() as client,
            pytest.raises(RemoteDocumentError, match=f"HTTP {status_code}"),
        ):
            AzureDevOpsApiClient(client, sleep=sleeps.append).get_item_metadata(REF)

    assert route.call_count == 1
    assert sleeps == []


def test_retries_on_429_respects_retry_after() -> None:
    sleeps: list[float] = []
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "5"}),
                httpx.Response(200, json={"objectId": "obj-1", "path": "/docs/guide.md"}),
            ]
        )
        with httpx.Client() as client:
            remote = AzureDevOpsApiClient(
                client, sleep=sleeps.append, jitter=lambda: 1.0
            ).get_item_metadata(REF)

    assert remote.revision == "obj-1"
    assert sleeps == [5.0]


def test_retries_on_503_then_succeeds() -> None:
    sleeps: list[float] = []
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(200, json={"objectId": "obj-1", "path": "/docs/guide.md"}),
            ]
        )
        with httpx.Client() as client:
            remote = AzureDevOpsApiClient(
                client, sleep=sleeps.append, jitter=lambda: 1.0
            ).get_item_metadata(REF)

    assert remote.revision == "obj-1"
    assert sleeps == [1.0, 2.0]


def test_500_and_network_error_exhaust_retries() -> None:
    sleeps_500: list[float] = []
    sleeps_net: list[float] = []
    with respx.mock() as mock:
        r_500 = mock.get(ENDPOINT).mock(return_value=httpx.Response(500))
        with (
            httpx.Client() as client,
            pytest.raises(RemoteDocumentError, match="HTTP 500"),
        ):
            AzureDevOpsApiClient(
                client, sleep=sleeps_500.append, jitter=lambda: 1.0
            ).get_item_metadata(REF)
    assert r_500.call_count == 4
    assert sleeps_500 == [1.0, 2.0, 4.0]

    with respx.mock() as mock:
        r_net = mock.get(ENDPOINT).mock(side_effect=httpx.ConnectError("boom"))
        with (
            httpx.Client() as client,
            pytest.raises(RemoteDocumentError, match="network error"),
        ):
            AzureDevOpsApiClient(
                client, sleep=sleeps_net.append, jitter=lambda: 1.0
            ).get_item_metadata(REF)
    assert r_net.call_count == 4
    assert sleeps_net == [1.0, 2.0, 4.0]


def test_invalid_and_unexpected_json() -> None:
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            side_effect=[
                httpx.Response(200, text="not-json"),
                httpx.Response(200, json={"wrong": "shape"}),
            ]
        )
        with httpx.Client() as client:
            api = AzureDevOpsApiClient(client)
            with pytest.raises(RemoteDocumentError, match="invalid JSON"):
                api.get_item_metadata(REF)
            with pytest.raises(RemoteDocumentError, match="unexpected response format"):
                api.get_item_metadata(REF)


def test_download_blob_ok_and_error() -> None:
    blob_endpoint = "https://dev.azure.com/myorg/myproj/_apis/git/repositories/myrepo/blobs/sha-1"
    with respx.mock() as mock:
        route = mock.get(blob_endpoint).mock(
            side_effect=[
                httpx.Response(200, content=b"# Guide\n\nHello\n"),
                httpx.Response(302),
                httpx.Response(404),
            ]
        )
        with httpx.Client() as client:
            api = AzureDevOpsApiClient(client)
            content = api.download_blob(REF, "sha-1")
            assert content == b"# Guide\n\nHello\n"
            with pytest.raises(ExportError, match="Unexpected HTTP redirect"):
                api.download_blob(REF, "sha-1")
            with pytest.raises(ExportError, match="HTTP 404"):
                api.download_blob(REF, "sha-1")

    assert route.calls[0].request.url.params["$format"] == "octetstream"
    assert route.calls[0].request.url.params["resolveLfs"] == "true"
    assert route.calls[0].request.headers["Accept"] == "application/octet-stream"


def test_get_item_metadata_marks_content_addressed_and_rejects_redirect() -> None:
    with respx.mock() as mock:
        mock.get(ENDPOINT).mock(
            side_effect=[
                httpx.Response(200, json={"objectId": "obj-9", "path": "/docs/guide.md"}),
                httpx.Response(302),
            ]
        )
        with httpx.Client() as client:
            api = AzureDevOpsApiClient(client)
            remote = api.get_item_metadata(REF)
            assert remote.content_addressed is True
            with pytest.raises(RemoteDocumentError, match="Unexpected HTTP redirect"):
                api.get_item_metadata(REF)


def test_create_http_client_sets_bearer_or_basic_auth() -> None:
    with respx.mock() as mock:
        route = mock.get(ENDPOINT).mock(return_value=httpx.Response(200, text="ok"))
        with create_http_client(bearer_token="entra-tok") as bearer_client:
            bearer_client.get(ENDPOINT)
        with create_http_client(pat="mypat") as pat_client:
            pat_client.get(ENDPOINT)

    assert route.calls[0].request.headers["Authorization"] == "Bearer entra-tok"
    expected_basic = base64.b64encode(b":mypat").decode("ascii")
    assert route.calls[1].request.headers["Authorization"] == f"Basic {expected_basic}"


def test_create_http_client_with_custom_auth() -> None:
    class _StaticAuth(httpx.Auth):
        def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
            request.headers["Authorization"] = "Bearer custom"
            yield request

    with respx.mock() as mock:
        route = mock.get(ENDPOINT).mock(return_value=httpx.Response(200, text="ok"))
        with create_http_client(auth=_StaticAuth()) as client:
            client.get(ENDPOINT)
    assert route.calls[0].request.headers["Authorization"] == "Bearer custom"
