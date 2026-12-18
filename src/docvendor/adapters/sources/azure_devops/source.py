"""DocumentSource implementation for Azure DevOps Git repositories."""

from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from docvendor.adapters.sources.azure_devops.api_client import (
    AzureDevOpsApiClient,
    create_http_client,
)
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
    normalize_org_url,
    parse_repo_file_url,
)
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import DocumentEntry, Manifest, RemoteDocument, StagedDocument


class AzureDevOpsSource:
    """Checks Git blob metadata and downloads Markdown files from Azure Repos."""

    def __init__(self, settings: AzureDevOpsSettings, api: AzureDevOpsApiClient) -> None:
        self._settings = settings
        self._api = api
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
        del assets_prefix  # Markdown-only export for Git repo files
        ref = parse_repo_file_url(entry.url, allowed_org_url=self._settings.org_url)
        content = self._api.download_blob(ref, remote.revision)
        markdown_file = staging_dir / "document.md"
        try:
            markdown_file.write_bytes(content)
        except OSError as exc:
            raise ExportError(f"cannot stage {entry.url}: {exc}") from exc
        return StagedDocument(markdown_file=markdown_file, assets_dir=None)


def create_azure_devops_source(
    stack: ExitStack,
    manifest: Manifest,
    *,
    sources_root: Path | None = None,
    use_system_ca: bool = False,
) -> AzureDevOpsSource:
    """Factory used by the composition root. HTTP client is closed when `stack` closes."""
    del manifest, sources_root
    settings = load_azure_devops_settings()
    if settings.auth_type == "pat":
        http_client = create_http_client(
            pat=secret_value(settings.pat), use_system_ca=use_system_ca
        )
    else:
        az_cmd = resolve_az_command()
        initial_token = fetch_az_cli_token_info(az_cmd, tenant=settings.tenant)
        http_client = create_http_client(
            auth=AzCliBearerAuth(az_cmd, tenant=settings.tenant, initial_token=initial_token),
            use_system_ca=use_system_ca,
        )
    client = stack.enter_context(http_client)
    return AzureDevOpsSource(settings, AzureDevOpsApiClient(client))
