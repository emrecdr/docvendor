"""DocumentSource implementation for Confluence (Cloud and Data Center)."""

import re
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from docvendor.adapters.filesystem import read_utf8, write_utf8
from docvendor.adapters.http import trusts_system_ca, url_origin
from docvendor.adapters.markdown_utils import (
    MARKDOWN_LINK_OR_IMAGE_RE,
    LineKind,
    iter_markdown_lines,
    split_destination,
    sub_links,
)
from docvendor.adapters.sources.confluence.api_client import (
    ConfluenceApiClient,
    create_http_client,
)
from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    check_cme_starts,
    check_page_version,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.page_checks import (
    attachment_findings,
    confluence_link_findings,
    lost_text_findings,
    storage_findings,
    unsaved_images,
)
from docvendor.adapters.sources.confluence.settings import (
    ConfluenceSettings,
    has_confluence_address,
    load_confluence_settings,
)
from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    SpaceTitleRef,
    parse_page_url,
)
from docvendor.application.progress import step
from docvendor.domain.errors import ConfigurationError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    Manifest,
    RemoteDocument,
    StagedDocument,
)


def _add_origin(markdown: str, origin: str) -> str:
    """Add `origin` to every link that starts with "/".

    cme copies such an address from the page, for example "/confluence/spaces/...". Only a browser
    knows its host: in a Markdown file, it leads nowhere.
    """

    def _replace(match: re.Match[str]) -> str:
        bang, label, inner = match.groups()
        parts = split_destination(inner)
        if parts is None or not parts[0].startswith("/") or parts[0].startswith("//"):
            return match[0]
        target, rest = parts
        return f"{bang}[{label}]({origin}{target.replace(' ', '%20')}{rest})"

    return "".join(
        sub_links(MARKDOWN_LINK_OR_IMAGE_RE, _replace, line) if kind is LineKind.TEXT else line
        for kind, line in iter_markdown_lines(markdown.splitlines(keepends=True))
    )


class ConfluenceSource:
    """Heartbeat via REST API, export via cme."""

    def __init__(
        self,
        settings: ConfluenceSettings,
        api: ConfluenceApiClient,
        exporter: CmeExporter,
        *,
        conversion_details: bool = False,
    ) -> None:
        self._settings = settings
        self._api = api
        self._exporter = exporter
        self._conversion_details = conversion_details
        self._base_parts = urlsplit(settings.base_url)
        self._base_origin = url_origin(self._base_parts)
        self._base_path = self._base_parts.path.rstrip("/")
        # For messages and documents: the address can contain a user name and a password.
        host = self._base_parts.netloc.rpartition("@")[2]
        self._public_origin = f"{self._base_parts.scheme}://{host}"

    def validate(self, entry: DocumentEntry) -> None:
        ref = parse_page_url(entry.url)  # raises ConfigurationError for unsupported URLs
        entry_parts = urlsplit(entry.url)
        if url_origin(entry_parts) != self._base_origin:
            raise ConfigurationError(
                f"{entry.url} does not match configured CONFLUENCE_BASE_URL origin "
                f"({self._public_origin})"
            )
        if self._base_path and not entry_parts.path.startswith(f"{self._base_path}/"):
            raise ConfigurationError(
                f"{entry.url} does not match configured CONFLUENCE_BASE_URL base path "
                f"({self._base_path})"
            )
        if isinstance(ref, SpaceTitleRef) and self._settings.auth_type == "cloud":
            raise ConfigurationError(
                f"{entry.url}: '/display/' URLs are not supported on Confluence Cloud; "
                "use the '/pages/<id>/' URL instead"
            )

    def canonical_key(self, entry: DocumentEntry) -> str:
        ref = parse_page_url(entry.url)
        match ref:
            case PageIdRef():
                return f"confluence:id:{ref.page_id}"
            case SpaceTitleRef():
                return f"confluence:title:{ref.space_key.lower()}:{ref.title.lower()}"

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        return self._api.get_page(parse_page_url(entry.url))

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        staged = self._exporter.export(entry.url, remote.document_id, staging_dir, assets_prefix)
        check_page_version(staging_dir, remote.document_id, remote.revision)
        markdown = _add_origin(read_utf8(staged.markdown_file), self._public_origin)
        write_utf8(staged.markdown_file, markdown)
        findings = self._conversion_findings(
            remote.document_id, markdown, staging_dir, assets_prefix
        )
        return replace(staged, findings=findings)

    def _conversion_findings(
        self, page_id: str, markdown: str, staging_dir: Path, assets_prefix: PurePosixPath
    ) -> tuple[Finding, ...]:
        """Compare the page with its Markdown. A check that fails becomes a finding itself.

        A sync looks only for lost content of the page. `fetch` also reports
        what a person needs to know before the page in Confluence is retired.
        """

        def _comments() -> tuple[Finding, ...]:
            count = self._api.count_comments(page_id)
            text = f"Comments: at least {count}. They are not copied."
            return (Finding(FindingKind.CHECK, text),) if count else ()

        def _stored_page() -> tuple[Finding, ...]:
            storage = self._api.get_storage_body(page_id)
            return (*storage_findings(storage), *lost_text_findings(storage, markdown))

        checks: dict[str, Callable[[], tuple[Finding, ...]]] = {
            "macros, merged cells and lost words": _stored_page
        }
        if self._conversion_details:
            checks |= {
                "attachments": lambda: attachment_findings(
                    self._api.list_attachments(page_id), markdown, staging_dir, assets_prefix
                ),
                "comments": _comments,
            }
        findings: list[Finding] = []
        for name, check in checks.items():
            try:
                findings.extend(check())
            except RemoteDocumentError as exc:
                findings.append(Finding(FindingKind.CHECK, f"Not checked: {name} ({exc})"))
        # The report of `fetch` names each image that is not saved.
        check_links = confluence_link_findings if self._conversion_details else unsaved_images
        findings.extend(check_links(markdown, self._settings.wiki_url))
        return tuple(findings)


def check_confluence_connection(stack: ExitStack, *, use_system_ca: bool = False) -> str | None:
    """Sign in and return the result as a text, or None without an address. Reads no page."""
    if not has_confluence_address():
        return None
    settings = load_confluence_settings()
    client = stack.enter_context(create_http_client(settings, use_system_ca=use_system_ca))
    with step("Signing in to Confluence"):
        user = ConfluenceApiClient(client, settings.auth_type).get_user_name()
    return f"signed in as {user}"


def create_confluence_source(
    stack: ExitStack,
    manifest: Manifest,
    *,
    sources_root: Path | None = None,
    use_system_ca: bool = False,
) -> ConfluenceSource:
    """Factory used by the composition root. Resources are closed when `stack` closes."""
    del sources_root
    settings = load_confluence_settings()
    command = resolve_cme_command(use_system_ca=trusts_system_ca(forced=use_system_ca))
    client = stack.enter_context(create_http_client(settings, use_system_ca=use_system_ca))
    config_path = stack.enter_context(cme_config_file(settings))
    with step("Starting the Confluence exporter"):
        check_cme_starts(command, config_path)
    return ConfluenceSource(
        settings,
        ConfluenceApiClient(client, settings.auth_type),
        CmeExporter(
            command,
            config_path,
            attachments_export=manifest.attachments_export,
            # `fetch` reports a missing attachment and keeps the page.
            fail_on_missing_attachments=not manifest.conversion_details,
        ),
        conversion_details=manifest.conversion_details,
    )
