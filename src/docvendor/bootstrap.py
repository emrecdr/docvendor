"""Composition root: builds adapters, registers document sources and runs the use case."""

import logging
import os
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from docvendor.adapters.filesystem import LocalDocumentWriter
from docvendor.adapters.http import ssl_cert_file
from docvendor.adapters.index_writer import write_llms_full_txt, write_llms_txt
from docvendor.adapters.manifest_yaml import load_manifest
from docvendor.adapters.processors import (
    AgentMarkdownProcessor,
    CrossLinkProcessor,
    ProvenanceProcessor,
)
from docvendor.adapters.sources.azure_devops.settings import azure_devops_org_url
from docvendor.adapters.sources.azure_devops.source import (
    AzureDevOpsSource,
    create_azure_devops_source,
)
from docvendor.adapters.sources.confluence.source import create_confluence_source
from docvendor.adapters.sources.local.source import LocalSource, create_local_source
from docvendor.adapters.state_yaml import YamlStateRepository
from docvendor.application.manifest_ops import (
    filter_manifest,
    merge_manifest_entries,
    validate_entries,
)
from docvendor.application.ports import DocumentProcessor, DocumentSource
from docvendor.application.sync_service import SyncService
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import (
    DoctorCheck,
    DoctorReport,
    DocumentResult,
    Manifest,
    SourceKind,
    SyncReport,
)

logger = logging.getLogger(__name__)


class SourceFactory(Protocol):
    """Factory creating a DocumentSource bound to an ExitStack lifetime."""

    def __call__(
        self,
        stack: ExitStack,
        manifest: Manifest,
        *,
        sources_root: Path | None = None,
        use_system_ca: bool = False,
    ) -> DocumentSource: ...


# Register document sources here: one entry per SourceKind member.
SOURCE_FACTORIES: dict[SourceKind, SourceFactory] = {
    SourceKind.CONFLUENCE: create_confluence_source,
    SourceKind.AZURE_DEVOPS: create_azure_devops_source,
    SourceKind.LOCAL: create_local_source,
}


@dataclass(frozen=True, slots=True)
class RunOptions:
    sources_file: Path
    metadata_file: Path | None = None
    dry_run: bool = False
    force: bool = False
    prune_metadata: bool = False
    source_filter: SourceKind | None = None
    only_patterns: tuple[str, ...] = ()
    concurrency: int = 1
    use_system_ca: bool = False
    on_document_done: Callable[[DocumentResult, int, int], None] | None = None


def _resolve_metadata_path(options: RunOptions) -> tuple[Path, Path]:
    sources_root = options.sources_file.resolve().parent
    metadata_file = (
        options.metadata_file
        if options.metadata_file is not None
        else sources_root / "metadata.yaml"
    )
    return sources_root, metadata_file


def _expand_collections_if_enabled(
    stack: ExitStack,
    manifest: Manifest,
    *,
    sources_root: Path,
    source_filter: SourceKind | None,
    use_system_ca: bool,
) -> tuple[Manifest, LocalSource | None]:
    if not manifest.collections or source_filter not in (None, SourceKind.LOCAL):
        return manifest, None
    local_source = create_local_source(
        stack, manifest, sources_root=sources_root, use_system_ca=use_system_ca
    )
    expanded = local_source.expand_collections(manifest.collections)
    return merge_manifest_entries(manifest, expanded), local_source


def _build_sources(
    stack: ExitStack,
    active_manifest: Manifest,
    *,
    sources_root: Path,
    use_system_ca: bool,
    preloaded_local: LocalSource | None,
) -> dict[SourceKind, DocumentSource]:
    return {
        kind: (
            preloaded_local
            if kind is SourceKind.LOCAL and preloaded_local is not None
            else SOURCE_FACTORIES[kind](
                stack,
                active_manifest,
                sources_root=sources_root,
                use_system_ca=use_system_ca,
            )
        )
        for kind in sorted(active_manifest.source_kinds)
    }


def _doctor_source_checks(
    stack: ExitStack,
    active_manifest: Manifest,
    *,
    sources_root: Path,
    options: RunOptions,
    preloaded_local: LocalSource | None,
) -> list[DoctorCheck]:
    checks: list[DoctorCheck] = []
    sources: dict[SourceKind, DocumentSource] = {}
    for kind in sorted(active_manifest.source_kinds):
        try:
            sources[kind] = (
                preloaded_local
                if kind is SourceKind.LOCAL and preloaded_local is not None
                else SOURCE_FACTORIES[kind](
                    stack,
                    active_manifest,
                    sources_root=sources_root,
                    use_system_ca=options.use_system_ca,
                )
            )
        except ConfigurationError as exc:
            checks.append(DoctorCheck(f"source:{kind.value}", False, str(exc)))
            continue

        detail = (
            "source files ready (run --dry-run to inspect changes)"
            if kind is SourceKind.LOCAL
            else "configuration and tooling ready (run --dry-run to verify remote access)"
        )
        if (
            kind is SourceKind.CONFLUENCE
            and options.use_system_ca
            and not ssl_cert_file()
            and not os.environ.get("CME_CONNECTION_CONFIG__CA_BUNDLE")
        ):
            detail += (
                "; note: --use-system-ca applies to httpx only — "
                "set SSL_CERT_FILE if cme needs a custom CA"
            )
        checks.append(DoctorCheck(f"source:{kind.value}", True, detail))

    validatable_entries = tuple(
        entry for entry in active_manifest.entries if entry.source in sources
    )
    if validatable_entries:
        suffix = (
            "" if len(sources) == len(active_manifest.source_kinds) else " (initialized sources)"
        )
        try:
            validate_entries(replace(active_manifest, entries=validatable_entries), sources)
        except ConfigurationError as exc:
            checks.append(DoctorCheck("entries", False, str(exc)))
        else:
            checks.append(DoctorCheck("entries", True, f"all URLs valid and unique{suffix}"))

    local_source = sources.get(SourceKind.LOCAL)
    local_entries = [entry for entry in active_manifest.entries if entry.source is SourceKind.LOCAL]
    if isinstance(local_source, LocalSource) and local_entries:
        valid_local_entries = []
        for entry in local_entries:
            try:
                local_source.validate(entry)
            except ConfigurationError:
                continue
            valid_local_entries.append(entry)
        if valid_local_entries:
            missing = local_source.check_files_exist(valid_local_entries)
            detail = (
                "Missing local source files:\n" + "\n".join(f"- {m}" for m in missing)
                if missing
                else f"all {len(valid_local_entries)} local source file(s) exist"
            )
            checks.append(DoctorCheck("local_files", not missing, detail))
    return checks


def _check_metadata(metadata_file: Path) -> DoctorCheck:
    try:
        state = YamlStateRepository(metadata_file).load()
        detail = f"{len(state.records)} records" if metadata_file.exists() else "not created yet"
        return DoctorCheck("metadata", True, detail)
    except ConfigurationError as exc:
        return DoctorCheck("metadata", False, str(exc))


def run_doctor(options: RunOptions) -> DoctorReport:
    """Run read-only pre-flight checks on manifest, metadata, credentials, and URLs."""
    checks: list[DoctorCheck] = []
    try:
        manifest = load_manifest(options.sources_file)
    except ConfigurationError as exc:
        checks.append(DoctorCheck("manifest", False, str(exc)))
        return DoctorReport(checks=tuple(checks))

    sources_root, metadata_file = _resolve_metadata_path(options)
    with ExitStack() as stack:
        preloaded_local: LocalSource | None = None
        collection_check: DoctorCheck | None = None
        if manifest.collections and options.source_filter in (None, SourceKind.LOCAL):
            try:
                before = len(manifest.entries)
                manifest, preloaded_local = _expand_collections_if_enabled(
                    stack,
                    manifest,
                    sources_root=sources_root,
                    source_filter=options.source_filter,
                    use_system_ca=options.use_system_ca,
                )
                added = len(manifest.entries) - before
                collection_check = DoctorCheck("collections", True, f"expanded {added} file(s)")
            except ConfigurationError as exc:
                collection_check = DoctorCheck("collections", False, str(exc))
                manifest = replace(manifest, collections=())

        if collection_check is not None and not collection_check.ok and not manifest.entries:
            checks.append(DoctorCheck("manifest", True, "0 static entries (collections failed)"))
            checks.append(collection_check)
            checks.append(_check_metadata(metadata_file))
            return DoctorReport(checks=tuple(checks))

        try:
            active_manifest, _ = filter_manifest(
                manifest,
                source_filter=options.source_filter,
                only_patterns=options.only_patterns,
            )
        except ConfigurationError as exc:
            checks.append(DoctorCheck("manifest", False, str(exc)))
            if collection_check is not None:
                checks.append(collection_check)
            checks.append(_check_metadata(metadata_file))
            return DoctorReport(checks=tuple(checks))

        checks.append(
            DoctorCheck("manifest", True, f"{len(active_manifest.entries)} entries valid")
        )
        if collection_check is not None:
            checks.append(collection_check)

        checks.append(_check_metadata(metadata_file))

        checks.extend(
            _doctor_source_checks(
                stack,
                active_manifest,
                sources_root=sources_root,
                options=options,
                preloaded_local=preloaded_local,
            )
        )

    return DoctorReport(checks=tuple(checks))


def run_sync(options: RunOptions) -> SyncReport:
    """Wire everything and run one sync. Raises ConfigurationError for user errors."""
    manifest = load_manifest(options.sources_file)
    sources_root, metadata_file = _resolve_metadata_path(options)
    state_repository = YamlStateRepository(metadata_file)
    initial_state = state_repository.load()

    with ExitStack() as stack:
        manifest, preloaded_local = _expand_collections_if_enabled(
            stack,
            manifest,
            sources_root=sources_root,
            source_filter=options.source_filter,
            use_system_ca=options.use_system_ca,
        )
        active_manifest, is_filtered = filter_manifest(
            manifest,
            source_filter=options.source_filter,
            only_patterns=options.only_patterns,
        )
        sources = _build_sources(
            stack,
            active_manifest,
            sources_root=sources_root,
            use_system_ca=options.use_system_ca,
            preloaded_local=preloaded_local,
        )
        validate_entries(active_manifest, sources)
        ado_source = sources.get(SourceKind.AZURE_DEVOPS)
        allowed_ado_org_url = (
            ado_source.org_url
            if isinstance(ado_source, AzureDevOpsSource)
            else azure_devops_org_url()
        )
        processors: list[DocumentProcessor] = [
            AgentMarkdownProcessor(),
            CrossLinkProcessor(
                manifest,
                state=initial_state,
                allowed_ado_org_url=allowed_ado_org_url,
            ),
        ]
        if manifest.provenance_frontmatter:
            processors.append(ProvenanceProcessor())
        service = SyncService(
            sources=sources,
            writer=LocalDocumentWriter(sources_root),
            state_repository=state_repository,
            processors=processors,
        )
        report = service.run(
            active_manifest,
            force=options.force,
            dry_run=options.dry_run,
            prune=options.prune_metadata,
            filtered=is_filtered,
            concurrency=options.concurrency,
            on_document_done=options.on_document_done,
        )

    if not options.dry_run and (
        manifest.llms_txt is not None or manifest.llms_full_txt is not None
    ):
        if manifest.collections:
            logger.info(
                "Skipping llms.txt/llms-full.txt update because --source excluded collections"
            )
        else:
            # Documents and metadata are already saved: report an index failure alongside the
            # summary instead of raising, so FAILED documents are not hidden behind it.
            try:
                final_state = state_repository.load()
                if manifest.llms_txt is not None:
                    write_llms_txt(manifest, final_state, sources_root)
                if manifest.llms_full_txt is not None:
                    write_llms_full_txt(manifest, final_state, sources_root)
            except ConfigurationError as exc:
                logger.error("Sync finished but the llms index was not updated: %s", exc)
                report = replace(report, index_error=str(exc))
    return report
