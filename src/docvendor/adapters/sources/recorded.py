"""DocumentSource that answers from metadata.yaml, for a check without network and credentials."""

from pathlib import Path, PurePosixPath

from docvendor.domain.errors import ExportError
from docvendor.domain.models import DocumentEntry, RemoteDocument, StagedDocument, SyncState


class RecordedSource:
    """Reports each document as unchanged since its last sync, so only local changes are left."""

    def __init__(self, state: SyncState) -> None:
        self._state = state

    def validate(self, entry: DocumentEntry) -> None:
        """Accept every URL: this source sends no request."""

    def canonical_key(self, entry: DocumentEntry) -> str:
        return entry.url

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        record = self._state.get(entry.url)
        if record is None:  # reported as "not synced before", whatever these values are
            return RemoteDocument("unknown", title="", revision="", last_modified=None)
        return RemoteDocument(
            record.document_id, record.title, record.revision, record.last_modified
        )

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        del entry, remote, staging_dir, assets_prefix
        raise ExportError("an offline check cannot export")
