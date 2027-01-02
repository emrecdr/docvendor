"""Domain models. Plain frozen dataclasses: no I/O, no third-party imports."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath


def _tag_characters(text: str) -> str:
    return "".join(chr(0xE0000 + ord(char)) for char in text)


# Only the flags of England, Scotland and Wales use tag characters: their code, after a black flag.
_TAG_CHAR_RE = re.compile(
    f"(\U0001f3f4(?:{'|'.join(map(_tag_characters, ('gbeng', 'gbsct', 'gbwls')))})\U000e007f)"
    "|[\U000e0000-\U000e007f]"
)


class AttachmentsExportMode(StrEnum):
    """If the attachments and images of a document are saved."""

    REFERENCED = "referenced"
    DISABLED = "disabled"


class SourceKind(StrEnum):
    """Where a document comes from. Add a member here when adding a new source."""

    CONFLUENCE = "confluence"
    AZURE_DEVOPS = "azure_devops"
    LOCAL = "local"


class SyncStatus(StrEnum):
    """Outcome of syncing one document."""

    CREATED = "CREATED"
    UPDATED = "UPDATED"
    SKIPPED = "SKIPPED"
    DRIFTED = "DRIFTED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class DocumentEntry:
    """One manifest entry: fetch `url` from `source` and save it at `destination`."""

    source: SourceKind
    url: str
    destination: PurePosixPath  # relative to the manifest directory, ends with ".md"


@dataclass(frozen=True, slots=True)
class LocalCollection:
    """Bulk local Markdown folder/glob rule expanded into DocumentEntry items."""

    source_dir: PurePosixPath
    destination_dir: PurePosixPath
    glob: str = "**/*.md"

    @property
    def source(self) -> SourceKind:
        return SourceKind.LOCAL


@dataclass(frozen=True, slots=True)
class Manifest:
    """The validated content of sources.yaml."""

    entries: tuple[DocumentEntry, ...]
    attachments_dir: PurePosixPath
    attachments_export: AttachmentsExportMode = AttachmentsExportMode.REFERENCED
    provenance_frontmatter: bool = False
    llms_txt: PurePosixPath | None = None
    llms_full_txt: PurePosixPath | None = None
    llms_title: str | None = None  # H1 of llms.txt / llms-full.txt; None keeps the defaults
    llms_description: str | None = None  # their summary blockquote; None keeps the defaults
    max_doc_size_bytes: int = 65_536
    collections: tuple[LocalCollection, ...] = ()
    # `fetch` only: sources also report attachments, comments and links to the source.
    conversion_details: bool = False

    @property
    def source_kinds(self) -> frozenset[SourceKind]:
        kinds = {entry.source for entry in self.entries}
        kinds.update(col.source for col in self.collections)
        return frozenset(kinds)

    @property
    def urls(self) -> frozenset[str]:
        return frozenset(entry.url for entry in self.entries)

    def assets_path(self, destination: PurePosixPath, document_id: str) -> PurePosixPath:
        """Return the folder with the attachments of the document that is saved as `destination`."""
        return destination.parent / self.attachments_dir / document_id

    @property
    def output_settings(self) -> str:
        """The settings that change the content of a synced file, for its record."""
        provenance = "on" if self.provenance_frontmatter else "off"
        return f"attachments={self.attachments_export}, provenance={provenance}"

    def __post_init__(self) -> None:
        if self.max_doc_size_bytes < 0:
            raise ValueError("max_doc_size_bytes must be >= 0")


def _is_aware(dt: datetime) -> bool:
    return dt.tzinfo is not None and dt.utcoffset() is not None


@dataclass(frozen=True, slots=True)
class RemoteDocument:
    """Lightweight remote metadata used for change detection (no content)."""

    document_id: str
    title: str
    revision: str  # Confluence: version number as text; Git sources: commit/object id
    last_modified: datetime | None  # timezone-aware UTC; None if the source has no timestamp
    content_addressed: bool = False  # True when revision hashes exact file bytes (e.g. Git SHA-1)
    inactive_state: str | None = None  # for example "archived" or "trashed" in Confluence

    def __post_init__(self) -> None:
        if self.last_modified is not None and not _is_aware(self.last_modified):
            raise ValueError("last_modified must be timezone-aware")
        object.__setattr__(self, "title", without_tag_characters(self.title))


class OriginStatus(StrEnum):
    """What `docvendor status` found out about the original of a fetched document."""

    UNCHANGED = "UNCHANGED"
    CHANGED = "CHANGED"
    INACTIVE = "INACTIVE"
    NOT_FOUND = "NOT_FOUND"
    NOT_CHECKED = "NOT_CHECKED"
    FAILED = "FAILED"


class ConnectionStatus(StrEnum):
    """What `docvendor ping` found out about one connection."""

    OK = "OK"
    FAILED = "FAILED"
    NOT_SET = "NOT_SET"


class FindingKind(StrEnum):
    """Section of the conversion report that lists a finding."""

    CHECK = "check"  # a person must compare this with the original
    CHANGED = "changed"  # conversion changed this on purpose


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing that conversion lost or changed."""

    kind: FindingKind
    text: str


@dataclass(frozen=True, slots=True)
class StagedDocument:
    """A document exported into a temporary staging directory, ready to be saved."""

    markdown_file: Path
    assets_dir: Path | None = None
    findings: tuple[Finding, ...] = ()
    title: str | None = None  # as the text names itself; None keeps RemoteDocument.title

    def __post_init__(self) -> None:
        if self.title is not None:
            object.__setattr__(self, "title", without_tag_characters(self.title))


@dataclass(frozen=True, slots=True)
class SyncRecord:
    """What we know about a document after its last successful sync."""

    source: SourceKind
    document_id: str
    title: str
    destination: PurePosixPath
    revision: str
    last_modified: datetime | None
    last_synced_at: datetime
    content_sha256: str | None = None
    size_bytes: int | None = None
    assets_sha256: str | None = None  # None without attachments, and in records of older versions
    settings: str | None = None  # Manifest.output_settings; None in records of older versions

    def __post_init__(self) -> None:
        if self.size_bytes is not None and self.size_bytes < 0:
            raise ValueError("size_bytes must be >= 0")
        if not _is_aware(self.last_synced_at):
            raise ValueError("last_synced_at must be timezone-aware")
        if self.last_modified is not None and not _is_aware(self.last_modified):
            raise ValueError("last_modified must be timezone-aware")


@dataclass(slots=True)
class SyncState:
    """All sync records, keyed by manifest URL. Mutated by the sync service."""

    records: dict[str, SyncRecord] = field(default_factory=dict)
    last_run_at: datetime | None = None

    def get(self, url: str) -> SyncRecord | None:
        return self.records.get(url)

    def upsert(self, url: str, record: SyncRecord) -> None:
        self.records[url] = record

    def remove(self, url: str) -> None:
        self.records.pop(url, None)

    def stale_urls(self, configured_urls: Iterable[str]) -> list[str]:
        """URLs that have a record but are no longer in the manifest (sorted)."""
        configured = set(configured_urls)
        return sorted(url for url in self.records if url not in configured)


@dataclass(frozen=True, slots=True)
class DocumentResult:
    """Result line for one document in the final report."""

    url: str
    destination: PurePosixPath
    status: SyncStatus
    message: str = ""
    elapsed_seconds: float | None = None
    findings: tuple[Finding, ...] = ()


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Result of a whole run."""

    results: tuple[DocumentResult, ...]
    stale_urls: tuple[str, ...] = ()
    pruned: bool = False
    deleted_files: tuple[PurePosixPath, ...] = ()
    dry_run: bool = False
    elapsed_seconds: float = 0.0
    index_error: str | None = None  # llms.txt / llms-full.txt could not be updated after sync

    @property
    def has_failures(self) -> bool:
        return any(result.status is SyncStatus.FAILED for result in self.results)

    @property
    def has_drift_or_changes(self) -> bool:
        return any(
            result.status in {SyncStatus.CREATED, SyncStatus.UPDATED, SyncStatus.DRIFTED}
            for result in self.results
        )

    def count(self, status: SyncStatus) -> int:
        return sum(1 for result in self.results if result.status is status)


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """Result of one pre-flight diagnostic check."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Aggregated pre-flight checks produced by --doctor."""

    checks: tuple[DoctorCheck, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


def without_tag_characters(text: str) -> str:
    """Remove characters that have no visible form, but that a language model can read as text."""
    return _TAG_CHAR_RE.sub(lambda match: match[1] or "", text)


def estimate_tokens(size_bytes: int) -> int:
    """Estimate the tokens of a text. Language models of 2026 need more of them than older ones."""
    return size_bytes // 3


def is_safe_relative_id(value: str) -> bool:
    """Return True when `value` is a non-empty, traversal-free relative POSIX identifier."""
    if not value or "\\" in value or "\x00" in value or value.startswith("/"):
        return False
    segments = value.split("/")
    return all(seg not in ("", ".", "..") for seg in segments)
