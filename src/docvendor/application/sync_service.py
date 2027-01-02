"""Use case: sync every manifest entry (gather -> detect -> export -> process -> save)."""

import hashlib
import logging
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import PurePosixPath

from docvendor.application import progress
from docvendor.application.ports import (
    DocumentProcessor,
    DocumentSource,
    DocumentWriter,
    StateRepository,
)
from docvendor.domain.change_detection import Action, decide
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    DocumentResult,
    Finding,
    FindingKind,
    Manifest,
    RemoteDocument,
    SourceKind,
    SyncRecord,
    SyncReport,
    SyncState,
    SyncStatus,
    estimate_tokens,
    is_safe_relative_id,
)

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    """Current UTC time without microseconds (keeps metadata.yaml readable)."""
    return datetime.now(UTC).replace(microsecond=0)


def path_key(path: PurePosixPath) -> str:
    """Return the same key for paths that are one file on Windows or macOS."""
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _report_points(manifest: Manifest, entry: DocumentEntry, findings: Sequence[Finding]) -> str:
    """Log what a person must check, and return a note for the result."""
    points = [item.text for item in findings if item.kind is FindingKind.CHECK]
    if not manifest.conversion_details:  # `fetch` writes them to a report instead
        for text in points:
            logger.warning("Check the conversion of %s: %s", entry.destination, text)
    return f"; {len(points)} point(s) to check in the conversion" if points else ""


def fetch_metadata(source: DocumentSource, entry: DocumentEntry) -> RemoteDocument:
    """Read the metadata of a document. A slow source shows that it still runs."""
    with progress.step(f"Checking {entry.url}", announce=False):
        return source.fetch_remote(entry)


class SyncService:
    """Orchestrates one sync run. Knows nothing about YAML, HTTP or cme."""

    def __init__(
        self,
        *,
        sources: Mapping[SourceKind, DocumentSource],
        writer: DocumentWriter,
        state_repository: StateRepository,
        processors: Sequence[DocumentProcessor] = (),
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sources = sources
        self._writer = writer
        self._state_repository = state_repository
        self._processors = processors
        self._clock = clock

    def run(
        self,
        manifest: Manifest,
        *,
        force: bool = False,
        dry_run: bool = False,
        prune: bool = False,
        prune_files: bool = False,
        filtered: bool = False,
        concurrency: int = 1,
        on_document_done: Callable[[DocumentResult, int, int], None] | None = None,
    ) -> SyncReport:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        run_started = time.monotonic()
        state = self._state_repository.load()
        earlier_records = dict(state.records)
        try:
            results = self._run_entries(
                manifest,
                state,
                force=force,
                dry_run=dry_run,
                concurrency=concurrency,
                on_document_done=on_document_done,
            )
            stale = [] if filtered else state.stale_urls(manifest.urls)
            for url in stale:
                logger.warning("Metadata entry %s is no longer in the manifest", url)
            # A document that failed, or that has local edits, is still at its old destination.
            written = {
                result.url
                for result in results
                if result.status in {SyncStatus.CREATED, SyncStatus.UPDATED}
            }
            moved = {
                entry.url: old
                for entry in manifest.entries
                if entry.url in written
                and (old := earlier_records.get(entry.url)) is not None
                and old.destination != entry.destination
            }
            deleted: list[PurePosixPath] = []
            removed: list[str] = []
            if prune_files:
                deleted, removed = self._delete_old_files(
                    manifest, moved, state, stale, results, dry_run=dry_run
                )
            elif not dry_run:
                self._warn_about_old_files(manifest, moved)
        except BaseException:
            # The records name the new destinations already, so a later run cannot find these files.
            moved = {
                url: old
                for url, old in earlier_records.items()
                if state.records[url].destination != old.destination
            }
            self._warn_about_old_files(manifest, moved)
            raise
        if prune and not prune_files:
            removed = stale
        pruned = False
        if removed and not dry_run:
            for url in removed:
                state.remove(url)
            state.last_run_at = self._clock()
            self._state_repository.save(state)
            pruned = removed == stale
            if not pruned:
                stale = [url for url in stale if url not in removed]

        return SyncReport(
            results=tuple(results),
            stale_urls=tuple(stale),
            pruned=pruned,
            deleted_files=tuple(deleted),
            dry_run=dry_run,
            elapsed_seconds=round(time.monotonic() - run_started, 3),
        )

    def _warn_about_old_files(self, manifest: Manifest, moved: Mapping[str, SyncRecord]) -> None:
        destinations = {entry.url: entry.destination for entry in manifest.entries}
        in_use = set(destinations.values())
        for url, old in moved.items():
            if old.destination in in_use or not self._writer.exists(old.destination):
                continue
            if path_key(old.destination) == path_key(destinations[url]):
                logger.warning(
                    "Destination of %s changed only in its upper and lower case letters. On a "
                    "case-sensitive system, the old file %s was left in place: delete it there",
                    url,
                    old.destination,
                )
            else:
                logger.warning(
                    "Destination of %s changed; old file %s was left in place. Later runs do not "
                    "know it: delete it by hand, or move documents with --prune-files",
                    url,
                    old.destination,
                )

    def _delete_old_files(
        self,
        manifest: Manifest,
        moved: Mapping[str, SyncRecord],
        state: SyncState,
        stale: Sequence[str],
        results: Sequence[DocumentResult],
        *,
        dry_run: bool,
    ) -> tuple[list[PurePosixPath], list[str]]:
        """Delete the files that no document uses any more.

        Return the deleted files and the stale URLs that have no file left. A dry run returns the
        same without a change.
        """
        destinations = {entry.url: entry.destination for entry in manifest.entries}
        in_use = set(destinations.values())
        for url, record in state.records.items():
            if url not in stale:
                current = destinations[url] if url in moved else record.destination
                in_use |= {current, manifest.assets_path(current, record.document_id)}
        settled = set(map(path_key, in_use))

        deleted: list[PurePosixPath] = []
        same_path = {}
        for url, old in moved.items():
            if path_key(old.destination) == path_key(destinations[url]):
                same_path[url] = old
            else:
                self._delete_files(manifest, old, settled, deleted, dry_run=dry_run)
        if not dry_run:
            self._warn_about_old_files(manifest, same_path)

        if stale and any(
            result.status is SyncStatus.FAILED and state.get(result.url) is None
            for result in results
        ):
            logger.warning(
                "The files of removed documents stay, because a new document failed: it can be "
                "the same document with a new URL"
            )
            return deleted, []
        # Two records can name one file, after a change of the URL. The newest one describes it.
        newest_first = sorted(
            stale, key=lambda url: state.records[url].last_synced_at, reverse=True
        )
        removed = {
            url
            for url in newest_first
            if self._delete_files(manifest, state.records[url], settled, deleted, dry_run=dry_run)
        }
        return deleted, [url for url in stale if url in removed]

    def _file_sha256(self, path: PurePosixPath) -> str | None:
        """Return None when there is no file, or when it is not readable."""
        content = self._writer.read_bytes(path)
        return None if content is None else hashlib.sha256(content).hexdigest()

    def _delete_files(
        self,
        manifest: Manifest,
        old: SyncRecord,
        settled: set[str],
        deleted: list[PurePosixPath],
        *,
        dry_run: bool,
    ) -> bool:
        """Delete what `old` describes, and return True when nothing of it is left.

        `settled` has the paths that are in use or deleted already. An edited file is kept with its
        attachments: it can hold work that exists nowhere else.
        """
        # metadata.yaml can come from a pull request, and its paths decide what is deleted.
        if not all(map(is_safe_relative_id, (old.destination.as_posix(), old.document_id))):
            logger.warning("%s was not deleted: its metadata entry is not valid", old.destination)
            return False
        assets = manifest.assets_path(old.destination, old.document_id)
        file_sha256 = self._file_sha256(old.destination)
        has_file = path_key(old.destination) not in settled and self._writer.exists(old.destination)
        assets_sha256 = self._writer.assets_sha256(assets)
        has_assets = path_key(assets) not in settled and assets_sha256 is not None
        file_edited = file_sha256 is None or file_sha256 != old.content_sha256
        if (has_file and file_edited) or (has_assets and assets_sha256 != old.assets_sha256):
            logger.warning(
                "%s was not deleted: the file or its attachments differ from what docvendor wrote",
                old.destination,
            )
            return False
        try:
            if has_assets and not dry_run:
                self._writer.remove(assets)
            if has_file and not dry_run:
                self._writer.remove(old.destination)
        except ExportError as exc:
            logger.warning("%s was not deleted: %s", old.destination, exc)
            return False
        settled |= {path_key(old.destination), path_key(assets)}
        if has_file:
            deleted.append(old.destination)
        return True

    def _commit_record(self, state: SyncState, url: str, new_record: SyncRecord | None) -> None:
        if new_record is None:
            return
        state.upsert(url, new_record)
        state.last_run_at = new_record.last_synced_at
        self._state_repository.save(state)  # flush after every document

    def _run_entries(
        self,
        manifest: Manifest,
        state: SyncState,
        *,
        force: bool,
        dry_run: bool,
        concurrency: int,
        on_document_done: Callable[[DocumentResult, int, int], None] | None,
    ) -> list[DocumentResult]:
        total = len(manifest.entries)
        # Records are keyed by URL. After a URL change, this still finds the files of docvendor.
        # It is a copy, because the main thread changes the state while the workers run.
        written = frozenset(
            path_and_hash
            for record in state.records.values()
            for path_and_hash in (
                (record.destination, record.content_sha256),
                (
                    manifest.assets_path(record.destination, record.document_id),
                    record.assets_sha256,
                ),
            )
        )

        def sync_entry(
            entry: DocumentEntry, record: SyncRecord | None
        ) -> tuple[DocumentResult, SyncRecord | None]:
            started = time.monotonic()
            try:
                result, new_record = self._sync_entry(
                    entry,
                    record,
                    manifest,
                    written=written,
                    force=force,
                    dry_run=dry_run,
                )
            except ConfigurationError:  # such as a missing sign-in: it stops every document
                raise
            except Exception as exc:
                # A fault of docvendor. Name the document, and go on with the others.
                message = f"unexpected error {type(exc).__name__}: {exc}"
                logger.error("Cannot sync %s: %s (--verbose shows details)", entry.url, message)
                logger.debug("Details of the unexpected error", exc_info=True)
                result = DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, message)
                new_record = None
            elapsed = round(time.monotonic() - started, 3)
            return replace(result, elapsed_seconds=elapsed), new_record

        if concurrency == 1 or total <= 1:
            results: list[DocumentResult] = []
            for idx, entry in enumerate(manifest.entries, start=1):
                timed_result, new_record = sync_entry(entry, state.get(entry.url))
                self._commit_record(state, entry.url, new_record)
                results.append(timed_result)
                if on_document_done is not None:
                    on_document_done(timed_result, idx, total)
            return results

        results_by_index: list[DocumentResult | None] = [None] * total
        completed_count = 0
        pool = ThreadPoolExecutor(max_workers=min(concurrency, total))
        try:
            future_to_idx = {
                pool.submit(sync_entry, entry, state.get(entry.url)): idx
                for idx, entry in enumerate(manifest.entries)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                timed_result, new_record = future.result()
                self._commit_record(state, manifest.entries[idx].url, new_record)
                results_by_index[idx] = timed_result
                completed_count += 1
                if on_document_done is not None:
                    on_document_done(timed_result, completed_count, total)
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)
        return [result for result in results_by_index if result is not None]

    def _sync_entry(
        self,
        entry: DocumentEntry,
        record: SyncRecord | None,
        manifest: Manifest,
        *,
        written: frozenset[tuple[PurePosixPath, str | None]],
        force: bool,
        dry_run: bool,
    ) -> tuple[DocumentResult, SyncRecord | None]:
        source = self._sources[entry.source]
        try:
            remote = fetch_metadata(source, entry)
            if not is_safe_relative_id(remote.document_id):
                raise RemoteDocumentError(f"Unsafe document_id rejected: {remote.document_id!r}")
        except RemoteDocumentError as exc:
            logger.error("Cannot check %s: %s", entry.url, exc)
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc)), None

        existed = self._writer.exists(entry.destination)
        local_sha256 = self._file_sha256(entry.destination)
        assets = manifest.assets_path(entry.destination, remote.document_id)
        local_assets_sha256 = self._writer.assets_sha256(assets)

        decision = decide(
            remote=remote,
            record=record,
            destination=entry.destination,
            destination_exists=existed,
            force=force,
            local_sha256=local_sha256,
            local_assets_sha256=local_assets_sha256,
            settings=manifest.output_settings,
        )
        state_note = ""
        if remote.inactive_state:
            logger.warning("The page is %r at the source: %s", remote.inactive_state, entry.url)
            state_note = f"; the page is {remote.inactive_state}"
            decision = replace(decision, reason=decision.reason + state_note)
        if decision.action is Action.DRIFT:
            logger.warning("Local drift detected in %s: %s", entry.destination, decision.reason)
            return (
                DocumentResult(entry.url, entry.destination, SyncStatus.DRIFTED, decision.reason),
                None,
            )
        if decision.action is Action.SKIP:
            return (
                DocumentResult(entry.url, entry.destination, SyncStatus.SKIPPED, decision.reason),
                None,
            )

        status = SyncStatus.UPDATED if existed else SyncStatus.CREATED
        if decision.local_drifted:
            logger.warning(
                "Local edits in %s will be overwritten (%s)", entry.destination, entry.url
            )
        elif not force:
            if existed and (entry.destination, local_sha256) not in written:
                logger.warning(
                    "Existing file %s will be overwritten; docvendor has no record of its content "
                    "(%s)",
                    entry.destination,
                    entry.url,
                )
            in_folder = record is not None and record.destination.parent == entry.destination.parent
            if (
                not in_folder
                and local_assets_sha256
                and (assets, local_assets_sha256) not in written
            ):
                logger.warning(
                    "Existing attachments in %s will be overwritten; docvendor has no record of "
                    "their content (%s)",
                    assets,
                    entry.url,
                )
        if dry_run:
            return (
                DocumentResult(
                    entry.url, entry.destination, status, f"would export: {decision.reason}"
                ),
                None,
            )

        try:
            new_record, findings = self._export_and_install(source, entry, remote, manifest)
        except ExportError as exc:
            logger.error("Cannot export %s: %s", entry.url, exc)
            message = f"{exc}{state_note}"
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, message), None

        message = decision.reason + _report_points(manifest, entry, findings)
        return (
            DocumentResult(entry.url, entry.destination, status, message, findings=findings),
            new_record,
        )

    def _export_and_install(
        self,
        source: DocumentSource,
        entry: DocumentEntry,
        remote: RemoteDocument,
        manifest: Manifest,
    ) -> tuple[SyncRecord, tuple[Finding, ...]]:
        assets_prefix = manifest.attachments_dir / remote.document_id
        with self._writer.staging() as staging_dir:
            with progress.step(f'Fetching "{remote.title}"'):
                staged = source.export(entry, remote, staging_dir, assets_prefix)
            with progress.step(f'Reformatting "{remote.title}"'):
                for processor in self._processors:
                    processor.process(staged, entry, remote)
            try:
                staged_bytes = staged.markdown_file.read_bytes()
            except OSError as exc:
                raise ExportError(f"cannot read staged file {entry.destination}: {exc}") from exc
            size_bytes = len(staged_bytes)
            if 0 < manifest.max_doc_size_bytes < size_bytes:
                logger.warning(
                    "Document %s is %d bytes (~%d tokens), exceeding max_doc_size_bytes (%d)",
                    entry.destination,
                    size_bytes,
                    estimate_tokens(size_bytes),
                    manifest.max_doc_size_bytes,
                )
            assets = manifest.assets_path(entry.destination, remote.document_id)
            with progress.step(f'Saving "{remote.title}"'):
                self._writer.install(staged, entry.destination, assets)
        record = SyncRecord(
            source=entry.source,
            document_id=remote.document_id,
            title=staged.title or remote.title,
            destination=entry.destination,
            revision=remote.revision,
            last_modified=remote.last_modified,
            last_synced_at=self._clock(),
            content_sha256=hashlib.sha256(staged_bytes).hexdigest(),
            size_bytes=size_bytes,
            assets_sha256=self._writer.assets_sha256(assets) if staged.assets_dir else None,
            settings=manifest.output_settings,
        )
        return record, staged.findings
