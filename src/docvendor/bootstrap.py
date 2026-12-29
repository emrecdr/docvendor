"""Composition root: builds adapters, registers document sources and runs the use case."""

import hashlib
import logging
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import cached_property
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from typing import NamedTuple, Protocol
from urllib.parse import SplitResult, parse_qsl, urlsplit

from docvendor.adapters.conversion_report import ConversionReportProcessor
from docvendor.adapters.filesystem import (
    LocalDocumentWriter,
    app_data_folder,
    atomic_write_bytes,
    flat_name,
    is_file,
    swap_outputs,
)
from docvendor.adapters.index_writer import write_llms_full_txt, write_llms_txt
from docvendor.adapters.manifest_yaml import load_manifest
from docvendor.adapters.markdown_utils import inline_code
from docvendor.adapters.processors import (
    AgentMarkdownProcessor,
    CrossLinkProcessor,
    ProvenanceProcessor,
)
from docvendor.adapters.provenance_json import ProvenanceRepository
from docvendor.adapters.sources.azure_devops.settings import azure_devops_org_url
from docvendor.adapters.sources.azure_devops.source import (
    AzureDevOpsSource,
    check_azure_devops_connection,
    create_azure_devops_source,
)
from docvendor.adapters.sources.azure_devops.url_parser import parse_repo_file_url
from docvendor.adapters.sources.confluence.source import (
    check_confluence_connection,
    create_confluence_source,
)
from docvendor.adapters.sources.confluence.url_parser import page_name, parse_page_url
from docvendor.adapters.sources.local.browser import downloaded_file
from docvendor.adapters.sources.local.file_types import OFFICE_SUFFIXES, is_excel
from docvendor.adapters.sources.local.office import (
    OfficeFileSource,
    converter_package,
    require_converter,
)
from docvendor.adapters.sources.local.sharepoint import (
    address_key,
    clean_address,
    is_sharepoint,
    is_sharing_link,
    parse_sharepoint_url,
)
from docvendor.adapters.sources.local.source import (
    LocalSource,
    create_local_source,
    recorded_collection_entries,
)
from docvendor.adapters.sources.recorded import RecordedSource
from docvendor.adapters.state_yaml import YamlStateRepository
from docvendor.adapters.validation import printable_url, validate_http_url
from docvendor.application import progress
from docvendor.application.manifest_ops import (
    filter_manifest,
    merge_manifest_entries,
    validate_entries,
)
from docvendor.application.ports import DocumentProcessor, DocumentSource
from docvendor.application.sync_service import SyncService, fetch_metadata, path_key
from docvendor.domain.change_detection import source_change
from docvendor.domain.errors import (
    ConfigurationError,
    DocumentNotFoundError,
    ExportError,
    RemoteDocumentError,
)
from docvendor.domain.models import (
    ConnectionStatus,
    DoctorCheck,
    DoctorReport,
    DocumentEntry,
    DocumentResult,
    FindingKind,
    LocalCollection,
    Manifest,
    OriginStatus,
    SourceKind,
    SyncRecord,
    SyncReport,
    SyncState,
    SyncStatus,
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


class ConnectionCheck(Protocol):
    """Sign in without reading a document. Return the result, or None without an address."""

    def __call__(self, stack: ExitStack, *, use_system_ca: bool = False) -> str | None: ...


# Register each source with a sign-in here, with the variable that holds its address.
CONNECTION_CHECKS: dict[SourceKind, tuple[str, ConnectionCheck]] = {
    SourceKind.AZURE_DEVOPS: ("AZURE_DEVOPS_ORG_URL", check_azure_devops_connection),
    SourceKind.CONFLUENCE: ("CONFLUENCE_BASE_URL", check_confluence_connection),
}


@dataclass(frozen=True, slots=True)
class RunOptions:
    sources_file: Path
    metadata_file: Path | None = None
    dry_run: bool = False
    force: bool = False
    prune_metadata: bool = False
    prune_files: bool = False
    offline: bool = False  # compare the files with metadata.yaml only; needs dry_run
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


def _expand_collections_from_records(manifest: Manifest, state: SyncState) -> Manifest:
    """Replace the collections by the files that earlier runs saved for them.

    A pipeline does not always have the folder that a collection copies from.
    """
    recorded: list[DocumentEntry] = []
    for collection in manifest.collections:
        matched = recorded_collection_entries(collection, state)
        if not matched:
            logger.warning("Local collection %s has no synced file", collection.source_dir)
        recorded.extend(matched)

    # An outdated record can name a file that belongs to another document now. The newest one wins.
    recorded.sort(key=lambda entry: state.records[entry.url].last_synced_at, reverse=True)
    urls = manifest.urls
    used = {entry.destination.as_posix().lower() for entry in manifest.entries}
    entries: list[DocumentEntry] = []
    for entry in recorded:
        key = entry.destination.as_posix().lower()
        if entry.url not in urls and key not in used:
            used.add(key)
            entries.append(entry)
    return merge_manifest_entries(manifest, sorted(entries, key=lambda entry: entry.url))


def _refuse_empty_collections(
    collections: Sequence[LocalCollection],
    source: LocalSource,
    state: SyncState,
    stale: Sequence[str],
) -> None:
    """Stop before `--prune-files` deletes every copy because of a mistake.

    The folder can be empty, for example a Git submodule that is not checked out, or a new `glob`
    can have a typing error.
    """
    for collection in collections:
        if source.expand_collections([collection]):
            continue
        copies = {entry.url for entry in recorded_collection_entries(collection, state)} | {
            url
            for url, record in state.records.items()
            if record.source is SourceKind.LOCAL
            and record.destination.is_relative_to(collection.destination_dir)
        }
        if copies.intersection(stale):
            raise ConfigurationError(
                f"Local collection {collection.source_dir} matches no file, and --prune-files "
                "would delete every file that earlier runs synced from it. Check the folder and "
                "the glob, or remove the collection from the manifest"
            )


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
            else "configuration and tooling ready (run 'docvendor ping' to try the sign-in)"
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
    collections = manifest.collections

    with ExitStack() as stack:
        preloaded_local: LocalSource | None = None
        if options.offline:
            logger.info("Offline: changes at the source are not checked")
            manifest = _expand_collections_from_records(manifest, initial_state)
        else:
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
        # A filtered run does not delete the files of removed documents.
        if options.prune_files and preloaded_local is not None and not is_filtered:
            stale = initial_state.stale_urls(manifest.urls)
            _refuse_empty_collections(collections, preloaded_local, initial_state, stale)
        sources = (
            dict.fromkeys(active_manifest.source_kinds, RecordedSource(initial_state))
            if options.offline
            else _build_sources(
                stack,
                active_manifest,
                sources_root=sources_root,
                use_system_ca=options.use_system_ca,
                preloaded_local=preloaded_local,
            )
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
        progress.show(f"Checking {len(active_manifest.entries)} document(s)")
        report = service.run(
            active_manifest,
            force=options.force,
            dry_run=options.dry_run,
            prune=options.prune_metadata,
            prune_files=options.prune_files,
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


_FETCHED_FILE = PurePosixPath("source.md")
_FETCHED_ATTACHMENTS = PurePosixPath("attachments")
_REPORT_FILE = "conversion-report.md"
_PROVENANCE_FILE = "provenance.json"
_TEMP_PREFIX = ".docvendor-"
# "guide (1).docx" is a second download of "guide.docx", but "guide (2026).docx" is not.
_BROWSER_NUMBER_RE = re.compile(r" ?\(\d{1,2}\)(?=\.[^.]+$)")
# The last one marks a complete result (see swap_outputs).
_FETCH_OUTPUTS = (
    _FETCHED_FILE.name,
    _FETCHED_ATTACHMENTS.name,
    _REPORT_FILE,
    _PROVENANCE_FILE,
)
# Recorded in provenance.json with their versions.
_CONVERTER_PACKAGES = {SourceKind.CONFLUENCE: ("confluence-markdown-exporter",)}
_SECRET_KEY_RE = re.compile(
    r"token|sig$|signature|auth$|authkey|api_?key|secret|passw|pwd|jwt|credential", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class FetchOptions:
    target: str  # a URL, or the path of a downloaded file
    out: Path
    source_url: str | None = None
    force: bool = False
    use_system_ca: bool = False
    skip_hidden_sheets: bool = False  # of an Excel file


@dataclass(frozen=True, slots=True)
class FetchReport:
    result: DocumentResult
    output_dir: Path


def _refuse_access_keys(parts: SplitResult, name: str) -> None:
    """Refuse a URL with a secret, without its value. An anchor such as `#token-refresh` is fine."""
    values = parse_qsl(parts.query, keep_blank_values=True) + parse_qsl(parts.fragment)
    if secrets := sorted({key.lower() for key, _ in values if _SECRET_KEY_RE.search(key)}):
        raise ConfigurationError(
            f"{name} contains an access key ({', '.join(secrets)}), and provenance.json "
            "would record it; copy the address of the page from the browser instead"
        )


def _checked_source_url(source_url: str | None) -> str:
    """Refuse an address that is unusable as proof of origin, without repeating secrets in it."""
    if source_url is None:
        raise ConfigurationError("A file needs the address of its original: add --source-url")
    try:
        parts = urlsplit(validate_http_url(printable_url(source_url)))
    except ValueError:
        raise ConfigurationError("--source-url must be an absolute http(s) URL") from None
    if parts.username or parts.password:
        raise ConfigurationError("--source-url must not contain a user name or password")
    _refuse_access_keys(parts, "--source-url")
    return source_url


def _file_entry(target: str, source_url: str | None) -> DocumentEntry:
    path = Path(target)
    if not is_file(path):
        raise ConfigurationError(f"File not found: {path}")
    if path.suffix.lower() not in OFFICE_SUFFIXES:
        raise ConfigurationError(
            f"Cannot convert '{path.suffix}' files; use {', '.join(sorted(OFFICE_SUFFIXES))}"
        )
    return DocumentEntry(SourceKind.LOCAL, _checked_source_url(source_url), _FETCHED_FILE)


def _require_own_organization() -> None:
    if azure_devops_org_url() is None:
        raise ConfigurationError(
            "Set a valid AZURE_DEVOPS_ORG_URL first, so that the access token goes only to "
            "your own organization"
        )


def _url_entry(url: str) -> DocumentEntry:
    """Choose the source of `url`. The URL can come from an AI agent or a pull request."""
    try:
        parts = urlsplit(validate_http_url(printable_url(url)))
        host = parts.hostname or ""
    except ValueError:  # its text can repeat a password in the URL
        raise ConfigurationError("Invalid URL") from None
    if parts.username or parts.password:
        raise ConfigurationError("The URL must not contain a user name or password")
    _refuse_access_keys(parts, "The URL")
    if is_sharepoint(host):  # the browser downloads the file, and docvendor converts it
        return DocumentEntry(SourceKind.LOCAL, parse_sharepoint_url(url).url, _FETCHED_FILE)
    if "/_wiki/" in parts.path:
        raise ConfigurationError(
            "fetch cannot read an Azure DevOps wiki address; use the address of the page's file "
            "in the wiki repository, which contains '/_git/'"
        )
    if "/_git/" not in parts.path:
        return DocumentEntry(SourceKind.CONFLUENCE, url, _FETCHED_FILE)
    _require_own_organization()
    return DocumentEntry(SourceKind.AZURE_DEVOPS, url, _FETCHED_FILE)


def _is_url(target: str) -> bool:
    return target.lower().startswith(("http://", "https://"))


def _fetch_entry(target: str, source_url: str | None) -> DocumentEntry:
    if not _is_url(target):
        return _file_entry(target, source_url)
    if source_url is not None:
        raise ConfigurationError("--source-url is only for a downloaded file, not for a URL")
    return _url_entry(target)


def default_fetch_folder(target: str, source_url: str | None = None) -> Path:
    """Return a folder for `run_fetch` when the user named none. Sends no request.

    The name comes from the address, not from the title at the source. Its last part stands for
    the document, so a later fetch finds the earlier result, also with a new title or file name.
    Only a Confluence address without a page id gives another folder for a new title.
    """
    entry = _fetch_entry(target, source_url)
    match entry.source:
        case SourceKind.LOCAL:
            file_name = parse_sharepoint_url(target).name if _is_url(target) else target
            name = flat_name(Path(file_name or "sharepoint").stem, clean_address(entry.url))
        case SourceKind.AZURE_DEVOPS:
            org_url = azure_devops_org_url()
            name = parse_repo_file_url(entry.url, allowed_org_url=org_url).document_id
        case SourceKind.CONFLUENCE:
            page = parse_page_url(entry.url)
            # Page ids and titles repeat between servers.
            key = f"{urlsplit(entry.url).netloc.lower()}\0{page}"
            name = flat_name(page_name(entry.url), key)
    try:
        folder = app_data_folder() / "fetched"
    except RuntimeError as exc:  # for example a container with an unknown user
        raise ConfigurationError(f"Name a folder for the result with --out: {exc}") from exc
    earlier = sorted(folder.glob(f"*-{name.rpartition('-')[2]}"))
    return earlier[0] if earlier else folder / name


def _previous_fetch(out: Path, *, force: bool) -> tuple[str, SyncRecord] | None:
    """Return the recorded URL and record in `out`. Stop when the result there is incomplete."""
    try:
        is_other = out.exists() and not out.is_dir()
    except OSError as exc:  # for example a name that is too long
        raise ConfigurationError(f"Cannot use --out {out}: {exc}") from exc
    if is_other:
        raise ConfigurationError(f"--out is not a folder: {out}")
    records = ProvenanceRepository(out / _PROVENANCE_FILE).load().records
    if not records:
        present = [name for name in _FETCH_OUTPUTS if (out / name).exists(follow_symlinks=False)]
        if present and not force:
            raise ConfigurationError(
                f"{out} has {', '.join(present)} but no {_PROVENANCE_FILE}; "
                "use a new folder, or --force to replace them"
            )
        return None
    missing = [name for name in (_FETCHED_FILE.name, _REPORT_FILE) if not (out / name).is_file()]
    if missing and not force:
        raise ConfigurationError(
            f"The result in {out} is incomplete, {', '.join(missing)} is missing; "
            "use a new folder, or --force to fetch it again"
        )
    ((url, record),) = records.items()
    return url, record


def _another_document(out: Path, url: str) -> ConfigurationError:
    return ConfigurationError(f"{out} holds another document: {url}; use a new folder")


def _is_same_document(
    source: DocumentSource, entry: DocumentEntry, recorded: DocumentEntry
) -> bool:
    """Page ids repeat between servers, so the recorded URL must be on the configured one too."""
    try:
        source.validate(recorded)
    except ConfigurationError:
        return False
    return source.canonical_key(recorded) == source.canonical_key(entry)


def _check_again(
    source: DocumentSource, entry: DocumentEntry, record: SyncRecord, out: Path
) -> DocumentResult:
    """Compare a saved result with its source. Stop when the source changed."""
    try:
        remote = fetch_metadata(source, entry)
    except RemoteDocumentError as exc:
        logger.error("Cannot check %s: %s", entry.url, exc)
        return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc))
    if change := source_change(remote, record):
        raise ConfigurationError(
            f"{entry.url}: {change}; fetch it into a new folder to compare both "
            f"versions, or use --force to replace the result in {out}"
        )
    return DocumentResult(
        entry.url, entry.destination, SyncStatus.SKIPPED, "unchanged at the source"
    )


def _fetch_into(
    out: Path,
    source: DocumentSource,
    manifest: Manifest,
    input_file: str | None,
) -> FetchReport:
    """Build the result in a temporary folder inside `out`, then swap it in."""
    (entry,) = manifest.entries
    converters = (
        _CONVERTER_PACKAGES.get(entry.source, ())
        if input_file is None
        else (converter_package(input_file),)
    )
    replaces = any((out / name).exists() for name in _FETCH_OUTPUTS)
    report = ConversionReportProcessor()
    try:
        out.mkdir(parents=True, exist_ok=True)
        # A virus scanner can block the removal on Windows. The result is complete by then.
        with tempfile.TemporaryDirectory(
            dir=out, prefix=_TEMP_PREFIX, ignore_cleanup_errors=True
        ) as tmp:
            new_dir = Path(tmp)
            service = SyncService(
                sources={entry.source: source},
                writer=LocalDocumentWriter(new_dir),
                state_repository=ProvenanceRepository(
                    new_dir / _PROVENANCE_FILE,
                    input_file=input_file,
                    tools={name: version(name) for name in ("docvendor", *converters)},
                ),
                processors=[AgentMarkdownProcessor(report.add_check), report],
            )
            (result,) = service.run(manifest).results
            if result.status is SyncStatus.FAILED:
                return FetchReport(result, out)
            atomic_write_bytes(new_dir / _REPORT_FILE, report.text.encode())
            swap_outputs(new_dir, out, _FETCH_OUTPUTS)
    except ExportError as exc:
        logger.error("%s", exc)
        failed = DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc))
        return FetchReport(failed, out)
    except OSError as exc:
        raise ConfigurationError(f"Cannot write to {out}: {exc}") from exc
    checks = sum(finding.kind is FindingKind.CHECK for finding in report.findings)
    result = replace(
        result,
        status=SyncStatus.UPDATED if replaces else SyncStatus.CREATED,
        message=f"{checks} point(s) to check, see {out / _REPORT_FILE}",
        findings=report.findings,
    )
    return FetchReport(result, out)


def _check_skip_hidden_sheets(options: FetchOptions, file: Path | None) -> None:
    if options.skip_hidden_sheets and not (file and is_excel(file)):
        raise ConfigurationError("--skip-hidden-sheets is only for an Excel file")


def _fetch(
    entry: DocumentEntry,
    input_file: Path | None,
    options: FetchOptions,
    ask_to_include: Callable[[Sequence[str]], bool] | None,
    *,
    expected_name: str = "",
) -> FetchReport:
    """Fetch `entry` from `input_file`, or from its source when there is no file."""
    _check_skip_hidden_sheets(options, input_file)
    previous = _previous_fetch(options.out, force=options.force)
    manifest = Manifest(
        entries=(entry,),
        attachments_dir=_FETCHED_ATTACHMENTS,
        max_doc_size_bytes=0,
        conversion_details=True,
    )
    with ExitStack() as stack:
        source = (
            SOURCE_FACTORIES[entry.source](stack, manifest, use_system_ca=options.use_system_ca)
            if input_file is None
            else OfficeFileSource(
                input_file,
                expected_name=expected_name,
                skip_hidden_sheets=options.skip_hidden_sheets,
            )
        )
        source.validate(entry)
        if input_file is None:
            progress.show(f"Checking {entry.url}")
        if previous is not None:
            recorded_url, record = previous
            recorded = replace(entry, url=recorded_url)
            if record.source is not entry.source or not _is_same_document(source, entry, recorded):
                raise _another_document(options.out, recorded_url)
            if not options.force:
                result = _check_again(source, recorded, record, options.out)
                if options.skip_hidden_sheets and result.status is SyncStatus.SKIPPED:
                    result = replace(
                        result,
                        message=f"{result.message}, so the saved result stays as it is; "
                        "use --force to apply --skip-hidden-sheets",
                    )
                return FetchReport(result, options.out)
            if input_file is None:
                manifest = replace(manifest, entries=(recorded,))
        if (
            isinstance(source, OfficeFileSource)
            and ask_to_include is not None
            and not options.skip_hidden_sheets
        ):
            with progress.step("Looking for hidden sheets", announce=False):
                names = source.hidden_sheets()
            source.skip_hidden_sheets = bool(names) and not ask_to_include(names)
        return _fetch_into(options.out, source, manifest, input_file.name if input_file else None)


def _fetch_from_sharepoint(
    entry: DocumentEntry,
    options: FetchOptions,
    ask_to_include: Callable[[Sequence[str]], bool] | None,
    *,
    open_window: bool,
) -> FetchReport:
    """Download the file with the browser. Its content is needed to know if it changed."""
    require_converter()
    # A person may have to sign in, so find the errors of the user first.
    if previous := _previous_fetch(options.out, force=options.force):
        recorded_url, record = previous
        if record.source is not entry.source or address_key(recorded_url) != address_key(entry.url):
            raise _another_document(options.out, recorded_url)
    address = parse_sharepoint_url(options.target)
    if address.name:
        _check_skip_hidden_sheets(options, Path(address.name))
    if is_sharing_link(address.url):
        logger.warning(
            "The address is a sharing link, and %s records it. Some of these links open the "
            "document for everyone. Use the address of the file, or do not share the record",
            _PROVENANCE_FILE,
        )
    try:
        with downloaded_file(address.download_url, open_window=open_window) as file:
            if file.suffix.lower() not in OFFICE_SUFFIXES:
                raise RemoteDocumentError(
                    f"The browser saved {inline_code(file.name)}, but docvendor cannot convert "
                    f"'{file.suffix}' files"
                )
            return _fetch(entry, file, options, ask_to_include, expected_name=address.name)
    except RemoteDocumentError as exc:
        logger.error("Cannot fetch %s: %s", entry.url, exc)
        failed = DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc))
        return FetchReport(failed, options.out)


def run_fetch(
    options: FetchOptions,
    *,
    ask_to_include: Callable[[Sequence[str]], bool] | None = None,
    open_window: bool = False,
) -> FetchReport:
    """Fetch one document into `options.out`.

    `ask_to_include` gets the names of the hidden sheets of an Excel file. Without it, they are
    included. It is called only when the file will be converted.

    A SharePoint document comes through the browser. Set `open_window` only when a person is at
    the screen, because the browser can ask for a sign-in.

    Raises ConfigurationError for user errors, and instead of replacing files without `force`.
    """
    entry = _fetch_entry(options.target, options.source_url)
    if entry.source is not SourceKind.LOCAL:
        return _fetch(entry, None, options, ask_to_include)
    if _is_url(options.target):
        return _fetch_from_sharepoint(entry, options, ask_to_include, open_window=open_window)
    return _fetch(entry, Path(options.target), options, ask_to_include)


@dataclass(frozen=True, slots=True)
class StatusOptions:
    paths: tuple[Path, ...]  # provenance.json files, or folders to search for them
    files: Path | None = None  # folder with new copies of the downloaded files
    use_system_ca: bool = False


@dataclass(frozen=True, slots=True)
class OriginResult:
    file: Path
    status: OriginStatus
    title: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class StatusReport:
    results: tuple[OriginResult, ...]

    @property
    def has_failures(self) -> bool:
        return any(result.status is OriginStatus.FAILED for result in self.results)

    @property
    def has_changes(self) -> bool:
        changes = {OriginStatus.CHANGED, OriginStatus.INACTIVE, OriginStatus.NOT_FOUND}
        return any(result.status in changes for result in self.results)


def _provenance_files(path: Path) -> list[Path]:
    """Return `path` itself, or the records in that folder."""
    if is_file(path):
        return [path]

    def _stop(error: OSError) -> None:
        raise ConfigurationError(f"Cannot search for {_PROVENANCE_FILE}: {error}") from error

    files = []
    for folder, folders, names in path.walk(on_error=_stop):
        unfinished = [name for name in folders if name.startswith(_TEMP_PREFIX)]
        folders[:] = sorted(set(folders).difference(unfinished))
        # A `fetch` that stopped half way has the record only in its own folder. Loading the
        # missing file then gives an error, so that the document is not left out.
        if _PROVENANCE_FILE in names or any(
            is_file(folder / name / _PROVENANCE_FILE) for name in unfinished
        ):
            files.append(folder / _PROVENANCE_FILE)
    if not files:
        raise ConfigurationError(
            f"No {_PROVENANCE_FILE} found in {path}. A folder search finds only this file name. "
            f"Name a file with another name directly: docvendor status {path / '<name>.json'}"
        )
    return files


class _Fetched(NamedTuple):
    url: str
    record: SyncRecord
    input_file: str | None


def _load_record(file: Path) -> _Fetched | str:
    """Return the recorded document, or what is wrong with the file."""
    repository = ProvenanceRepository(file)
    try:
        records = repository.load().records
    except ConfigurationError as exc:
        return str(exc)
    if not records:
        return "the file is missing, because a fetch did not finish; run it again with --force"
    ((url, record),) = records.items()
    return _Fetched(url, record, repository.input_file)


class _DownloadedFiles:
    """Finds new copies of downloaded files by name, also with the number that a browser adds.

    The name in a record is not trusted, so it is compared with the files and never opened.
    """

    def __init__(self, folder: Path) -> None:
        if not folder.is_dir():
            raise ConfigurationError(f"--files is not a folder: {folder}")
        self._folder = folder

    @cached_property
    def _by_name(self) -> dict[str, list[Path]]:
        def _stop(error: OSError) -> None:
            raise error

        found: dict[str, list[Path]] = {}
        for folder, _, names in self._folder.walk(on_error=_stop):
            for path in map(folder.joinpath, names):
                if not is_file(path):
                    continue
                for name in {path.name, _BROWSER_NUMBER_RE.sub("", path.name)}:
                    found.setdefault(path_key(PurePosixPath(name)), []).append(path)
        return found

    def check(self, name: str | None, revision: str) -> tuple[OriginStatus, str]:
        if name is None:
            return OriginStatus.FAILED, "the record does not name the downloaded file"
        try:
            copies = sorted(self._by_name.get(path_key(PurePosixPath(name)), []))
            changed = [
                path for path in copies if hashlib.sha256(path.read_bytes()).hexdigest() != revision
            ]
        except OSError as exc:
            return OriginStatus.FAILED, f"cannot read the downloaded files: {exc}"
        if not copies:
            return OriginStatus.NOT_FOUND, f"no file `{name}` in {self._folder}"
        # An old copy with the recorded content must not hide a new download.
        if changed:
            return OriginStatus.CHANGED, f"other content: {', '.join(map(str, changed))}"
        return OriginStatus.UNCHANGED, f"same content: {', '.join(map(str, copies))}"


def _check_origin(
    url: str, record: SyncRecord, sources: Mapping[SourceKind, DocumentSource]
) -> tuple[OriginStatus, str]:
    try:
        entry = _url_entry(url)
        if entry.source is not record.source:
            raise ConfigurationError(f"The URL does not fit the source '{record.source}'")
        source = sources[record.source]
        source.validate(entry)
        remote = fetch_metadata(source, entry)
    except DocumentNotFoundError as exc:
        return OriginStatus.NOT_FOUND, str(exc)
    except (ConfigurationError, RemoteDocumentError) as exc:
        return OriginStatus.FAILED, str(exc)
    if remote.inactive_state:
        return OriginStatus.INACTIVE, f"the page is {remote.inactive_state}"
    if change := source_change(remote, record):
        return OriginStatus.CHANGED, change
    return OriginStatus.UNCHANGED, ""


def run_status(options: StatusOptions) -> StatusReport:
    """Check the originals of fetched documents. It writes nothing.

    Raises ConfigurationError for user errors. A problem with one document is in its result.
    """
    downloaded = None if options.files is None else _DownloadedFiles(options.files)
    files = dict.fromkeys(file for path in options.paths for file in _provenance_files(path))
    loaded = {file: _load_record(file) for file in files}
    kinds = {found.record.source for found in loaded.values() if not isinstance(found, str)}
    kinds.discard(SourceKind.LOCAL)
    if SourceKind.AZURE_DEVOPS in kinds:
        _require_own_organization()
    manifest = Manifest(entries=(), attachments_dir=_FETCHED_ATTACHMENTS)
    results = []
    with ExitStack() as stack:
        sources = {
            kind: SOURCE_FACTORIES[kind](stack, manifest, use_system_ca=options.use_system_ca)
            for kind in sorted(kinds)
        }
        progress.show(f"Checking {len(loaded)} document(s)")
        for file, found in loaded.items():
            if isinstance(found, str):
                results.append(OriginResult(file, OriginStatus.FAILED, message=found))
                continue
            url, record, input_file = found
            if record.source is not SourceKind.LOCAL:
                status, message = _check_origin(url, record, sources)
            elif downloaded is not None:
                status, message = downloaded.check(input_file, record.revision)
            else:
                status = OriginStatus.NOT_CHECKED
                message = "a downloaded file; download it again, and name its folder with --files"
            results.append(OriginResult(file, status, record.title, message))
    return StatusReport(tuple(results))


@dataclass(frozen=True, slots=True)
class PingResult:
    connection: SourceKind
    status: ConnectionStatus
    message: str


@dataclass(frozen=True, slots=True)
class PingReport:
    results: tuple[PingResult, ...]

    @property
    def has_failures(self) -> bool:
        return any(result.status is ConnectionStatus.FAILED for result in self.results)


def run_ping(*, use_system_ca: bool = False) -> PingReport:
    """Try each connection that has an address. It needs no manifest and reads no document.

    Raises ConfigurationError when no connection has an address. A problem with one connection is
    in its result.
    """
    results = []
    with ExitStack() as stack:
        for kind, (variable, check) in CONNECTION_CHECKS.items():
            try:
                message = check(stack, use_system_ca=use_system_ca)
            except (ConfigurationError, RemoteDocumentError) as exc:
                results.append(PingResult(kind, ConnectionStatus.FAILED, str(exc)))
                continue
            results.append(
                PingResult(kind, ConnectionStatus.NOT_SET, f"{variable} has no value")
                if message is None
                else PingResult(kind, ConnectionStatus.OK, message)
            )
    if all(result.status is ConnectionStatus.NOT_SET for result in results):
        variables = " or ".join(variable for variable, _ in CONNECTION_CHECKS.values())
        raise ConfigurationError(f"No connection to check: set {variables}")
    return PingReport(tuple(results))
