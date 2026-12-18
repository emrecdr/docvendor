"""Unit tests for domain models."""

from datetime import UTC, datetime
from pathlib import PurePosixPath

import pytest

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
)

NOW = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)


def _record(url: str, doc_id: str) -> SyncRecord:
    return SyncRecord(
        source=SourceKind.CONFLUENCE,
        document_id=doc_id,
        title="Title",
        destination=PurePosixPath(f"docs/{doc_id}.md"),
        revision="1",
        last_modified=NOW,
        last_synced_at=NOW,
    )


def test_sync_state_crud_and_stale_urls() -> None:
    state = SyncState()
    rec_a = _record("https://x/a", "1")
    rec_b = _record("https://x/b", "2")
    rec_c = _record("https://x/c", "3")

    state.upsert("https://x/c", rec_c)
    state.upsert("https://x/a", rec_a)
    state.upsert("https://x/b", rec_b)

    assert state.get("https://x/a") == rec_a
    assert state.get("https://x/missing") is None
    assert state.stale_urls(["https://x/b"]) == ["https://x/a", "https://x/c"]

    state.remove("https://x/a")
    state.remove("https://x/missing")
    assert state.get("https://x/a") is None
    assert state.stale_urls(["https://x/b"]) == ["https://x/c"]


def test_sync_report_counts_and_failures() -> None:
    ok_report = SyncReport(
        results=(
            DocumentResult("https://x/1", PurePosixPath("docs/1.md"), SyncStatus.CREATED),
            DocumentResult("https://x/2", PurePosixPath("docs/2.md"), SyncStatus.SKIPPED),
        )
    )
    assert not ok_report.has_failures
    assert ok_report.count(SyncStatus.CREATED) == 1
    assert ok_report.count(SyncStatus.SKIPPED) == 1
    assert ok_report.count(SyncStatus.FAILED) == 0

    fail_report = SyncReport(
        results=(
            DocumentResult("https://x/1", PurePosixPath("docs/1.md"), SyncStatus.CREATED),
            DocumentResult("https://x/2", PurePosixPath("docs/2.md"), SyncStatus.FAILED, "err"),
        )
    )
    assert fail_report.has_failures
    assert fail_report.count(SyncStatus.FAILED) == 1


def test_manifest_properties() -> None:
    manifest = Manifest(
        entries=(
            DocumentEntry(SourceKind.CONFLUENCE, "https://x/1", PurePosixPath("docs/1.md")),
            DocumentEntry(SourceKind.CONFLUENCE, "https://x/2", PurePosixPath("docs/2.md")),
        ),
        attachments_dir=PurePosixPath("assets"),
    )
    assert isinstance(manifest.source_kinds, frozenset)
    assert isinstance(manifest.urls, frozenset)
    assert manifest.source_kinds == frozenset({SourceKind.CONFLUENCE})
    assert manifest.urls == frozenset({"https://x/1", "https://x/2"})


def test_domain_model_invariants() -> None:
    naive = datetime(2026, 12, 11, 10, 30)  # noqa: DTZ001
    with pytest.raises(ValueError, match="max_doc_size_bytes"):
        Manifest(entries=(), attachments_dir=PurePosixPath("assets"), max_doc_size_bytes=-1)
    with pytest.raises(ValueError, match="last_modified must be timezone-aware"):
        RemoteDocument(document_id="1", title="T", revision="1", last_modified=naive)
    with pytest.raises(ValueError, match="size_bytes"):
        SyncRecord(
            source=SourceKind.CONFLUENCE,
            document_id="1",
            title="T",
            destination=PurePosixPath("docs/1.md"),
            revision="1",
            last_modified=None,
            last_synced_at=NOW,
            size_bytes=-5,
        )
    with pytest.raises(ValueError, match="last_synced_at must be timezone-aware"):
        SyncRecord(
            source=SourceKind.CONFLUENCE,
            document_id="1",
            title="T",
            destination=PurePosixPath("docs/1.md"),
            revision="1",
            last_modified=None,
            last_synced_at=naive,
        )
    with pytest.raises(ValueError, match="last_modified must be timezone-aware"):
        SyncRecord(
            source=SourceKind.CONFLUENCE,
            document_id="1",
            title="T",
            destination=PurePosixPath("docs/1.md"),
            revision="1",
            last_modified=naive,
            last_synced_at=NOW,
        )
