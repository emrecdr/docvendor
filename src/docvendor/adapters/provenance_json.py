"""Reads and writes provenance.json, the state of one document saved by `docvendor fetch`."""

from collections.abc import Mapping
from datetime import UTC
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from docvendor.adapters.filesystem import atomic_write_bytes
from docvendor.adapters.validation import format_validation_error, printable_url
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SourceKind, SyncRecord, SyncState


class _Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    url: Annotated[str, AfterValidator(printable_url)]
    source: SourceKind
    document_id: str
    title: str
    revision: str
    last_modified: AwareDatetime | None
    fetched_at: AwareDatetime
    file: str
    sha256: str | None
    size_bytes: int | None = Field(ge=0)
    input_file: str | None
    tools: dict[str, str]


class ProvenanceRepository:
    """StateRepository that holds exactly one document."""

    def __init__(
        self,
        path: Path,
        *,
        input_file: str | None = None,
        tools: Mapping[str, str] | None = None,
    ) -> None:
        self._path = path
        self.input_file = input_file  # the name of the downloaded file; `load` reads it too
        self._tools = dict(tools or {})

    def load(self) -> SyncState:
        try:
            saved = _Provenance.model_validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return SyncState()
        except OSError as exc:
            raise ConfigurationError(f"Cannot read {self._path}: {exc}") from exc
        except ValidationError as exc:
            raise ConfigurationError(
                f"Invalid file {self._path}:\n{format_validation_error(exc)}"
            ) from exc
        try:
            fetched_at = saved.fetched_at.astimezone(UTC)
            modified = saved.last_modified and saved.last_modified.astimezone(UTC)
        except OverflowError as exc:
            raise ConfigurationError(f"Invalid file {self._path}: a date is out of range") from exc
        self.input_file = saved.input_file
        record = SyncRecord(
            source=saved.source,
            document_id=saved.document_id,
            title=saved.title,
            destination=PurePosixPath(saved.file),
            revision=saved.revision,
            last_modified=modified,
            last_synced_at=fetched_at,
            content_sha256=saved.sha256,
            size_bytes=saved.size_bytes,
        )
        return SyncState(records={saved.url: record})

    def save(self, state: SyncState) -> None:
        ((url, record),) = state.records.items()
        saved = _Provenance(
            version=1,
            url=url,
            source=record.source,
            document_id=record.document_id,
            title=record.title,
            revision=record.revision,
            last_modified=record.last_modified,
            fetched_at=record.last_synced_at,
            file=record.destination.as_posix(),
            sha256=record.content_sha256,
            size_bytes=record.size_bytes,
            input_file=self.input_file,
            tools=self._tools,
        )
        try:
            atomic_write_bytes(self._path, f"{saved.model_dump_json(indent=2)}\n".encode())
        except OSError as exc:
            raise ConfigurationError(f"Cannot write {self._path}: {exc}") from exc
