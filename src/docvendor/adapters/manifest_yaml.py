"""Reads and validates sources.yaml into a domain Manifest."""

from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from docvendor.adapters.validation import format_validation_error, load_yaml, validate_http_url
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import (
    AttachmentsExportMode,
    DocumentEntry,
    LocalCollection,
    Manifest,
    SourceKind,
)


def _relative_path(value: str) -> PurePosixPath:
    if "\\" in value:
        raise ValueError("use forward slashes '/'")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() in {"", "."}:
        raise ValueError("must be a relative path inside the project (no '..', not absolute)")
    return path


def _relative_dir_or_dot(value: str) -> PurePosixPath:
    stripped = value.strip()
    if stripped == ".":
        return PurePosixPath(".")
    return _relative_path(stripped)


def _ensure_unique(values: list[str], field_name: str) -> None:
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {field_name}: {', '.join(duplicates)}")


class _Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachments_dir: str = "assets"
    attachments_export: AttachmentsExportMode = AttachmentsExportMode.REFERENCED
    provenance_frontmatter: bool = False
    max_doc_size_bytes: int = Field(default=65_536, ge=0)

    @field_validator("attachments_dir")
    @classmethod
    def _check_attachments_dir(cls, value: str) -> str:
        if "{" in value or "}" in value:
            raise ValueError("must not contain '{' or '}'")
        return _relative_path(value.strip()).as_posix()


class _Outputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llms_txt: str | None = None
    llms_full_txt: str | None = None
    title: str | None = None
    description: str | None = None

    @field_validator("llms_txt", "llms_full_txt")
    @classmethod
    def _check_output_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _relative_path(value.strip()).as_posix()

    @field_validator("title", "description")
    @classmethod
    def _check_header_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        if "\n" in text or "\r" in text:
            raise ValueError("must be a single line")
        return text


class _Collection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: SourceKind
    source_dir: str
    destination_dir: str
    glob: str = "**/*.md"

    @field_validator("source")
    @classmethod
    def _check_source(cls, value: SourceKind) -> SourceKind:
        if value is not SourceKind.LOCAL:
            raise ValueError(
                f"collections currently supports source 'local' only (got {value.value!r})"
            )
        return value

    @field_validator("source_dir")
    @classmethod
    def _check_source_dir(cls, value: str) -> str:
        return _relative_dir_or_dot(value).as_posix()

    @field_validator("destination_dir")
    @classmethod
    def _check_destination_dir(cls, value: str) -> str:
        return _relative_path(value.strip()).as_posix()

    @field_validator("glob")
    @classmethod
    def _check_glob(cls, value: str) -> str:
        pattern = value.strip()
        if not pattern or "\\" in pattern or "\x00" in pattern or pattern.startswith("/"):
            raise ValueError("glob must be a non-empty relative POSIX pattern")
        if ".." in pattern.split("/"):
            raise ValueError("glob must not contain '..'")
        return pattern


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: str
    url: str | None = None
    path: str | None = None
    source: SourceKind = SourceKind.CONFLUENCE

    @field_validator("destination")
    @classmethod
    def _check_destination(cls, value: str) -> str:
        path = _relative_path(value.strip())
        if path.suffix.lower() != ".md":
            raise ValueError("must end with .md")
        return path.as_posix()

    @model_validator(mode="after")
    def _validate_source_reference(self) -> Self:
        if self.source is SourceKind.LOCAL:
            if self.url is not None:
                raise ValueError("source 'local' uses 'path' instead of 'url'")
            if not self.path or not self.path.strip():
                raise ValueError("source 'local' requires 'path'")
            rel = _relative_path(self.path.strip())
            if rel.suffix.lower() != ".md":
                raise ValueError("local path must end with .md")
            self.path = rel.as_posix()
            self.url = f"local:{self.path}"
            return self

        if self.path is not None:
            raise ValueError("only source 'local' accepts 'path'; use 'url'")
        if not self.url or not self.url.strip():
            raise ValueError("url is required")
        url = self.url.strip()
        if url.startswith("["):
            raise ValueError("looks like a Markdown link; use the plain URL")
        self.url = validate_http_url(url)
        return self

    @property
    def resolved_url(self) -> str:
        if self.url is None:
            raise ValueError("url is required")
        return self.url


class _ManifestFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    defaults: _Defaults = Field(default_factory=_Defaults)
    outputs: _Outputs = Field(default_factory=_Outputs)
    documents: list[_Entry] = Field(default_factory=list)
    collections: list[_Collection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        if not self.documents and not self.collections:
            raise ValueError(
                "manifest must define at least one entry in 'documents' or 'collections'"
            )
        _ensure_unique([entry.resolved_url for entry in self.documents], "url")
        _ensure_unique([entry.destination.lower() for entry in self.documents], "destination")
        if (
            self.outputs.llms_txt is not None
            and self.outputs.llms_full_txt is not None
            and self.outputs.llms_txt.lower() == self.outputs.llms_full_txt.lower()
        ):
            raise ValueError("outputs.llms_txt and outputs.llms_full_txt must differ")

        dests = {entry.destination.lower() for entry in self.documents}
        for name, out_path in (
            ("outputs.llms_txt", self.outputs.llms_txt),
            ("outputs.llms_full_txt", self.outputs.llms_full_txt),
        ):
            if out_path is not None and out_path.lower() in dests:
                raise ValueError(f"{name} duplicates document destination: {out_path}")
        return self


_STARTER = """\
# The documents that docvendor copies into this repository.
# Paths are relative to this file. All options: https://github.com/emrecdr/docvendor#readme
version: 1

defaults:
  provenance_frontmatter: true  # start each file with its source, so that nobody edits the copy

documents:
  # Confluence. Use the address of the page in the browser.
  - url: "https://your-company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture"
    destination: "docs/architecture.md"

  # A Markdown file in an Azure DevOps Git repository.
  # - source: azure_devops
  #   url: "https://dev.azure.com/your-org/project/_git/repo?path=/docs/guide.md&version=GBmain"
  #   destination: "docs/guide.md"
"""


def write_starter_manifest(path: Path) -> None:
    """Create a manifest to start from. Raise ConfigurationError when `path` exists."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(_STARTER)
    except FileExistsError as exc:
        raise ConfigurationError(f"Cannot write {path}: it already exists") from exc
    except OSError as exc:
        raise ConfigurationError(f"Cannot write {path}: {exc}") from exc


def load_manifest(path: Path) -> Manifest:
    """Load sources.yaml. Raise ConfigurationError with a readable message on any problem."""
    if not path.is_file():
        raise ConfigurationError(
            f"Manifest not found: {path} "
            "(create one with 'docvendor init', or pass --sources <path>)"
        )
    try:
        raw = load_yaml(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"Cannot read manifest {path}: {exc}") from exc
    try:
        parsed = _ManifestFile.model_validate(raw)
    except ValidationError as exc:
        raise ConfigurationError(
            f"Invalid manifest {path}:\n{format_validation_error(exc)}"
        ) from exc
    return Manifest(
        entries=tuple(
            DocumentEntry(
                source=entry.source,
                url=entry.resolved_url,
                destination=PurePosixPath(entry.destination),
            )
            for entry in parsed.documents
        ),
        attachments_dir=PurePosixPath(parsed.defaults.attachments_dir),
        attachments_export=parsed.defaults.attachments_export,
        provenance_frontmatter=parsed.defaults.provenance_frontmatter,
        llms_txt=PurePosixPath(parsed.outputs.llms_txt) if parsed.outputs.llms_txt else None,
        llms_full_txt=(
            PurePosixPath(parsed.outputs.llms_full_txt) if parsed.outputs.llms_full_txt else None
        ),
        llms_title=parsed.outputs.title,
        llms_description=parsed.outputs.description,
        max_doc_size_bytes=parsed.defaults.max_doc_size_bytes,
        collections=tuple(
            LocalCollection(
                source_dir=PurePosixPath(col.source_dir),
                destination_dir=PurePosixPath(col.destination_dir),
                glob=col.glob,
            )
            for col in parsed.collections
        ),
    )
