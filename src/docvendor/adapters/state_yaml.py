"""Reads and writes metadata.yaml (the sync state)."""

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from docvendor.adapters.filesystem import atomic_write_bytes
from docvendor.adapters.validation import format_validation_error, load_yaml
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SourceKind, SyncRecord, SyncState


class _RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: SourceKind
    document_id: str
    title: str = ""
    destination: str
    revision: str
    last_modified: AwareDatetime | None = None
    last_synced_at: AwareDatetime
    content_sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    assets_sha256: str | None = None
    settings: str | None = None


class _StateFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    last_run_at: AwareDatetime | None = None
    documents: dict[str, _RecordModel] = Field(default_factory=dict)


def _to_utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _to_domain(model: _RecordModel) -> SyncRecord:
    return SyncRecord(
        source=model.source,
        document_id=model.document_id,
        title=model.title,
        destination=PurePosixPath(model.destination),
        revision=model.revision,
        last_modified=_to_utc(model.last_modified),
        last_synced_at=model.last_synced_at.astimezone(UTC),
        content_sha256=model.content_sha256,
        size_bytes=model.size_bytes,
        assets_sha256=model.assets_sha256,
        settings=model.settings,
    )


def _to_model(record: SyncRecord) -> _RecordModel:
    return _RecordModel(
        source=record.source,
        document_id=record.document_id,
        title=record.title,
        destination=record.destination.as_posix(),
        revision=record.revision,
        last_modified=record.last_modified,
        last_synced_at=record.last_synced_at,
        content_sha256=record.content_sha256,
        size_bytes=record.size_bytes,
        assets_sha256=record.assets_sha256,
        settings=record.settings,
    )


class YamlStateRepository:
    """StateRepository backed by a YAML file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> SyncState:
        if not self._path.exists():
            return SyncState()
        try:
            raw = load_yaml(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise ConfigurationError(f"Cannot read metadata file {self._path}: {exc}") from exc
        if raw is None:
            return SyncState()
        try:
            parsed = _StateFile.model_validate(raw)
        except ValidationError as exc:
            raise ConfigurationError(
                f"Invalid metadata file {self._path}:\n{format_validation_error(exc)}"
            ) from exc
        return SyncState(
            records={url: _to_domain(model) for url, model in parsed.documents.items()},
            last_run_at=_to_utc(parsed.last_run_at),
        )

    def save(self, state: SyncState) -> None:
        model = _StateFile(
            last_run_at=state.last_run_at,
            documents={url: _to_model(state.records[url]) for url in sorted(state.records)},
        )
        text = yaml.safe_dump(
            model.model_dump(mode="json", exclude_none=True),
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        try:
            atomic_write_bytes(self._path, text.encode("utf-8"))
        except OSError as exc:
            raise ConfigurationError(f"Cannot write metadata file {self._path}: {exc}") from exc
