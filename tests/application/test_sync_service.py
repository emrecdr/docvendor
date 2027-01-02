"""Unit tests for SyncService."""

import hashlib
import logging
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path, PurePosixPath

import pytest

from docvendor.application import progress
from docvendor.application.ports import DocumentProcessor
from docvendor.application.sync_service import SyncService
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import (
    AttachmentsExportMode,
    DocumentEntry,
    DocumentResult,
    Finding,
    FindingKind,
    Manifest,
    RemoteDocument,
    SourceKind,
    StagedDocument,
    SyncReport,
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
URL_C = "https://company.atlassian.net/wiki/spaces/ENG/pages/3/C"


def make_manifest(*entries: tuple[str, str]) -> Manifest:
    return Manifest(
        entries=tuple(
            DocumentEntry(SourceKind.CONFLUENCE, url, PurePosixPath(dest)) for url, dest in entries
        ),
        attachments_dir=PurePosixPath("assets"),
    )


def make_service(
    tmp_path: Path,
    source: FakeSource,
    repo: InMemoryStateRepository,
    *processors: DocumentProcessor,
) -> SyncService:
    return SyncService(
        sources={SourceKind.CONFLUENCE: source},
        writer=FakeDocumentWriter(tmp_path),
        state_repository=repo,
        processors=processors,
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


@pytest.mark.parametrize(
    ("title", "recorded"), [(None, "Hello"), ("Release\U000e0041 guide", "Release guide")]
)
def test_record_has_the_title_of_the_exported_document(
    tmp_path: Path, title: str | None, recorded: str
) -> None:
    repo = InMemoryStateRepository()
    source = FakeSource({URL_A: make_remote("1", "7", title="Hello")}, title=title)
    make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))
    record = repo.load().get(URL_A)
    assert record is not None
    assert record.title == recorded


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
    service = make_service(tmp_path, source, repo, AppendProcessor())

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
    assert recorded.size_bytes is not None
    assert f"{recorded.size_bytes} bytes (~{recorded.size_bytes // 3} tokens)" in caplog.text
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
    manifest = make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"), (URL_C, "docs/c.md"))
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
            URL_C: make_remote(document_id="3", revision="1"),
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


def _run_with_error(tmp_path: Path, error: Exception, concurrency: int) -> SyncReport:
    """Sync three documents, and raise `error` for the second one."""

    class BrokenProcessor:
        def process(
            self, staged: StagedDocument, entry: DocumentEntry, remote: RemoteDocument
        ) -> None:
            if entry.url == URL_B:
                raise error

    source = FakeSource({URL_A: make_remote("1"), URL_B: make_remote("2"), URL_C: make_remote("3")})
    service = make_service(tmp_path, source, InMemoryStateRepository(), BrokenProcessor())
    manifest = make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"), (URL_C, "docs/c.md"))
    return service.run(manifest, concurrency=concurrency)


@pytest.mark.parametrize("concurrency", [1, 3])
def test_an_unexpected_error_fails_only_its_document(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, concurrency: int
) -> None:
    caplog.set_level(logging.DEBUG)
    report = _run_with_error(tmp_path, KeyError("size"), concurrency)

    created, failed = SyncStatus.CREATED, SyncStatus.FAILED
    assert [result.status for result in report.results] == [created, failed, created]
    assert report.results[1].message == "unexpected error KeyError: 'size'"
    (error,) = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert URL_B in error.getMessage()
    assert "--verbose" in error.getMessage()
    (details,) = [record for record in caplog.records if record.exc_info]
    assert details.levelno == logging.DEBUG


@pytest.mark.parametrize("concurrency", [1, 3])
def test_a_configuration_error_still_stops_the_run(tmp_path: Path, concurrency: int) -> None:
    with pytest.raises(ConfigurationError, match="az login"):
        _run_with_error(tmp_path, ConfigurationError("run az login"), concurrency)


def _synced(tmp_path: Path, *entries: tuple[str, str]) -> tuple[FakeSource, SyncState, SyncService]:
    """Sync `entries` once, and return what a second run needs."""
    ids = {URL_A: "1", URL_B: "2"}
    source = FakeSource({url: make_remote(document_id=ids[url]) for url, _ in entries})
    repo = InMemoryStateRepository()
    service = make_service(tmp_path, source, repo)
    service.run(make_manifest(*entries))
    return source, repo.state, service


def test_a_deleted_attachments_folder_is_restored(tmp_path: Path) -> None:
    manifest = make_manifest((URL_A, "docs/a.md"))
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    image = tmp_path / "docs/assets/1/img.png"
    image.unlink()

    check = service.run(manifest, dry_run=True)
    assert check.has_drift_or_changes
    assert "attachments missing" in check.results[0].message

    service.run(manifest)
    assert image.read_bytes() == b"png"
    assert service.run(manifest).results[0].status is SyncStatus.SKIPPED


def test_an_edited_attachment_is_reported_and_kept(tmp_path: Path) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    image = tmp_path / "docs/assets/1/img.png"
    image.write_bytes(b"edited")

    result = service.run(make_manifest((URL_A, "docs/a.md"))).results[0]

    assert result.status is SyncStatus.DRIFTED
    assert image.read_bytes() == b"edited"


def test_a_changed_setting_exports_again(tmp_path: Path) -> None:
    source, state, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    assert state.records[URL_A].settings == "attachments=referenced, provenance=off"
    manifest = replace(make_manifest((URL_A, "docs/a.md")), provenance_frontmatter=True)

    result = service.run(manifest).results[0]
    assert result.status is SyncStatus.UPDATED
    assert "settings changed" in result.message
    assert service.run(manifest).results[0].status is SyncStatus.SKIPPED

    no_attachments = replace(manifest, attachments_export=AttachmentsExportMode.DISABLED)
    assert "settings changed" in service.run(no_attachments).results[0].message
    assert len(source.exported_urls) == 3


def test_what_the_conversion_lost_is_in_the_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lost = Finding(FindingKind.CHECK, "Macro `roadmap`: 1")
    changed = Finding(FindingKind.CHANGED, "Merged table cells: 2.")
    source = FakeSource({URL_A: make_remote()}, findings=(lost, changed))
    service = make_service(tmp_path, source, InMemoryStateRepository())

    result = service.run(make_manifest((URL_A, "docs/a.md"))).results[0]

    assert result.status is SyncStatus.CREATED
    assert result.message == "not synced before; 1 point(s) to check in the conversion"
    assert result.findings == (lost, changed)
    assert "Check the conversion of docs/a.md: Macro `roadmap`: 1" in caplog.text
    assert "Merged table cells" not in caplog.text


def _files(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_prune_files_deletes_what_a_removed_document_left(tmp_path: Path) -> None:
    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    manifest = make_manifest((URL_A, "docs/a.md"))

    dry = service.run(manifest, prune_files=True, dry_run=True)
    assert dry.deleted_files == (PurePosixPath("docs/b.md"),)
    assert URL_B in state.records
    assert {"docs/b.md", "docs/assets/2/img.png"} <= _files(tmp_path)

    report = service.run(manifest, prune_files=True)
    assert report.deleted_files == (PurePosixPath("docs/b.md"),)
    assert report.pruned
    assert URL_B not in state.records
    assert _files(tmp_path) == {"docs/a.md", "docs/assets/1/img.png"}


@pytest.mark.parametrize("edited", ["docs/b.md", "docs/assets/2/img.png"])
def test_prune_files_keeps_an_edited_document_and_its_record(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, edited: str
) -> None:
    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    (tmp_path / edited).write_bytes(b"my edit")

    report = service.run(make_manifest((URL_A, "docs/a.md")), prune_files=True)

    assert report.deleted_files == ()
    assert URL_B in state.records  # the next run reports it again
    assert {"docs/b.md", "docs/assets/2/img.png"} <= _files(tmp_path)
    assert "docs/b.md was not deleted" in caplog.text


def test_prune_files_deletes_the_old_file_of_a_moved_document(tmp_path: Path) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    moved = make_manifest((URL_A, "new/a.md"))

    dry = service.run(moved, prune_files=True, dry_run=True)
    assert dry.deleted_files == (PurePosixPath("docs/a.md"),)
    assert _files(tmp_path) == {"docs/a.md", "docs/assets/1/img.png"}

    assert service.run(moved, prune_files=True).deleted_files == dry.deleted_files
    assert _files(tmp_path) == {"new/a.md", "new/assets/1/img.png"}


def test_prune_files_keeps_attachments_that_the_moved_document_still_uses(tmp_path: Path) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    service.run(make_manifest((URL_A, "docs/renamed.md")), prune_files=True)
    assert _files(tmp_path) == {"docs/renamed.md", "docs/assets/1/img.png"}


def test_prune_files_never_deletes_a_file_that_another_document_uses_now(tmp_path: Path) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    swapped = make_manifest((URL_A, "docs/b.md"), (URL_B, "docs/a.md"))
    assert service.run(swapped, prune_files=True).deleted_files == ()
    assert {"docs/a.md", "docs/b.md"} <= _files(tmp_path)


def test_prune_files_after_a_change_of_case_keeps_the_file(tmp_path: Path) -> None:
    """On Windows and macOS, `docs/A.md` and `docs/a.md` are the same file."""
    *_, service = _synced(tmp_path, (URL_A, "docs/A.md"))
    assert service.run(make_manifest((URL_A, "docs/a.md")), prune_files=True).deleted_files == ()


def test_a_failed_move_deletes_nothing(tmp_path: Path) -> None:
    source, _, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    source.export_error = ExportError("boom")
    assert service.run(make_manifest((URL_A, "new/a.md")), prune_files=True).deleted_files == ()
    assert "docs/a.md" in _files(tmp_path)


def test_a_preview_names_no_old_file_of_a_document_that_fails(tmp_path: Path) -> None:
    source, _, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    source.remotes[URL_A] = RemoteDocumentError("HTTP 500")
    moved = make_manifest((URL_A, "new/a.md"))
    assert service.run(moved, prune_files=True, dry_run=True).deleted_files == ()
    assert service.run(moved, prune_files=True).deleted_files == ()


@pytest.mark.parametrize("destination", ["docs/a.md", "new/a.md"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_a_document_with_a_new_url_that_fails_keeps_its_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, destination: str, dry_run: bool
) -> None:
    source, state, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    source.remotes[URL_B] = RemoteDocumentError("HTTP 500")

    report = service.run(make_manifest((URL_B, destination)), prune_files=True, dry_run=dry_run)

    assert report.deleted_files == ()
    assert _files(tmp_path) == {"docs/a.md", "docs/assets/1/img.png"}
    assert URL_A in state.records
    assert "can be the same document with a new URL" in caplog.text


def test_an_interrupted_run_names_the_old_file_of_a_moved_document(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))

    def _stop(_result: DocumentResult, _done: int, _total: int) -> None:
        raise KeyboardInterrupt

    moved = make_manifest((URL_A, "new/a.md"), (URL_B, "new/b.md"))
    with pytest.raises(KeyboardInterrupt):
        service.run(moved, prune_files=True, on_document_done=_stop)
    assert "old file docs/a.md was left in place" in caplog.text
    assert "docs/b.md" not in caplog.text  # its record still knows the old file


@pytest.mark.parametrize(
    ("document_id", "destination"), [("../../src", "docs/b.md"), ("2", "docs/../docs/b.md")]
)
def test_prune_files_refuses_a_record_that_points_elsewhere(
    tmp_path: Path, document_id: str, destination: str
) -> None:
    """`metadata.yaml` can come from a pull request."""
    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    (tmp_path / "src").mkdir()
    (tmp_path / "src/img.png").write_bytes(b"png")
    crafted = replace(
        state.records[URL_B], document_id=document_id, destination=PurePosixPath(destination)
    )
    state.upsert(URL_B, crafted)

    report = service.run(make_manifest((URL_A, "docs/a.md")), prune_files=True)

    assert report.deleted_files == ()
    assert {"src/img.png", "docs/b.md"} <= _files(tmp_path)


def test_a_move_in_the_same_folder_keeps_an_edited_attachment(tmp_path: Path) -> None:
    source, _, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    (tmp_path / "docs/assets/1/img.png").write_bytes(b"my edit")
    moved = make_manifest((URL_A, "docs/b.md"))

    kept = service.run(moved, prune_files=True)
    assert kept.results[0].status is SyncStatus.DRIFTED
    assert kept.deleted_files == ()
    assert _files(tmp_path) == {"docs/a.md", "docs/assets/1/img.png"}
    assert (tmp_path / "docs/assets/1/img.png").read_bytes() == b"my edit"

    source.remotes[URL_A] = make_remote(document_id="1", revision="6")
    changed = service.run(moved, prune_files=True).results[0]
    assert "local edits will be overwritten" in changed.message


def test_a_move_back_to_a_folder_with_old_attachments_is_not_an_edit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _, _, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    service.run(make_manifest((URL_A, "new/a.md")))
    (tmp_path / "docs/assets/1/img.png").write_bytes(b"unknown")
    result = service.run(make_manifest((URL_A, "docs/a.md"))).results[0]
    assert result.status is SyncStatus.UPDATED
    assert "Existing attachments in docs/assets/1 will be overwritten" in caplog.text


def test_a_new_url_warns_before_it_overwrites_an_edited_attachment(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source, _, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    source.remotes[URL_B] = make_remote(document_id="1")
    service.run(make_manifest((URL_B, "docs/a.md")), dry_run=True)
    assert "will be overwritten" not in caplog.text

    (tmp_path / "docs/assets/1/img.png").write_bytes(b"my edit")
    service.run(make_manifest((URL_B, "docs/a.md")))
    assert "Existing attachments in docs/assets/1 will be overwritten" in caplog.text


def test_prune_metadata_with_prune_files_keeps_the_record_of_a_file_that_stays(
    tmp_path: Path,
) -> None:
    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    (tmp_path / "docs/b.md").write_bytes(b"my edit")
    report = service.run(make_manifest((URL_A, "docs/a.md")), prune=True, prune_files=True)
    assert report.stale_urls == (URL_B,)
    assert URL_B in state.records


@pytest.mark.parametrize("manifest_entry", [(URL_B, "docs/b.md"), (URL_A, "new/a.md")])
def test_two_records_for_one_file_are_cleaned_up_together(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, manifest_entry: tuple[str, str]
) -> None:
    """A document got a new URL and new content, and the record of the old URL is still there."""
    old_url = f"{URL_A}-old"
    source = FakeSource(
        {
            old_url: make_remote(document_id="1"),
            URL_A: make_remote(document_id="1", revision="6"),
            URL_B: make_remote(document_id="2"),
        }
    )
    repo = InMemoryStateRepository()
    service = make_service(tmp_path, source, repo)
    service.run(make_manifest((old_url, "docs/a.md")))
    record = repo.state.records[old_url]
    service.run(make_manifest((URL_A, "docs/a.md")))
    outdated = replace(
        record, content_sha256="old", last_synced_at=record.last_synced_at - timedelta(days=1)
    )
    repo.state.upsert(old_url, outdated)
    caplog.clear()

    manifest = make_manifest(manifest_entry)
    dry = service.run(manifest, prune_files=True, dry_run=True)
    assert dry.deleted_files == (PurePosixPath("docs/a.md"),)
    assert service.run(manifest, prune_files=True).deleted_files == dry.deleted_files
    assert "was not deleted" not in caplog.text
    assert set(repo.state.records) == {manifest_entry[0]}


def test_an_interrupted_clean_up_names_the_old_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _stop(_self: object, _path: PurePosixPath) -> None:
        raise KeyboardInterrupt

    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    monkeypatch.setattr(FakeDocumentWriter, "remove", _stop)
    with pytest.raises(KeyboardInterrupt):
        service.run(make_manifest((URL_A, "new/a.md")), prune_files=True)
    assert "old file docs/a.md was left in place" in caplog.text


def test_an_edited_old_file_of_a_moved_document_is_kept_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    (tmp_path / "docs/a.md").write_bytes(b"my edit")
    report = service.run(make_manifest((URL_A, "new/a.md")), prune_files=True)
    assert report.deleted_files == ()
    assert (tmp_path / "docs/a.md").read_bytes() == b"my edit"
    assert "docs/a.md was not deleted" in caplog.text


def test_a_file_that_cannot_be_deleted_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _locked(_self: object, path: PurePosixPath) -> None:
        raise ExportError(f"cannot delete {path}: locked")

    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    monkeypatch.setattr(FakeDocumentWriter, "remove", _locked)
    report = service.run(make_manifest((URL_A, "docs/a.md")), prune_files=True)
    assert report.deleted_files == ()
    assert report.stale_urls == (URL_B,)
    assert URL_B in state.records
    assert "locked" in caplog.text


def test_a_file_that_cannot_be_read_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, state, service = _synced(tmp_path, (URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    monkeypatch.setattr(FakeDocumentWriter, "read_bytes", lambda _self, _path: None)
    service.run(make_manifest((URL_A, "docs/a.md")), prune_files=True)
    assert "docs/b.md" in _files(tmp_path)
    assert URL_B in state.records


def test_a_moved_document_does_not_warn_about_a_file_that_is_gone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    (tmp_path / "docs/a.md").unlink()
    service.run(make_manifest((URL_A, "new/a.md")))
    assert "left in place" not in caplog.text


@pytest.mark.parametrize("prune_files", [True, False])
def test_a_change_of_case_warns_about_the_old_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, prune_files: bool
) -> None:
    """On Linux, `docs/A.md` stays as a second file. On Windows and macOS, it is the only one."""
    *_, service = _synced(tmp_path, (URL_A, "docs/A.md"))
    service.run(make_manifest((URL_A, "docs/a.md")), prune_files=prune_files)
    assert "old file docs/A.md was left in place" in caplog.text
    assert "case-sensitive" in caplog.text


def test_a_moved_document_without_prune_files_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    *_, service = _synced(tmp_path, (URL_A, "docs/a.md"))
    service.run(make_manifest((URL_A, "new/a.md")))
    assert "docs/a.md" in _files(tmp_path)
    assert "old file docs/a.md was left in place" in caplog.text


def test_each_export_shows_its_steps(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    source = FakeSource({URL_A: make_remote("1", title="A"), URL_B: make_remote("2", title="B")})
    service = make_service(tmp_path, source, InMemoryStateRepository())
    manifest = make_manifest((URL_A, "docs/a.md"), (URL_B, "docs/b.md"))
    with caplog.at_level(logging.INFO, logger=progress.logger.name):
        service.run(manifest)
        steps = caplog.messages
        caplog.clear()
        service.run(manifest)
    assert steps == [
        f'{step} "{title}"' for title in "AB" for step in ("Fetching", "Reformatting", "Saving")
    ]
    assert caplog.messages == []  # unchanged documents
