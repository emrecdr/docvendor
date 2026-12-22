"""Use case: sync every manifest entry (gather -> detect -> export -> process -> save)."""

import hashlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import PurePosixPath

from docvendor.application.ports import (
    DocumentProcessor,
    DocumentSource,
    DocumentWriter,
    StateRepository,
)
from docvendor.domain.change_detection import Action, decide
from docvendor.domain.errors import ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    DocumentResult,
    Manifest,
    RemoteDocument,
    SourceKind,
    SyncRecord,
    SyncReport,
    SyncState,
    SyncStatus,
    is_safe_relative_id,
)

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    """Current UTC time without microseconds (keeps metadata.yaml readable)."""
    return datetime.now(UTC).replace(microsecond=0)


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
        filtered: bool = False,
        concurrency: int = 1,
        on_document_done: Callable[[DocumentResult, int, int], None] | None = None,
    ) -> SyncReport:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        run_started = time.monotonic()
        state = self._state_repository.load()
        results_list = self._run_entries(
            manifest,
            state,
            force=force,
            dry_run=dry_run,
            concurrency=concurrency,
            on_document_done=on_document_done,
        )

        stale: list[str] = []
        if not filtered:
            stale = state.stale_urls(manifest.urls)
            for url in stale:
                logger.warning("Metadata entry %s is no longer in the manifest", url)

        pruned = False
        if prune and stale and not dry_run:
            for url in stale:
                state.remove(url)
            state.last_run_at = self._clock()
            self._state_repository.save(state)
            pruned = True

        return SyncReport(
            results=tuple(results_list),
            stale_urls=tuple(stale),
            pruned=pruned,
            dry_run=dry_run,
            elapsed_seconds=round(time.monotonic() - run_started, 3),
        )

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
        written_files = frozenset(
            (record.destination, record.content_sha256) for record in state.records.values()
        )
        if concurrency == 1 or total <= 1:
            results: list[DocumentResult] = []
            for idx, entry in enumerate(manifest.entries, start=1):
                timed_result, new_record = self._sync_entry_timed(
                    entry,
                    state.get(entry.url),
                    manifest,
                    written_files=written_files,
                    force=force,
                    dry_run=dry_run,
                )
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
                pool.submit(
                    self._sync_entry_timed,
                    entry,
                    state.get(entry.url),
                    manifest,
                    written_files=written_files,
                    force=force,
                    dry_run=dry_run,
                ): idx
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

    def _sync_entry_timed(
        self,
        entry: DocumentEntry,
        record: SyncRecord | None,
        manifest: Manifest,
        *,
        written_files: frozenset[tuple[PurePosixPath, str | None]],
        force: bool,
        dry_run: bool,
    ) -> tuple[DocumentResult, SyncRecord | None]:
        doc_started = time.monotonic()
        raw_result, new_record = self._sync_entry(
            entry,
            record,
            manifest.attachments_dir,
            max_doc_size_bytes=manifest.max_doc_size_bytes,
            written_files=written_files,
            force=force,
            dry_run=dry_run,
        )
        timed_result = replace(raw_result, elapsed_seconds=round(time.monotonic() - doc_started, 3))
        return timed_result, new_record

    def _sync_entry(
        self,
        entry: DocumentEntry,
        record: SyncRecord | None,
        attachments_dir: PurePosixPath,
        *,
        max_doc_size_bytes: int,
        written_files: frozenset[tuple[PurePosixPath, str | None]],
        force: bool,
        dry_run: bool,
    ) -> tuple[DocumentResult, SyncRecord | None]:
        source = self._sources[entry.source]
        try:
            remote = source.fetch_remote(entry)
            if not is_safe_relative_id(remote.document_id):
                raise RemoteDocumentError(f"Unsafe document_id rejected: {remote.document_id!r}")
        except RemoteDocumentError as exc:
            logger.error("Cannot check %s: %s", entry.url, exc)
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc)), None

        existed = self._writer.exists(entry.destination)
        local_sha256: str | None = None
        if existed:
            local_bytes = self._writer.read_bytes(entry.destination)
            if local_bytes is not None:
                local_sha256 = hashlib.sha256(local_bytes).hexdigest()

        decision = decide(
            remote=remote,
            record=record,
            destination=entry.destination,
            destination_exists=existed,
            force=force,
            local_sha256=local_sha256,
        )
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
        elif existed and not force and (entry.destination, local_sha256) not in written_files:
            logger.warning(
                "Existing file %s will be overwritten; docvendor has no record of its content (%s)",
                entry.destination,
                entry.url,
            )
        if record is not None and record.destination != entry.destination:
            logger.warning(
                "Destination of %s changed; old file %s was left in place",
                entry.url,
                record.destination,
            )
        if dry_run:
            return (
                DocumentResult(
                    entry.url, entry.destination, status, f"would export: {decision.reason}"
                ),
                None,
            )

        assets_prefix = attachments_dir / remote.document_id
        try:
            content_sha256, size_bytes = self._export_and_install(
                source,
                entry,
                remote,
                assets_prefix=assets_prefix,
                max_doc_size_bytes=max_doc_size_bytes,
            )
        except ExportError as exc:
            logger.error("Cannot export %s: %s", entry.url, exc)
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc)), None

        now = self._clock()
        new_record = SyncRecord(
            source=entry.source,
            document_id=remote.document_id,
            title=remote.title,
            destination=entry.destination,
            revision=remote.revision,
            last_modified=remote.last_modified,
            last_synced_at=now,
            content_sha256=content_sha256,
            size_bytes=size_bytes,
        )
        return (
            DocumentResult(entry.url, entry.destination, status, decision.reason),
            new_record,
        )

    def _export_and_install(
        self,
        source: DocumentSource,
        entry: DocumentEntry,
        remote: RemoteDocument,
        *,
        assets_prefix: PurePosixPath,
        max_doc_size_bytes: int,
    ) -> tuple[str, int]:
        with self._writer.staging() as staging_dir:
            staged = source.export(entry, remote, staging_dir, assets_prefix)
            for processor in self._processors:
                processor.process(staged, entry, remote)
            try:
                staged_bytes = staged.markdown_file.read_bytes()
            except OSError as exc:
                raise ExportError(f"cannot read staged file {entry.destination}: {exc}") from exc
            content_sha256 = hashlib.sha256(staged_bytes).hexdigest()
            size_bytes = len(staged_bytes)
            if max_doc_size_bytes > 0 and size_bytes > max_doc_size_bytes:
                logger.warning(
                    "Document %s is %d bytes (~%d tokens), exceeding max_doc_size_bytes (%d)",
                    entry.destination,
                    size_bytes,
                    size_bytes // 4,
                    max_doc_size_bytes,
                )
            self._writer.install(
                staged, entry.destination, entry.destination.parent / assets_prefix
            )
        return content_sha256, size_bytes
