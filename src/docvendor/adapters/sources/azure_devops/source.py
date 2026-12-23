"""DocumentSource implementation for Azure DevOps Git repositories."""

import logging
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from docvendor.adapters.filesystem import read_utf8, write_utf8
from docvendor.adapters.markdown_utils import document_title
from docvendor.adapters.processors import normalize_agent_markdown
from docvendor.adapters.sources.azure_devops.api_client import (
    AzureDevOpsApiClient,
    create_http_client,
)
from docvendor.adapters.sources.azure_devops.images import ImageSaver
from docvendor.adapters.sources.azure_devops.settings import (
    AzureDevOpsSettings,
    load_azure_devops_settings,
    secret_value,
)
from docvendor.adapters.sources.azure_devops.token_provider import (
    AzCliBearerAuth,
    fetch_az_cli_token_info,
    resolve_az_command,
)
from docvendor.adapters.sources.azure_devops.url_parser import (
    RepoFileRef,
    normalize_org_url,
    parse_repo_file_url,
)
from docvendor.application.progress import step
from docvendor.domain.errors import (
    ConfigurationError,
    DocumentNotFoundError,
    ExportError,
    RemoteDocumentError,
)
from docvendor.domain.models import (
    AttachmentsExportMode,
    DocumentEntry,
    Manifest,
    RemoteDocument,
    StagedDocument,
)

logger = logging.getLogger(__name__)


class AzureDevOpsSource:
    """Checks Git blob metadata and downloads Markdown files with their images from Azure Repos."""

    def __init__(
        self,
        settings: AzureDevOpsSettings,
        api: AzureDevOpsApiClient,
        *,
        attachments_export: AttachmentsExportMode = AttachmentsExportMode.REFERENCED,
    ) -> None:
        self._settings = settings
        self._api = api
        self._attachments_export = attachments_export
        self._normalized_org_url = (
            normalize_org_url(settings.org_url).lower() if settings.org_url is not None else None
        )

    @property
    def org_url(self) -> str | None:
        return self._settings.org_url

    def validate(self, entry: DocumentEntry) -> None:
        ref = parse_repo_file_url(entry.url, allowed_org_url=self._settings.org_url)
        if (
            self._normalized_org_url is not None
            and normalize_org_url(ref.org_url).lower() != self._normalized_org_url
        ):
            raise ConfigurationError(
                f"{entry.url} is not in the configured AZURE_DEVOPS_ORG_URL "
                f"({self._settings.org_url})"
            )

    def canonical_key(self, entry: DocumentEntry) -> str:
        ref = parse_repo_file_url(entry.url, allowed_org_url=self._settings.org_url)
        ver = f"@{ref.version_type}:{ref.version}" if ref.version and ref.version_type else ""
        return (
            f"azure_devops:{ref.org_url.lower()}/{ref.project.lower()}/"
            f"{ref.repository.lower()}{ref.file_path}{ver}"
        )

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        ref = parse_repo_file_url(entry.url, allowed_org_url=self._settings.org_url)
        return self._api.get_item_metadata(ref)

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        ref = parse_repo_file_url(entry.url, allowed_org_url=self._settings.org_url)
        content = self._api.download_blob(ref, remote.revision)
        markdown_file = staging_dir / "document.md"
        try:
            markdown_file.write_bytes(content)
        except OSError as exc:
            raise ExportError(f"cannot stage {entry.url}: {exc}") from exc
        markdown = read_utf8(markdown_file)
        title = document_title(normalize_agent_markdown(markdown)[0])
        if self._attachments_export is AttachmentsExportMode.DISABLED:
            return StagedDocument(markdown_file, title=title)

        def _download(image: RepoFileRef) -> bytes | None:
            try:
                revision = self._api.get_item_metadata(image).revision
            except DocumentNotFoundError:
                logger.warning("Image not found: %s (in %s)", image.file_path, entry.url)
                return None
            except RemoteDocumentError as exc:
                # The revision of the document stays the same, so no later run would add the image.
                raise ExportError(f"cannot read the image {image.file_path}: {exc}") from exc
            return self._api.download_blob(image, revision)

        assets_dir = staging_dir / assets_prefix
        with_images = ImageSaver(ref, _download, assets_dir, assets_prefix).save_images(markdown)
        if with_images != markdown:
            write_utf8(markdown_file, with_images)
        return StagedDocument(
            markdown_file, assets_dir if assets_dir.is_dir() else None, title=title
        )


def _connect(
    stack: ExitStack, settings: AzureDevOpsSettings, *, use_system_ca: bool
) -> AzureDevOpsApiClient:
    """The HTTP client is closed when `stack` closes."""
    if settings.auth_type == "pat":
        http_client = create_http_client(
            pat=secret_value(settings.pat), use_system_ca=use_system_ca
        )
    else:
        az_cmd = resolve_az_command()
        with step("Getting a token from the Azure CLI"):
            initial_token = fetch_az_cli_token_info(az_cmd, tenant=settings.tenant)
        http_client = create_http_client(
            auth=AzCliBearerAuth(az_cmd, tenant=settings.tenant, initial_token=initial_token),
            use_system_ca=use_system_ca,
        )
    return AzureDevOpsApiClient(stack.enter_context(http_client))


def check_azure_devops_connection(stack: ExitStack, *, use_system_ca: bool = False) -> str | None:
    """Sign in and return the result as a text, or None without an address. Reads no file."""
    settings = load_azure_devops_settings()
    if settings.org_url is None:
        return None
    api = _connect(stack, settings, use_system_ca=use_system_ca)
    with step("Signing in to Azure DevOps"):
        count = api.count_repositories(settings.org_url)
    if not count:
        raise RemoteDocumentError("signed in, but the account cannot read any repository")
    return f"signed in, repositories that you can read: {count}"


def create_azure_devops_source(
    stack: ExitStack,
    manifest: Manifest,
    *,
    sources_root: Path | None = None,
    use_system_ca: bool = False,
) -> AzureDevOpsSource:
    """Factory used by the composition root."""
    del sources_root
    settings = load_azure_devops_settings()
    api = _connect(stack, settings, use_system_ca=use_system_ca)
    return AzureDevOpsSource(settings, api, attachments_export=manifest.attachments_export)
