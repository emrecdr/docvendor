"""DocumentSource implementation for Confluence (Cloud and Data Center)."""

from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from docvendor.adapters.http import url_origin
from docvendor.adapters.sources.confluence.api_client import (
    ConfluenceApiClient,
    create_http_client,
)
from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    check_cme_starts,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import (
    ConfluenceSettings,
    load_confluence_settings,
)
from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    SpaceTitleRef,
    parse_page_url,
)
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, Manifest, RemoteDocument, StagedDocument


class ConfluenceSource:
    """Heartbeat via REST API, export via cme."""

    def __init__(
        self, settings: ConfluenceSettings, api: ConfluenceApiClient, exporter: CmeExporter
    ) -> None:
        self._settings = settings
        self._api = api
        self._exporter = exporter
        self._base_parts = urlsplit(settings.base_url)
        self._base_origin = url_origin(self._base_parts)
        self._base_path = self._base_parts.path.rstrip("/")

    def validate(self, entry: DocumentEntry) -> None:
        ref = parse_page_url(entry.url)  # raises ConfigurationError for unsupported URLs
        entry_parts = urlsplit(entry.url)
        if url_origin(entry_parts) != self._base_origin:
            raise ConfigurationError(
                f"{entry.url} does not match configured CONFLUENCE_BASE_URL origin "
                f"({self._base_parts.scheme}://{self._base_parts.netloc})"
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
        return self._exporter.export(entry.url, remote.document_id, staging_dir, assets_prefix)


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
    command = resolve_cme_command()
    check_cme_starts(command)
    client = stack.enter_context(create_http_client(settings, use_system_ca=use_system_ca))
    config_path = stack.enter_context(cme_config_file(settings))
    return ConfluenceSource(
        settings,
        ConfluenceApiClient(client, settings.auth_type),
        CmeExporter(command, config_path, attachments_export=manifest.attachments_export),
    )
