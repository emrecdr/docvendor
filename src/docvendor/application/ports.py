"""Ports: interfaces the application needs. Adapters implement them."""

from contextlib import AbstractContextManager
from pathlib import Path, PurePosixPath
from typing import Protocol

from docvendor.domain.models import (
    DocumentEntry,
    RemoteDocument,
    StagedDocument,
    SyncState,
)


class DocumentSource(Protocol):
    """A remote source documents are gathered from (e.g. Confluence, Azure DevOps)."""

    def validate(self, entry: DocumentEntry) -> None:
        """Raise ConfigurationError if this source cannot handle `entry`."""
        ...

    def canonical_key(self, entry: DocumentEntry) -> str:
        """Return a normalized key identifying the logical remote document for duplicate checks."""
        ...

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        """Cheap metadata lookup (no content). Raise RemoteDocumentError on failure."""
        ...

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        """Write Markdown (and assets) into `staging_dir`. Raise ExportError on failure.

        Contract: assets go under `staging_dir / assets_prefix`, and asset links inside the
        Markdown are relative links starting with `assets_prefix`.
        """
        ...


class DocumentProcessor(Protocol):
    """Post-export processor that transforms a staged document before installation."""

    def process(self, staged: StagedDocument, entry: DocumentEntry, remote: RemoteDocument) -> None:
        """Modify files in the staging directory in place. Raise ExportError on failure."""
        ...


class DocumentWriter(Protocol):
    """Saves documents into the local output tree."""

    def exists(self, destination: PurePosixPath) -> bool:
        """True if the destination file already exists."""
        ...

    def read_bytes(self, destination: PurePosixPath) -> bytes | None:
        """Return existing local file bytes for drift checks, or None if unavailable."""
        ...

    def assets_sha256(self, assets_destination: PurePosixPath) -> str | None:
        """Return one hash for all files in the folder, or None when it has no file.

        For a folder that cannot be read, return a text that is not equal to any hash.
        """
        ...

    def remove(self, path: PurePosixPath) -> None:
        """Delete a file, or a folder with its content. Raise ExportError on failure."""
        ...

    def staging(self) -> AbstractContextManager[Path]:
        """Context manager giving a fresh temporary directory, removed afterwards."""
        ...

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        """Move the staged document to its final place. Raise ExportError on failure."""
        ...


class StateRepository(Protocol):
    """Loads and saves the sync state (metadata.yaml, or provenance.json for `fetch`)."""

    def load(self) -> SyncState:
        """Raise ConfigurationError if the stored state is unreadable."""
        ...

    def save(self, state: SyncState) -> None:
        """Persist the state atomically."""
        ...
