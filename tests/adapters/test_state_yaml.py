"""Unit tests for YAML state repository."""

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest
import yaml

from docvendor.adapters.state_yaml import YamlStateRepository
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SourceKind, SyncRecord, SyncState


def test_load_missing_and_empty_returns_empty_state(tmp_path: Path) -> None:
    path = tmp_path / "metadata.yaml"
    assert YamlStateRepository(path).load() == SyncState()

    path.write_text("", encoding="utf-8")
    assert YamlStateRepository(path).load() == SyncState()

    path.write_text("   \n", encoding="utf-8")
    assert YamlStateRepository(path).load() == SyncState()


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "metadata.yaml"
    repo = YamlStateRepository(path)
    url_b = "https://x/pages/2"
    url_a = "https://x/pages/1"
    run_at = datetime(2026, 12, 11, 10, 30, 2, tzinfo=UTC)
    mod_with_us = datetime(2026, 12, 10, 14, 22, 11, 123000, tzinfo=UTC)

    state = SyncState(
        last_run_at=run_at,
        records={
            url_b: SyncRecord(
                source=SourceKind.CONFLUENCE,
                document_id="2",
                title="Second",
                destination=PurePosixPath("docs/b.md"),
                revision="14",
                last_modified=None,
                last_synced_at=run_at,
            ),
            url_a: SyncRecord(
                source=SourceKind.CONFLUENCE,
                document_id="1",
                title="First",
                destination=PurePosixPath("docs/a.md"),
                revision="7",
                last_modified=mod_with_us,
                last_synced_at=run_at,
                content_sha256="c" * 64,
                size_bytes=3,
                assets_sha256="a" * 64,
                settings="attachments=referenced, provenance=on",
            ),
        },
    )

    repo.save(state)
    loaded = repo.load()
    assert loaded == state

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert list(raw["documents"].keys()) == [url_a, url_b]
    assert raw["documents"][url_b]["revision"] == "14"


def test_load_converts_offset_datetime_to_utc(tmp_path: Path) -> None:
    path = tmp_path / "metadata.yaml"
    path.write_text(
        """
version: 1
last_run_at: '2026-12-11T11:30:00+01:00'
documents:
  https://x/pages/1:
    source: confluence
    document_id: '1'
    title: T
    destination: docs/a.md
    revision: '5'
    last_modified: '2026-12-10T15:22:11+01:00'
    last_synced_at: '2026-12-11T11:30:00+01:00'
""",
        encoding="utf-8",
    )

    loaded = YamlStateRepository(path).load()
    assert loaded.last_run_at == datetime(2026, 12, 11, 10, 30, 0, tzinfo=UTC)
    assert loaded.records["https://x/pages/1"].last_modified == datetime(
        2026, 12, 10, 14, 22, 11, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("documents: [\n", "Cannot read metadata file"),
        ("version: !!int ''\n", "Cannot read metadata file"),
        ("version: 1\nlast_run_at: 2026-02-30\n", "last_run_at"),
        ("version: 1\ndocuments: 5\n", "Invalid metadata file"),
        (
            """
version: 1
documents:
  https://x/pages/1:
    source: confluence
    document_id: '1'
    destination: docs/a.md
    revision: '1'
    last_modified: '2026-12-10T14:22:11'
    last_synced_at: '2026-12-11T10:30:00Z'
""",
            "Invalid metadata file",
        ),
        (
            """
version: 1
documents:
  https://x/pages/1:
    source: confluence
    document_id: '1'
    destination: docs/a.md
    revision: '1'
    last_synced_at: '2026-12-11T10:30:00Z'
    size_bytes: -10
""",
            "Invalid metadata file",
        ),
    ],
)
def test_load_invalid_metadata_raises(tmp_path: Path, content: str, expected: str) -> None:
    path = tmp_path / "metadata.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ConfigurationError, match=expected):
        YamlStateRepository(path).load()


def test_load_non_utf8_metadata_raises(tmp_path: Path) -> None:
    path = tmp_path / "metadata.yaml"
    path.write_bytes(b"version: 1\n\xff\xfe")

    with pytest.raises(ConfigurationError, match="Cannot read metadata file"):
        YamlStateRepository(path).load()


def test_save_keeps_the_pure_python_yaml_format(tmp_path: Path) -> None:
    # libyaml's faster C emitter is not a drop-in replacement: it escapes emoji ("\\U0001F680")
    # and writes 123-128 character keys differently, so switching to it would rewrite unchanged
    # records in existing metadata.yaml files.
    path = tmp_path / "metadata.yaml"
    run_at = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)

    def record(document_id: str, title: str, destination: str) -> SyncRecord:
        return SyncRecord(
            source=SourceKind.CONFLUENCE,
            document_id=document_id,
            title=title,
            destination=PurePosixPath(destination),
            revision="7",
            last_modified=run_at,
            last_synced_at=run_at,
            content_sha256="ab" * 32,
            size_bytes=12_345,
        )

    long_key = "https://confluence.example/pages/2/" + "a" * 90  # 125 characters
    state = SyncState(
        last_run_at=run_at,
        records={
            "https://x/wiki/spaces/ENG/pages/1/Über+Café": record(
                "1",
                "Über Café ✓ — \"quoted\" 'single' #hash: colon " + "long " * 30,
                "docs/über café.md",
            ),
            long_key: record("2", "Release 🚀 Notes", "docs/release.md"),
        },
    )

    YamlStateRepository(path).save(state)

    text = path.read_text(encoding="utf-8")
    assert "title: Release 🚀 Notes\n" in text
    assert text == yaml.dump(
        yaml.safe_load(text),
        Dumper=yaml.SafeDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def test_save_raises_configuration_error_on_os_error(tmp_path: Path) -> None:
    metadata_dir = tmp_path / "metadata.yaml"
    metadata_dir.mkdir()
    repo = YamlStateRepository(metadata_dir)

    with pytest.raises(ConfigurationError, match="Cannot write metadata file"):
        repo.save(SyncState())
