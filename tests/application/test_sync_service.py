"""Unit tests for SyncService."""

import hashlib
import logging
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path, PurePosixPath

import pytest

from docvendor.application.sync_service import SyncService
from docvendor.domain.errors import ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    Manifest,
    RemoteDocument,
    SourceKind,
    StagedDocument,
    SyncState,
    SyncStatus,
)
from tests.fakes import (
    DEFAULT_MODIFIED,
    FIXED_NOW,
    FakeDocumentWriter,
    FakeSource,
    InMemoryStateRepository,
    make_record,
    make_remote,
)

URL_A = "https://company.atlassian.net/wiki/spaces/ENG/pages/1/A"
URL_B = "https://company.atlassian.net/wiki/spaces/ENG/pages/2/B"


def make_manifest(*entries: tuple[str, str]) -> Manifest:
    return Manifest(
        entries=tuple(
            DocumentEntry(SourceKind.CONFLUENCE, url, PurePosixPath(dest)) for url, dest in entries
        ),
        attachments_dir=PurePosixPath("assets"),
    )


def make_service(tmp_path: Path, source: FakeSource, repo: InMemoryStateRepository) -> SyncService:
    return SyncService(
        sources={SourceKind.CONFLUENCE: source},
        writer=FakeDocumentWriter(tmp_path),
        state_repository=repo,
        clock=lambda: FIXED_NOW,
    )


def test_first_run_exports_and_records(tmp_path: Path) -> None:
    source = FakeSource({URL_A: make_remote(document_id="1", revision="3")})
    repo = InMemoryStateRepository()

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.CREATED]
    assert (tmp_path / "docs/a.md").is_file()
    assert (tmp_path / "docs/assets/1/img.png").is_file()
    assert repo.state.records[URL_A].revision == "3"
    assert repo.state.records[URL_A].last_synced_at == FIXED_NOW
    assert repo.save_count == 1


def test_unchanged_document_is_skipped(tmp_path: Path) -> None:
    remote = make_remote(document_id="1", revision="1")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(remote)}))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("existing", encoding="utf-8")
    source = FakeSource({URL_A: remote})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.SKIPPED]
    assert source.exported_urls == []
    assert repo.save_count == 0


def test_new_revision_is_updated(tmp_path: Path) -> None:
    old_remote = make_remote(document_id="1", revision="1")
    new_remote = make_remote(document_id="1", revision="2")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(old_remote)}))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("old", encoding="utf-8")
    source = FakeSource({URL_A: new_remote})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.UPDATED]
    assert repo.state.records[URL_A].revision == "2"
    assert source.exported_urls == [URL_A]


def test_timestamp_change_only_is_updated(tmp_path: Path) -> None:
    old_remote = make_remote(document_id="1", revision="1", last_modified=DEFAULT_MODIFIED)
    new_remote = make_remote(
        document_id="1", revision="1", last_modified=DEFAULT_MODIFIED + timedelta(minutes=5)
    )
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(old_remote)}))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("old", encoding="utf-8")
    source = FakeSource({URL_A: new_remote})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.UPDATED]


def test_missing_local_file_is_recreated(tmp_path: Path) -> None:
    remote = make_remote(document_id="1", revision="1")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(remote)}))
    source = FakeSource({URL_A: remote})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.CREATED]
    assert (tmp_path / "docs/a.md").is_file()


def test_destination_change_exports_to_new_path(tmp_path: Path) -> None:
    remote = make_remote(document_id="1", revision="1")
    old_record = make_record(remote, destination="docs/old.md")
    repo = InMemoryStateRepository(SyncState(records={URL_A: old_record}))
    old_file = tmp_path / "docs/old.md"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("old location", encoding="utf-8")
    source = FakeSource({URL_A: remote})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.CREATED]
    assert (tmp_path / "docs/a.md").is_file()
    assert old_file.is_file()
    assert repo.state.records[URL_A].destination == PurePosixPath("docs/a.md")


def test_an_archived_page_is_synced_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = FakeSource(
        {
            URL_A: replace(make_remote(document_id="1"), inactive_state="archived"),
            URL_B: make_remote(document_id="2"),
        }
    )
    service = make_service(tmp_path, source, InMemoryStateRepository())
    manifest = make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"))

    first = service.run(manifest)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        second = service.run(manifest)

    assert [(r.status, r.message) for r in (*first.results, *second.results)] == [
        (SyncStatus.CREATED, "not synced before; the page is archived"),
        (SyncStatus.CREATED, "not synced before"),
        (SyncStatus.SKIPPED, "unchanged; the page is archived"),
        (SyncStatus.SKIPPED, "unchanged"),
    ]
    assert [record.getMessage() for record in caplog.records] == [
        f"The page is 'archived' at the source: {URL_A}"
    ]


def test_a_failed_export_of_an_archived_page_names_the_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Confluence Cloud refuses the images of an archived page."""
    remote = replace(make_remote(document_id="1"), inactive_state="archived\x1b[2K")
    source = FakeSource({URL_A: remote}, export_error=ExportError("no image"))

    report = make_service(tmp_path, source, InMemoryStateRepository()).run(
        make_manifest((URL_A, "docs/a.md"))
    )

    assert [(r.status, r.message) for r in report.results] == [
        (SyncStatus.FAILED, "no image; the page is archived\x1b[2K")
    ]
    assert "\x1b" not in caplog.text  # the log is not cleaned later, unlike the result


@pytest.mark.parametrize("old_destination", [None, "docs/old.md", "docs/a.md"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_overwriting_a_file_without_a_recorded_hash_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, old_destination: str | None, dry_run: bool
) -> None:
    remote = make_remote(document_id="1", revision="2")
    old_remote = make_remote(document_id="1", revision="1")
    records = {URL_A: make_record(old_remote, old_destination)} if old_destination else {}
    repo = InMemoryStateRepository(SyncState(records=records))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("written by hand", encoding="utf-8")
    service = make_service(tmp_path, FakeSource({URL_A: remote}), repo)

    with caplog.at_level(logging.WARNING):
        report = service.run(make_manifest((URL_A, "docs/a.md")), dry_run=dry_run)

    assert [r.status for r in report.results] == [SyncStatus.UPDATED]
    assert "Existing file docs/a.md will be overwritten" in caplog.text


@pytest.mark.parametrize(
    ("edited", "force", "warns"),
    [(False, False, False), (True, False, True), (True, True, False)],
)
def test_overwriting_a_file_after_a_url_change_warns_only_when_it_was_edited(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, edited: bool, force: bool, warns: bool
) -> None:
    source = FakeSource({URL_A: make_remote(document_id="1"), URL_B: make_remote(document_id="1")})
    service = make_service(tmp_path, source, InMemoryStateRepository())
    service.run(make_manifest((URL_A, "docs/a.md")))
    if edited:
        (tmp_path / "docs/a.md").write_text("edited by hand", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        service.run(make_manifest((URL_B, "docs/a.md")), force=force)

    assert ("Existing file docs/a.md will be overwritten" in caplog.text) is warns


def test_force_reexports_unchanged(tmp_path: Path) -> None:
    remote = make_remote(document_id="1", revision="1")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(remote)}))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("existing", encoding="utf-8")
    source = FakeSource({URL_A: remote})

    report = make_service(tmp_path, source, repo).run(
        make_manifest((URL_A, "docs/a.md")), force=True
    )

    assert [r.status for r in report.results] == [SyncStatus.UPDATED]
    assert source.exported_urls == [URL_A]


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    remote_b = make_remote(document_id="2", revision="1")
    repo = InMemoryStateRepository(
        SyncState(records={URL_B: make_record(remote_b, destination="docs/b.md")})
    )
    existing_b = tmp_path / "docs/b.md"
    existing_b.parent.mkdir(parents=True)
    existing_b.write_text("b", encoding="utf-8")
    source = FakeSource({URL_A: make_remote(document_id="1"), URL_B: remote_b})

    report = make_service(tmp_path, source, repo).run(
        make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md")), dry_run=True
    )

    assert [r.status for r in report.results] == [SyncStatus.CREATED, SyncStatus.SKIPPED]
    assert report.results[0].message.startswith("would export")
    assert not (tmp_path / "docs/a.md").exists()
    assert repo.save_count == 0
    assert source.exported_urls == []


def test_remote_error_marks_failed_and_continues(tmp_path: Path) -> None:
    old_remote_a = make_remote(document_id="1", revision="1")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(old_remote_a)}))
    source = FakeSource(
        {
            URL_A: RemoteDocumentError("HTTP 404: page not found"),
            URL_B: make_remote(document_id="2", revision="1"),
        }
    )

    report = make_service(tmp_path, source, repo).run(
        make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    )

    assert [r.status for r in report.results] == [SyncStatus.FAILED, SyncStatus.CREATED]
    assert "404" in report.results[0].message
    assert repo.state.records[URL_A].revision == "1"
    assert report.has_failures


def test_export_error_keeps_old_file_and_record(tmp_path: Path) -> None:
    old_remote = make_remote(document_id="1", revision="1")
    new_remote = make_remote(document_id="1", revision="2")
    repo = InMemoryStateRepository(SyncState(records={URL_A: make_record(old_remote)}))
    dest = tmp_path / "docs/a.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("old", encoding="utf-8")
    source = FakeSource({URL_A: new_remote}, export_error=ExportError("boom"))

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.FAILED]
    assert dest.read_text(encoding="utf-8") == "old"
    assert repo.state.records[URL_A].revision == "1"


def test_stale_entries_reported_not_pruned_by_default(tmp_path: Path) -> None:
    remote_b = make_remote(document_id="2", revision="1")
    repo = InMemoryStateRepository(
        SyncState(records={URL_B: make_record(remote_b, destination="docs/b.md")})
    )
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert report.stale_urls == (URL_B,)
    assert URL_B in repo.state.records
    assert report.pruned is False


def test_prune_removes_stale_entries(tmp_path: Path) -> None:
    remote_b = make_remote(document_id="2", revision="1")
    repo = InMemoryStateRepository(
        SyncState(records={URL_B: make_record(remote_b, destination="docs/b.md")})
    )
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})

    report = make_service(tmp_path, source, repo).run(
        make_manifest((URL_A, "docs/a.md")), prune=True
    )

    assert URL_B not in repo.state.records
    assert report.pruned is True
    assert repo.save_count == 2


def test_prune_ignored_in_dry_run(tmp_path: Path) -> None:
    remote_b = make_remote(document_id="2", revision="1")
    repo = InMemoryStateRepository(
        SyncState(records={URL_B: make_record(remote_b, destination="docs/b.md")})
    )
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})

    report = make_service(tmp_path, source, repo).run(
        make_manifest((URL_A, "docs/a.md")), prune=True, dry_run=True
    )

    assert URL_B in repo.state.records
    assert report.pruned is False
    assert repo.save_count == 0


def test_processors_run_before_install(tmp_path: Path) -> None:
    class AppendProcessor:
        def process(
            self, staged: StagedDocument, entry: DocumentEntry, remote: RemoteDocument
        ) -> None:
            content = staged.markdown_file.read_text(encoding="utf-8")
            staged.markdown_file.write_text(f"{content}\nprocessed\n", encoding="utf-8")

    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})
    repo = InMemoryStateRepository()
    service = SyncService(
        sources={SourceKind.CONFLUENCE: source},
        writer=FakeDocumentWriter(tmp_path),
        state_repository=repo,
        processors=(AppendProcessor(),),
        clock=lambda: FIXED_NOW,
    )

    service.run(make_manifest((URL_A, "docs/a.md")))

    assert (tmp_path / "docs/a.md").read_text(encoding="utf-8").endswith("processed\n")


def test_reexport_replaces_old_assets(tmp_path: Path) -> None:
    old_asset = tmp_path / "docs/assets/1/old.png"
    old_asset.parent.mkdir(parents=True)
    old_asset.write_bytes(b"old")
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})
    repo = InMemoryStateRepository()

    make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")), force=True)

    assert not old_asset.exists()
    assert (tmp_path / "docs/assets/1/img.png").is_file()


def test_unsafe_document_id_fails_before_export(tmp_path: Path) -> None:
    source = FakeSource({URL_A: make_remote(document_id="../../evil", revision="1")})
    repo = InMemoryStateRepository()

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.FAILED]
    assert "Unsafe document_id" in report.results[0].message
    assert source.exported_urls == []


def test_sync_service_records_hash_size_warns_oversized_and_detects_drift(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})
    repo = InMemoryStateRepository()
    manifest = Manifest(
        entries=(DocumentEntry(SourceKind.CONFLUENCE, URL_A, PurePosixPath("docs/a.md")),),
        attachments_dir=PurePosixPath("assets"),
        max_doc_size_bytes=5,
    )
    progress_calls: list[tuple[SyncStatus, int, int]] = []

    with caplog.at_level(logging.WARNING):
        report1 = make_service(tmp_path, source, repo).run(
            manifest,
            on_document_done=lambda res, i, n: progress_calls.append((res.status, i, n)),
        )

    assert [r.status for r in report1.results] == [SyncStatus.CREATED]
    assert progress_calls == [(SyncStatus.CREATED, 1, 1)]
    assert report1.elapsed_seconds >= 0.0
    assert "max_doc_size_bytes (5)" in caplog.text

    dest = tmp_path / "docs/a.md"
    recorded = repo.state.records[URL_A]
    assert recorded.size_bytes == len(dest.read_bytes())
    assert recorded.content_sha256 == hashlib.sha256(dest.read_bytes()).hexdigest()

    # Modify local file manually -> DRIFTED
    dest.write_text("edited locally\n", encoding="utf-8")
    report2 = make_service(tmp_path, source, repo).run(manifest)
    assert [r.status for r in report2.results] == [SyncStatus.DRIFTED]
    assert report2.has_drift_or_changes is True


def test_sync_service_filtered_skips_stale_warnings_and_pruning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    remote_b = make_remote(document_id="2", revision="1")
    repo = InMemoryStateRepository(
        SyncState(records={URL_B: make_record(remote_b, destination="docs/b.md")})
    )
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})

    with caplog.at_level(logging.WARNING):
        report = make_service(tmp_path, source, repo).run(
            make_manifest((URL_A, "docs/a.md")), prune=True, filtered=True
        )

    assert report.stale_urls == ()
    assert report.pruned is False
    assert URL_B in repo.state.records
    assert "no longer in the manifest" not in caplog.text


def test_concurrency_preserves_order_and_serializes_state(tmp_path: Path) -> None:
    url_c = "https://company.atlassian.net/wiki/spaces/ENG/pages/3/C"
    manifest = make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"), (url_c, "docs/c.md"))
    barrier = threading.Barrier(3, timeout=2.0)

    class ConcurrentSource(FakeSource):
        def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
            barrier.wait()
            if entry.url == URL_A:
                time.sleep(0.03)
            return super().fetch_remote(entry)

    class LockingRepo(InMemoryStateRepository):
        def __init__(self) -> None:
            super().__init__()
            self.active_saves = 0
            self.max_concurrent_saves = 0
            self._guard = threading.Lock()

        def save(self, state: SyncState) -> None:
            with self._guard:
                self.active_saves += 1
                self.max_concurrent_saves = max(self.max_concurrent_saves, self.active_saves)
            time.sleep(0.01)
            with self._guard:
                super().save(state)
                self.active_saves -= 1

    source = ConcurrentSource(
        {
            URL_A: make_remote(document_id="1", revision="1"),
            URL_B: make_remote(document_id="2", revision="1"),
            url_c: make_remote(document_id="3", revision="1"),
        }
    )
    repo = LockingRepo()
    callbacks: list[tuple[int, int]] = []

    report = make_service(tmp_path, source, repo).run(
        manifest, concurrency=3, on_document_done=lambda _res, i, n: callbacks.append((i, n))
    )

    assert [r.destination for r in report.results] == [
        PurePosixPath("docs/a.md"),
        PurePosixPath("docs/b.md"),
        PurePosixPath("docs/c.md"),
    ]
    assert [r.status for r in report.results] == [
        SyncStatus.CREATED,
        SyncStatus.CREATED,
        SyncStatus.CREATED,
    ]
    assert repo.max_concurrent_saves == 1
    assert repo.save_count == 3
    assert callbacks == [(1, 3), (2, 3), (3, 3)]


def test_concurrency_below_one_raises(tmp_path: Path) -> None:
    repo = InMemoryStateRepository()
    source = FakeSource({URL_A: make_remote(document_id="1", revision="1")})
    with pytest.raises(ValueError, match="concurrency"):
        make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")), concurrency=0)
