"""Unit tests for pure application manifest filtering and entry validation."""

from pathlib import PurePosixPath

import pytest

from docvendor.application.manifest_ops import (
    filter_manifest,
    merge_manifest_entries,
    validate_entries,
)
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, LocalCollection, Manifest, SourceKind
from tests.fakes import FakeSource


def _manifest() -> Manifest:
    return Manifest(
        entries=(
            DocumentEntry(
                SourceKind.CONFLUENCE, "https://conf/1", PurePosixPath("docs/arch/overview.md")
            ),
            DocumentEntry(
                SourceKind.AZURE_DEVOPS, "https://ado/1", PurePosixPath("docs/arch/repo.md")
            ),
            DocumentEntry(
                SourceKind.AZURE_DEVOPS, "https://ado/2", PurePosixPath("docs/guides/setup.md")
            ),
        ),
        attachments_dir=PurePosixPath("assets"),
    )


def test_filter_manifest_modes() -> None:
    manifest = _manifest()

    unfiltered, was_filtered = filter_manifest(manifest)
    assert unfiltered == manifest
    assert was_filtered is False

    by_source, was_filtered = filter_manifest(manifest, source_filter=SourceKind.CONFLUENCE)
    assert was_filtered is True
    assert [e.url for e in by_source.entries] == ["https://conf/1"]

    by_glob, was_filtered = filter_manifest(manifest, only_patterns=("docs/arch/*",))
    assert was_filtered is True
    assert [e.url for e in by_glob.entries] == ["https://conf/1", "https://ado/1"]

    combined, was_filtered = filter_manifest(
        manifest, source_filter=SourceKind.AZURE_DEVOPS, only_patterns=("docs/guides/*",)
    )
    assert was_filtered is True
    assert [e.url for e in combined.entries] == ["https://ado/2"]

    with pytest.raises(ConfigurationError, match="No manifest entries matched"):
        filter_manifest(
            manifest, source_filter=SourceKind.CONFLUENCE, only_patterns=("docs/nope/*",)
        )


def test_validate_entries_aggregates_invalid_and_duplicate_keys() -> None:
    manifest = _manifest()
    sources = {
        SourceKind.CONFLUENCE: FakeSource(key_map={"https://conf/1": "conf:1"}),
        SourceKind.AZURE_DEVOPS: FakeSource(
            key_map={"https://ado/1": "ado:same", "https://ado/2": "ado:same"},
        ),
    }
    with pytest.raises(ConfigurationError, match="duplicates logical document"):
        validate_entries(manifest, sources)

    bad_sources = {
        SourceKind.CONFLUENCE: FakeSource(invalid_urls={"https://conf/1"}),
        SourceKind.AZURE_DEVOPS: FakeSource(key_map={"https://ado/1": "1", "https://ado/2": "2"}),
    }
    with pytest.raises(ConfigurationError, match="bad URL syntax"):
        validate_entries(manifest, bad_sources)

    ok_sources = {
        SourceKind.CONFLUENCE: FakeSource(key_map={"https://conf/1": "c1"}),
        SourceKind.AZURE_DEVOPS: FakeSource(key_map={"https://ado/1": "a1", "https://ado/2": "a2"}),
    }
    validate_entries(manifest, ok_sources)


def test_merge_manifest_entries_validates_duplicates_and_output_collisions() -> None:
    base = Manifest(
        entries=(
            DocumentEntry(SourceKind.CONFLUENCE, "https://conf/1", PurePosixPath("docs/a.md")),
        ),
        attachments_dir=PurePosixPath("assets"),
        llms_txt=PurePosixPath("llms.txt"),
        llms_full_txt=PurePosixPath("docs/llms-full.md"),
        collections=(LocalCollection(PurePosixPath("raw"), PurePosixPath("docs")),),
    )
    assert base.source_kinds == frozenset({SourceKind.CONFLUENCE, SourceKind.LOCAL})

    merged = merge_manifest_entries(
        base,
        (DocumentEntry(SourceKind.LOCAL, "local:raw/b.md", PurePosixPath("docs/b.md")),),
    )
    assert len(merged.entries) == 2
    assert merged.collections == ()

    with pytest.raises(ConfigurationError, match="expanded to 0 documents"):
        merge_manifest_entries(
            Manifest(entries=(), attachments_dir=PurePosixPath("assets")),
            (),
        )

    with pytest.raises(ConfigurationError, match="duplicate url"):
        merge_manifest_entries(
            base,
            (DocumentEntry(SourceKind.CONFLUENCE, "https://conf/1", PurePosixPath("docs/x.md")),),
        )

    with pytest.raises(ConfigurationError, match="duplicate destination"):
        merge_manifest_entries(
            base,
            (DocumentEntry(SourceKind.LOCAL, "local:raw/dup.md", PurePosixPath("docs/A.md")),),
        )

    with pytest.raises(ConfigurationError, match=r"collides with outputs\.llms_full_txt"):
        merge_manifest_entries(
            base,
            (
                DocumentEntry(
                    SourceKind.LOCAL, "local:raw/bundle.md", PurePosixPath("docs/LLMS-FULL.md")
                ),
            ),
        )
