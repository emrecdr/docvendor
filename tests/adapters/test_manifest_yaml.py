"""Unit tests for YAML manifest loader."""

from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.manifest_yaml import load_manifest
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import AttachmentsExportMode, LocalCollection, SourceKind


def test_load_valid_manifest_two_entries(tmp_path: Path) -> None:
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_text(
        """
version: 1
documents:
  - url: "https://company.atlassian.net/wiki/spaces/ENG/pages/1/A"
    destination: "docs/a.md"
  - source: confluence
    url: "https://company.atlassian.net/wiki/spaces/ENG/pages/2/B"
    destination: "docs/b.md"
  - source: azure_devops
    url: "https://dev.azure.com/org/proj/_git/repo?path=/docs/c.md"
    destination: "docs/c.md"
  - source: local
    path: "raw/local-note.md"
    destination: "docs/d.md"
""",
        encoding="utf-8",
    )

    manifest = load_manifest(manifest_file)
    assert len(manifest.entries) == 4
    assert manifest.entries[0].source is SourceKind.CONFLUENCE
    assert manifest.entries[0].destination == PurePosixPath("docs/a.md")
    assert manifest.entries[2].source is SourceKind.AZURE_DEVOPS
    assert manifest.entries[3].source is SourceKind.LOCAL
    assert manifest.entries[3].url == "local:raw/local-note.md"
    assert manifest.attachments_dir == PurePosixPath("assets")


def test_load_manifest_custom_attachments_dir(tmp_path: Path) -> None:
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_text(
        """
version: 1
defaults:
  attachments_dir: "_media"
  attachments_export: "disabled"
  provenance_frontmatter: true
outputs:
  llms_txt: "docs/llms.txt"
  title: "  Payments Platform  "
  description: "Architecture, runbooks, and API guides for the payments team."
documents:
  - url: "https://company.atlassian.net/wiki/spaces/ENG/pages/1/A"
    destination: "docs/a.md"
""",
        encoding="utf-8",
    )

    manifest = load_manifest(manifest_file)
    assert manifest.attachments_dir == PurePosixPath("_media")
    assert manifest.attachments_export is AttachmentsExportMode.DISABLED
    assert manifest.provenance_frontmatter is True
    assert manifest.llms_txt == PurePosixPath("docs/llms.txt")
    assert manifest.llms_title == "Payments Platform"
    assert manifest.llms_description == (
        "Architecture, runbooks, and API guides for the payments team."
    )


def test_load_manifest_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="Manifest not found"):
        load_manifest(tmp_path / "missing.yaml")


@pytest.mark.parametrize(
    ("yaml_text", "expected_msg"),
    [
        ("documents: [\n", "Cannot read manifest"),
        ("documents: !!bool maybe\n", "Cannot read manifest"),
        ("", "Invalid manifest"),
        (
            """
version: 2
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "version",
        ),
        ("version: 1\ndocuments: []\n", "at least one entry"),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
  - url: "https://x/pages/1"
    destination: "docs/b.md"
""",
            "duplicate url",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "docs/A.md"
  - url: "https://x/pages/2"
    destination: "docs/a.md"
""",
            "duplicate destination",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "/abs/a.md"
""",
            "destination",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "../a.md"
""",
            "destination",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.txt"
""",
            "destination",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "docs\\\\a.md"
""",
            "destination",
        ),
        (
            """
version: 1
documents:
  - url: "ftp://x/y"
    destination: "docs/a.md"
""",
            r"http\(s\)",
        ),
        (
            """
version: 1
documents:
  - url: "not a url"
    destination: "docs/a.md"
""",
            r"http\(s\)",
        ),
        (
            """
version: 1
documents:
  - url: "[https://a/b](https://a/b)"
    destination: "docs/a.md"
""",
            "Markdown link",
        ),
        (
            """
version: 1
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
    foo: 1
""",
            "foo",
        ),
        (
            """
version: 1
documents:
  - source: unknown_source
    url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "source",
        ),
        (
            """
version: 1
defaults:
  attachments_dir: "../x"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "attachments_dir",
        ),
        (
            """
version: 1
defaults:
  attachments_dir: "a{b}"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "attachments_dir",
        ),
        (
            """
version: 1
outputs:
  llms_txt: "../escape.txt"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "llms_txt",
        ),
        (
            """
version: 1
outputs:
  title: "   "
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "must not be empty",
        ),
        (
            """
version: 1
outputs:
  description: |
    first line
    second line
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "must be a single line",
        ),
        (
            """
version: 1
outputs:
  llms_txt: "docs/a.md"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "duplicates document destination",
        ),
        (
            """
version: 1
documents:
  - source: local
    url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "uses 'path' instead of 'url'",
        ),
        (
            """
version: 1
documents:
  - source: local
    destination: "docs/a.md"
""",
            "requires 'path'",
        ),
        (
            """
version: 1
documents:
  - source: confluence
    path: "raw/a.md"
    destination: "docs/a.md"
""",
            "only source 'local' accepts 'path'",
        ),
        (
            """
version: 1
documents:
  - source: local
    path: "raw/a.txt"
    destination: "docs/a.md"
""",
            "end with .md",
        ),
        (
            """
version: 1
documents:
  - source: local
    path: "../outside.md"
    destination: "docs/a.md"
""",
            "relative path",
        ),
        (
            """
version: 1
documents:
  - source: local
    path: "raw/a.md"
    destination: "docs/a.md"
  - source: local
    path: "raw/a.md"
    destination: "docs/b.md"
""",
            "duplicate url",
        ),
        (
            """
version: 1
outputs:
  llms_txt: "llms.txt"
  llms_full_txt: "LLMS.TXT"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "must differ",
        ),
        (
            """
version: 1
outputs:
  llms_full_txt: "docs/a.md"
documents:
  - url: "https://x/pages/1"
    destination: "docs/a.md"
""",
            "duplicates document destination",
        ),
        (
            """
version: 1
collections:
  - source: local
    source_dir: "raw"
    destination_dir: "."
""",
            "destination_dir",
        ),
        (
            """
version: 1
collections:
  - source: local
    source_dir: "raw"
    destination_dir: "docs/imported"
    glob: "../**/*.md"
""",
            "glob",
        ),
        (
            """
version: 1
collections:
  - source_dir: "raw"
    destination_dir: "docs/imported"
""",
            "source",
        ),
        (
            """
version: 1
collections:
  - source: azure_devops
    source_dir: "raw"
    destination_dir: "docs/imported"
""",
            "currently supports source 'local' only",
        ),
        (
            """
version: 1
local_collections:
  - source: local
    source_dir: "raw"
    destination_dir: "docs/imported"
""",
            "local_collections",
        ),
    ],
)
def test_load_manifest_invalid_cases(tmp_path: Path, yaml_text: str, expected_msg: str) -> None:
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_text(yaml_text, encoding="utf-8")

    with pytest.raises(ConfigurationError, match=expected_msg):
        load_manifest(manifest_file)


def test_load_manifest_collections_and_llms_full_txt(tmp_path: Path) -> None:
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_text(
        """
version: 1
outputs:
  llms_txt: "llms.txt"
  llms_full_txt: "llms-full.txt"
collections:
  - source: local
    source_dir: "."
    destination_dir: "docs/vault"
  - source: local
    source_dir: "raw/guides"
    destination_dir: "docs/guides"
    glob: "*.md"
""",
        encoding="utf-8",
    )
    manifest = load_manifest(manifest_file)
    assert manifest.entries == ()
    assert manifest.llms_txt == PurePosixPath("llms.txt")
    assert manifest.llms_full_txt == PurePosixPath("llms-full.txt")
    assert manifest.llms_title is None
    assert manifest.llms_description is None
    assert manifest.source_kinds == frozenset({SourceKind.LOCAL})
    assert manifest.collections == (
        LocalCollection(PurePosixPath("."), PurePosixPath("docs/vault"), "**/*.md"),
        LocalCollection(PurePosixPath("raw/guides"), PurePosixPath("docs/guides"), "*.md"),
    )


def test_load_manifest_non_utf8_raises(tmp_path: Path) -> None:
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_bytes(b"version: 1\n\xff\xfe")

    with pytest.raises(ConfigurationError, match="Cannot read manifest"):
        load_manifest(manifest_file)


def test_sources_example_yaml_is_valid() -> None:
    example_file = Path(__file__).resolve().parents[2] / "sources.example.yaml"
    manifest = load_manifest(example_file)
    assert len(manifest.entries) >= 1


@pytest.mark.parametrize("host", ["hunter2\uff20x@example.com", "hunter2@example.com:99999"])
def test_an_invalid_url_is_not_repeated_in_the_error(tmp_path: Path, host: str) -> None:
    """The text of the Python error has the password."""
    manifest_file = tmp_path / "sources.yaml"
    manifest_file.write_text(
        f'version: 1\ndocuments:\n  - url: "https://me:{host}/x"\n    destination: "docs/a.md"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError, match="absolute http") as error:
        load_manifest(manifest_file)
    assert "hunter2" not in str(error.value)
