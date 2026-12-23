"""Test doubles for the application ports."""

import hashlib
import shutil
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    RemoteDocument,
    SourceKind,
    StagedDocument,
    SyncRecord,
    SyncState,
)

FIXED_NOW = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)
DEFAULT_MODIFIED = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)


def make_remote(
    document_id: str = "1",
    revision: str = "1",
    last_modified: datetime | None = DEFAULT_MODIFIED,
    title: str = "Page",
) -> RemoteDocument:
    return RemoteDocument(
        document_id=document_id, title=title, revision=revision, last_modified=last_modified
    )


def make_record(remote: RemoteDocument, destination: str = "docs/a.md") -> SyncRecord:
    return SyncRecord(
        source=SourceKind.CONFLUENCE,
        document_id=remote.document_id,
        title=remote.title,
        destination=PurePosixPath(destination),
        revision=remote.revision,
        last_modified=remote.last_modified,
        last_synced_at=FIXED_NOW,
    )


class FakeSource:
    """In-memory DocumentSource. `remotes` maps URL -> RemoteDocument or an error to raise."""

    def __init__(
        self,
        remotes: dict[str, RemoteDocument | RemoteDocumentError] | None = None,
        export_error: ExportError | None = None,
        *,
        key_map: Mapping[str, str] | None = None,
        invalid_urls: set[str] | None = None,
        findings: tuple[Finding, ...] = (),
        title: str | None = None,
    ) -> None:
        self.remotes = remotes if remotes is not None else {}
        self.export_error = export_error
        self._key_map = key_map or {}
        self._invalid_urls = invalid_urls or set()
        self._findings = findings
        self._title = title
        self.exported_urls: list[str] = []

    def validate(self, entry: DocumentEntry) -> None:
        if entry.url in self._invalid_urls:
            raise ConfigurationError("bad URL syntax")

    def canonical_key(self, entry: DocumentEntry) -> str:
        return self._key_map.get(entry.url, entry.url)

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        result = self.remotes[entry.url]
        if isinstance(result, RemoteDocumentError):
            raise result
        return result

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        self.exported_urls.append(entry.url)
        if self.export_error is not None:
            raise self.export_error
        markdown = staging_dir / "page.md"
        markdown.write_text(
            f"# Page {remote.title}\n![img]({assets_prefix.as_posix()}/img.png)\n",
            encoding="utf-8",
        )
        assets = staging_dir / assets_prefix
        assets.mkdir(parents=True)
        (assets / "img.png").write_bytes(b"png")
        return StagedDocument(markdown, assets, self._findings, self._title)


class InMemoryStateRepository:
    """StateRepository that keeps the state in memory and counts saves."""

    def __init__(self, state: SyncState | None = None) -> None:
        self.state = state if state is not None else SyncState()
        self.save_count = 0

    def load(self) -> SyncState:
        return self.state

    def save(self, state: SyncState) -> None:
        self.state = state
        self.save_count += 1


class FakeDocumentWriter:
    """DocumentWriter backed by a test directory (`tmp_path`), independent of adapters."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def exists(self, destination: PurePosixPath) -> bool:
        return (self._root / destination).is_file()

    def read_bytes(self, destination: PurePosixPath) -> bytes | None:
        target = self._root / destination
        return target.read_bytes() if target.is_file() else None

    def assets_sha256(self, assets_destination: PurePosixPath) -> str | None:
        files = sorted(p for p in (self._root / assets_destination).glob("**/*") if p.is_file())
        content = b"".join(path.name.encode() + path.read_bytes() for path in files)
        return hashlib.sha256(content).hexdigest() if files else None

    def remove(self, path: PurePosixPath) -> None:
        target = self._root / path
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)

    @contextmanager
    def staging(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        target_assets = self._root / assets_destination
        if target_assets.exists():
            shutil.rmtree(target_assets)
        if staged.assets_dir is not None and staged.assets_dir.is_dir():
            shutil.copytree(staged.assets_dir, target_assets)
        target = self._root / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(staged.markdown_file.read_bytes())
