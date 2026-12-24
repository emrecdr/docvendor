"""DocumentSource for one downloaded Office or PDF file."""

import hashlib
import re
import unicodedata
from functools import cached_property
from importlib.util import find_spec
from pathlib import Path, PurePosixPath

from docvendor.adapters.filesystem import write_utf8
from docvendor.adapters.markdown_utils import document_title
from docvendor.adapters.typed_marks import escape_literal_text
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import DocumentEntry, RemoteDocument, StagedDocument

_EXCEL_SUFFIX = ".xlsx"
OFFICE_SUFFIXES = frozenset({".docx", ".pdf", ".pptx", _EXCEL_SUFFIX})
_MAX_ID_LENGTH = 80


def converter_package(name: str) -> str:
    """The package that converts the file `name`, for the record of its origin."""
    return "lxml" if name.lower().endswith(_EXCEL_SUFFIX) else "markitdown"


class OfficeFileSource:
    """The URL of the entry is the address of the original. Only `path` is read."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @cached_property
    def _data(self) -> bytes:
        """Read once, so that the revision always belongs to the converted content."""
        return self._path.read_bytes()

    def validate(self, entry: DocumentEntry) -> None:  # noqa: ARG002
        if find_spec("markitdown") is None:
            raise ConfigurationError(
                "Office and PDF files need extra packages: install docvendor[office], see README.md"
            )

    def canonical_key(self, entry: DocumentEntry) -> str:
        return entry.url

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:  # noqa: ARG002
        try:
            revision = hashlib.sha256(self._data).hexdigest()
        except OSError as exc:
            raise RemoteDocumentError(f"Cannot read {self._path}: {exc}") from exc
        return RemoteDocument(
            document_id=_document_id(self._path.name),
            title=self._path.stem,
            revision=revision,
            last_modified=None,
            content_addressed=True,
        )

    def export(
        self,
        entry: DocumentEntry,  # noqa: ARG002
        remote: RemoteDocument,  # noqa: ARG002
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        # The converter is an optional package, and it is slow to import.
        try:
            from docvendor.adapters.sources.local.office_converter import (  # noqa: PLC0415
                convert_office_file,
            )
        except ImportError as exc:
            raise ConfigurationError(
                f"The converter cannot start ({exc}); reinstall docvendor[office], see README.md"
            ) from exc

        assets_dir = staging_dir / assets_prefix
        markdown_file = staging_dir / "document.md"
        suffix = self._path.suffix.lower()
        try:
            markdown, findings = convert_office_file(self._data, suffix, assets_dir, assets_prefix)
            # A later heading is mostly a chapter, such as "Introduction", and slides start with
            # their number. The title property of a file is mostly a default, "Presentation".
            title = document_title(markdown.partition("\n")[0])
            if suffix == _EXCEL_SUFFIX:  # it has only the names of its sheets
                markdown = f"# {escape_literal_text(self._path.stem)}\n\n{markdown}"
            write_utf8(markdown_file, f"{markdown}\n")
        except OSError as exc:
            raise ExportError(f"Cannot save the converted file: {exc}") from exc
        return StagedDocument(
            markdown_file,
            assets_dir if assets_dir.is_dir() else None,
            findings=findings,
            title=title,
        )


def _document_id(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:_MAX_ID_LENGTH].strip("-")
