"""Azure DevOps Git Items REST API (v7.1) client for metadata checks and file downloads."""

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import PurePosixPath
from urllib.parse import quote

import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from docvendor.adapters.http import (
    REQUEST_TIMEOUT_SECONDS,
    build_ssl_context,
    ensure_ok_response,
    get_with_retries,
)
from docvendor.adapters.sources.azure_devops.url_parser import RepoFileRef
from docvendor.domain.errors import DocumentNotFoundError, ExportError, RemoteDocumentError
from docvendor.domain.models import RemoteDocument

API_VERSION = "7.1"
BLOB_READ_TIMEOUT_SECONDS = 60.0
_STATUS_MESSAGES = {
    203: (
        "HTTP 203: authentication failed (Azure DevOps returned sign-in page; "
        "run 'az login' or check PAT)"
    ),
    401: "HTTP 401: authentication failed (run 'az login' or check PAT)",
    403: "HTTP 403: permission denied",
    404: "HTTP 404: file, repository, or branch not found",
}


class _GitUserDate(BaseModel):
    date: AwareDatetime


class _GitCommitRef(BaseModel):
    commit_id: str | None = Field(default=None, alias="commitId")
    committer: _GitUserDate | None = None
    author: _GitUserDate | None = None


class _RepositoryList(BaseModel):
    value: list[object]


class _GitItem(BaseModel):
    object_id: str = Field(alias="objectId")
    git_object_type: str = Field(default="blob", alias="gitObjectType")
    path: str
    latest_processed_change: _GitCommitRef | None = Field(
        default=None, alias="latestProcessedChange"
    )


def create_http_client(
    *,
    auth: httpx.Auth | None = None,
    bearer_token: str | None = None,
    pat: str | None = None,
    use_system_ca: bool = False,
) -> httpx.Client:
    """Create an httpx client authenticated via custom Auth, bearer token, or Basic PAT."""
    headers: dict[str, str] = {}
    resolved_auth: httpx.Auth | None = auth
    if resolved_auth is None:
        if bearer_token is not None:
            headers["Authorization"] = f"Bearer {bearer_token}"
        elif pat is not None:
            resolved_auth = httpx.BasicAuth("", pat)
    return httpx.Client(
        auth=resolved_auth,
        headers=headers,
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        follow_redirects=False,
        verify=build_ssl_context(use_system_ca=use_system_ca),
    )


_BLOB_PARAMS: Mapping[str, str] = {
    "$format": "octetstream",
    "resolveLfs": "true",
    "api-version": API_VERSION,
}


def _repo_endpoint(ref: RepoFileRef, suffix: str) -> str:
    project = quote(ref.project, safe="")
    repo = quote(ref.repository, safe="")
    return f"{ref.org_url}/{project}/_apis/git/repositories/{repo}/{suffix}"


def _item_params(ref: RepoFileRef) -> dict[str, str]:
    params: dict[str, str] = {
        "path": ref.file_path,
        "latestProcessedChange": "true",
        "api-version": API_VERSION,
    }
    if ref.version is not None and ref.version_type is not None:
        params["versionDescriptor.version"] = ref.version
        params["versionDescriptor.versionType"] = ref.version_type
    return params


def _extract_last_modified(change: _GitCommitRef | None) -> datetime | None:
    if change is None:
        return None
    if change.committer is not None:
        return change.committer.date.astimezone(UTC)
    if change.author is not None:
        return change.author.date.astimezone(UTC)
    return None


class AzureDevOpsApiClient:
    """Fetches Git item metadata and raw Markdown content from Azure DevOps."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter

    def count_repositories(self, org_url: str) -> int:
        """Count the repositories that the account can read, in all projects.

        It needs the permission of a sync, and refuses a wrong token also in a public organization.
        """
        url = f"{org_url}/_apis/git/repositories"
        try:
            found = self._get_model(_RepositoryList, url, {"api-version": API_VERSION})
        except DocumentNotFoundError as exc:
            raise RemoteDocumentError(
                "HTTP 404: no organization at this address (check AZURE_DEVOPS_ORG_URL)"
            ) from exc
        return len(found.value)

    def get_item_metadata(self, ref: RepoFileRef) -> RemoteDocument:
        item = self._get_model(_GitItem, _repo_endpoint(ref, "items"), _item_params(ref))
        if item.git_object_type != "blob":
            raise RemoteDocumentError(
                f"path '{ref.file_path}' is a {item.git_object_type}, expected a file"
            )
        return RemoteDocument(
            document_id=ref.document_id,
            title=PurePosixPath(item.path).name,
            revision=item.object_id,
            last_modified=_extract_last_modified(item.latest_processed_change),
            content_addressed=True,
        )

    def download_blob(self, ref: RepoFileRef, object_id: str) -> bytes:
        url = _repo_endpoint(ref, f"blobs/{quote(object_id, safe='')}")
        response = self._get_ok(
            url,
            params=_BLOB_PARAMS,
            headers={"Accept": "application/octet-stream"},
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, read=BLOB_READ_TIMEOUT_SECONDS),
            error_cls=ExportError,
        )
        return response.content

    def _get_model[ModelT: BaseModel](
        self, model: type[ModelT], url: str, params: Mapping[str, str]
    ) -> ModelT:
        response = self._get_ok(
            url,
            params=params,
            headers={"Accept": "application/json"},
            error_cls=RemoteDocumentError,
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise RemoteDocumentError(f"invalid JSON returned by {url}") from exc
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            raise RemoteDocumentError("unexpected response format from Azure DevOps") from exc

    def _get_ok(
        self,
        url: str,
        *,
        params: Mapping[str, str],
        headers: Mapping[str, str],
        timeout: httpx.Timeout | float | None = None,
        error_cls: type[RemoteDocumentError] | type[ExportError],
    ) -> httpx.Response:
        response = get_with_retries(
            self._client,
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            max_retries=self._max_retries,
            sleep=self._sleep,
            jitter=self._jitter,
            error_cls=error_cls,
        )
        return ensure_ok_response(
            response,
            status_messages=_STATUS_MESSAGES,
            redirect_hint="check AZURE_DEVOPS_ORG_URL or SSO/authentication",
            error_cls=error_cls,
        )
