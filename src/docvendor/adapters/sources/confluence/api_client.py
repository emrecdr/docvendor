"""Read-only Confluence REST lookups: the "heartbeat" of a page, and details for `fetch`."""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import (
    AliasChoices,
    AliasPath,
    AwareDatetime,
    BaseModel,
    Field,
    ValidationError,
)

from docvendor.adapters.http import (
    REQUEST_TIMEOUT_SECONDS,
    build_ssl_context,
    ensure_ok_response,
    get_with_retries,
)
from docvendor.adapters.sources.confluence.settings import (
    AuthType,
    ConfluenceSettings,
    secret_value,
)
from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    PageRef,
    SpaceTitleRef,
)
from docvendor.domain.errors import DocumentNotFoundError, RemoteDocumentError
from docvendor.domain.models import RemoteDocument

_LIST_PAGE_SIZE = 100
_MAX_LIST_PAGES = 100  # stops a server that repeats the same results
_STATUS_MESSAGES = {
    401: "HTTP 401: authentication failed (check credentials)",
    403: "HTTP 403: permission denied",
    404: "HTTP 404: page not found (deleted, moved or no access)",
}
# A token with scopes works only at api.atlassian.com, and docvendor sends it to the site.
_CLOUD_HINT = "; Confluence Cloud needs an API token without scopes"


class _PageVersion(BaseModel):
    number: int
    timestamp: AwareDatetime = Field(validation_alias=AliasChoices("createdAt", "when"))


class _ConfluencePage(BaseModel):
    page_id: str = Field(alias="id")
    title: str
    version: _PageVersion
    status: str | None = None

    def to_remote(self) -> RemoteDocument:
        return RemoteDocument(
            document_id=self.page_id,
            title=self.title,
            revision=str(self.version.number),
            last_modified=self.version.timestamp.astimezone(UTC),
            inactive_state=self.status if self.status != "current" else None,
        )


class _CurrentUser(BaseModel):
    kind: str = Field(default="known", alias="type")
    name: str = Field(alias="displayName")


class _DataCenterSearch(BaseModel):
    results: list[_ConfluencePage]


class _StoredPage(BaseModel):
    storage: str = Field(validation_alias=AliasPath("body", "storage", "value"))


class _ListPage(BaseModel):
    results: list[object]
    limit: int = _LIST_PAGE_SIZE
    next_link: str | None = Field(default=None, validation_alias=AliasPath("_links", "next"))


class _ListedAttachment(BaseModel):
    attachment_id: str = Field(alias="id")
    title: str
    file_id: str | None = Field(
        default=None, validation_alias=AliasChoices("fileId", AliasPath("extensions", "fileId"))
    )


@dataclass(frozen=True, slots=True)
class PageAttachment:
    attachment_id: str
    file_id: str | None  # Data Center does not always have one
    title: str


def create_http_client(
    settings: ConfluenceSettings, *, use_system_ca: bool = False
) -> httpx.Client:
    """httpx client with auth, JSON accept header and a 10 s timeout."""
    headers = {"Accept": "application/json"}
    auth: httpx.Auth | None = None
    if settings.auth_type == "cloud":
        auth = httpx.BasicAuth(settings.username or "", secret_value(settings.api_token))
    else:
        headers["Authorization"] = f"Bearer {secret_value(settings.pat)}"
    return httpx.Client(
        base_url=settings.base_url,
        auth=auth,
        headers=headers,
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        follow_redirects=False,
        verify=build_ssl_context(use_system_ca=use_system_ca),
    )


class ConfluenceApiClient:
    """Reads page metadata, and for `fetch` what the page holds. Downloads no attachments."""

    def __init__(
        self,
        client: httpx.Client,
        auth_type: AuthType,
        *,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self._client = client
        self._auth_type = auth_type
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter
        self._sign_in_hint = _CLOUD_HINT if auth_type == "cloud" else ""

    def get_user_name(self) -> str:
        """Return who is signed in. Raise RemoteDocumentError when the server knows nobody."""
        path = "/rest/api/user/current"
        if self._auth_type == "cloud":
            path = f"/wiki{path}"
        try:
            user = _parse(_CurrentUser, self._get_json(path))
        except DocumentNotFoundError as exc:
            raise RemoteDocumentError(
                "HTTP 404: no Confluence at this address (check CONFLUENCE_BASE_URL)"
            ) from exc
        # A server with public pages answers a wrong token with HTTP 200, as for a visitor.
        if user.kind == "anonymous":
            raise RemoteDocumentError(
                "the server did not accept the credentials, and answers as for a visitor "
                f"without an account{self._sign_in_hint}"
            )
        return user.name

    def get_page(self, ref: PageRef) -> RemoteDocument:
        match ref:
            case SpaceTitleRef():
                return self._get_page_by_title(ref)
            case PageIdRef():
                return self._get_page_by_id(ref)

    def _get_page_by_id(self, ref: PageIdRef) -> RemoteDocument:
        if self._auth_type == "cloud":
            data = self._get_json(f"/wiki/api/v2/pages/{ref.page_id}")
        else:
            data = self._get_json(f"/rest/api/content/{ref.page_id}", params={"expand": "version"})
        return _parse(_ConfluencePage, data).to_remote()

    def get_storage_body(self, page_id: str) -> str:
        """Return the stored page. It names every macro, also those that cme drops."""
        if self._auth_type == "cloud":
            data = self._get_json(f"/wiki/api/v2/pages/{page_id}", {"body-format": "storage"})
        else:
            data = self._get_json(f"/rest/api/content/{page_id}", {"expand": "body.storage"})
        return _parse(_StoredPage, data).storage

    def list_attachments(self, page_id: str) -> tuple[PageAttachment, ...]:
        if self._auth_type == "cloud":
            results = self._list_cloud(f"/wiki/api/v2/pages/{page_id}/attachments")
        else:
            results = self._list_data_center(f"/rest/api/content/{page_id}/child/attachment", {})
        parsed = (_parse(_ListedAttachment, result) for result in results)
        return tuple(
            PageAttachment(item.attachment_id, item.file_id, item.title) for item in parsed
        )

    def count_comments(self, page_id: str) -> int:
        """Count the comments. Cloud lists threads without their replies."""
        if self._auth_type == "cloud":
            page = f"/wiki/api/v2/pages/{page_id}"
            return sum(
                len(self._list_cloud(f"{page}/{kind}"))
                for kind in ("footer-comments", "inline-comments")
            )
        params = {"location": ["footer", "inline", "resolved"], "depth": "all"}
        return len(self._list_data_center(f"/rest/api/content/{page_id}/child/comment", params))

    def _list_cloud(self, path: str) -> list[object]:
        results: list[object] = []
        params = {"limit": str(_LIST_PAGE_SIZE)}
        for _ in range(_MAX_LIST_PAGES):
            page = _parse(_ListPage, self._get_json(path, params))
            results.extend(page.results)
            # Use only the cursor, so that `next` cannot send the credentials to another address.
            cursor = parse_qs(urlsplit(page.next_link or "").query).get("cursor")
            if cursor is None:
                return results
            params["cursor"] = cursor[0]
        raise RemoteDocumentError(f"the list {path} does not end")

    def _list_data_center(self, path: str, params: Mapping[str, str | list[str]]) -> list[object]:
        results: list[object] = []
        for _ in range(_MAX_LIST_PAGES):
            position = {"start": str(len(results)), "limit": str(_LIST_PAGE_SIZE)}
            page = _parse(_ListPage, self._get_json(path, {**params, **position}))
            results.extend(page.results)
            # A server can lower the limit, and can send `next` forever (CONFSERVER-95396).
            if len(page.results) < page.limit:
                return results
        raise RemoteDocumentError(f"the list {path} does not end")

    def _get_page_by_title(self, ref: SpaceTitleRef) -> RemoteDocument:
        if self._auth_type == "cloud":
            raise RemoteDocumentError("'/display/' URLs are not supported on Confluence Cloud")
        data = self._get_json(
            "/rest/api/content",
            params={
                "spaceKey": ref.space_key,
                "title": ref.title,
                "type": "page",
                "expand": "version",
            },
        )
        search = _parse(_DataCenterSearch, data)
        if not search.results:
            raise DocumentNotFoundError(f"page '{ref.title}' not found in space {ref.space_key}")
        return search.results[0].to_remote()

    def _get_json(
        self,
        path: str,
        params: Mapping[str, str | list[str]] | None = None,
    ) -> object:
        response = get_with_retries(
            self._client,
            path,
            params=params,
            max_retries=self._max_retries,
            sleep=self._sleep,
            jitter=self._jitter,
            error_cls=RemoteDocumentError,
        )
        ensure_ok_response(
            response,
            status_messages=_STATUS_MESSAGES | {401: _STATUS_MESSAGES[401] + self._sign_in_hint},
            redirect_hint="check CONFLUENCE_BASE_URL or SSO configuration",
            error_cls=RemoteDocumentError,
        )
        try:
            return response.json()
        except ValueError as exc:
            raise RemoteDocumentError(f"invalid JSON returned by {path}") from exc


def _parse[ModelT: BaseModel](model: type[ModelT], data: object) -> ModelT:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise RemoteDocumentError("unexpected response format from Confluence") from exc
