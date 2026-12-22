"""Unit tests for the provenance.json repository."""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.provenance_json import ProvenanceRepository
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SourceKind, SyncRecord, SyncState

URL = "https://dev.azure.com/org/p/_git/r?path=/Überblick.md"
RECORD = SyncRecord(
    source=SourceKind.AZURE_DEVOPS,
    document_id="p/r/Überblick.md",
    title="Überblick.md",
    destination=PurePosixPath("source.md"),
    revision="sha-1",
    last_modified=None,
    last_synced_at=datetime(2026, 12, 22, 10, 30, tzinfo=UTC),
    content_sha256="a" * 64,
    size_bytes=12,
)


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "provenance.json"
    assert ProvenanceRepository(path).load() == SyncState()

    ProvenanceRepository(path, tools={"docvendor": "0.1.0"}).save(SyncState({URL: RECORD}))

    assert list(json.loads(path.read_text(encoding="utf-8")).items()) == [
        ("version", 1),
        ("url", URL),
        ("source", "azure_devops"),
        ("document_id", "p/r/Überblick.md"),
        ("title", "Überblick.md"),
        ("revision", "sha-1"),
        ("last_modified", None),
        ("fetched_at", "2026-12-22T10:30:00Z"),
        ("file", "source.md"),
        ("sha256", "a" * 64),
        ("size_bytes", 12),
        ("input_file", None),
        ("tools", {"docvendor": "0.1.0"}),
    ]
    assert ProvenanceRepository(path).load().records == {URL: RECORD}


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data[:-5],  # broken JSON
        lambda data: data.replace(b'"version"', b'"unknown": 1, "version"'),
        lambda data: data.replace(b'"revision": "sha-1",', b""),
        lambda data: data.replace(b"sha-1", b"\xff\xfe"),
        lambda data: re.sub(rb'(?<="fetched_at": ")[^"]*', b"0001-01-01T00:00:00+05:00", data),
    ],
    ids=["broken", "unknown-key", "missing-key", "not-utf-8", "date-out-of-range"],
)
def test_invalid_provenance_is_a_configuration_error(
    tmp_path: Path, change: Callable[[bytes], bytes]
) -> None:
    path = tmp_path / "provenance.json"
    ProvenanceRepository(path).save(SyncState({URL: RECORD}))
    path.write_bytes(change(path.read_bytes()))
    with pytest.raises(ConfigurationError, match=r"provenance\.json"):
        ProvenanceRepository(path).load()
