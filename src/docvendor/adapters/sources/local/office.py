"""DocumentSource for one downloaded Office or PDF file."""

import hashlib
import re
import unicodedata
from functools import cached_property
from importlib.util import find_spec
from pathlib import Path, PurePosixPath

from docvendor.adapters.filesystem import write_utf8
from docvendor.adapters.markdown_utils import document_title, inline_code
from docvendor.adapters.sources.local.file_types import EXCEL_SUFFIX, is_excel
from docvendor.adapters.sources.local.sharepoint import address_key
from docvendor.adapters.typed_marks import escape_literal_text
from docvendor.application.sync_service import path_key
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    RemoteDocument,
    StagedDocument,
)

_MAX_ID_LENGTH = 80


def converter_package(name: str) -> str:
    """The package that converts the file `name`, for the record of its origin."""
    return "lxml" if is_excel(Path(name)) else "markitdown"


def require_converter() -> None:
    if find_spec("markitdown") is None:
        raise ConfigurationError(
            "Office and PDF files need extra packages: install docvendor[office], see README.md"
        )


class OfficeFileSource:
    """The URL of the entry is the address of the original. Only `path` is read."""

    def __init__(
        self, path: Path, *, expected_name: str = "", skip_hidden_sheets: bool = False
    ) -> None:
        self._path = path
        self._expected_name = expected_name  # another name becomes a finding
        self.skip_hidden_sheets = skip_hidden_sheets  # of an Excel file

    @cached_property
    def _data(self) -> bytes:
        """Read once, so that the revision always belongs to the converted content."""
        return self._path.read_bytes()

    def validate(self, entry: DocumentEntry) -> None:  # noqa: ARG002
        require_converter()

    def canonical_key(self, entry: DocumentEntry) -> str:
        return address_key(entry.url)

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

    def hidden_sheets(self) -> list[str]:
        """The hidden sheets with text. None for a damaged file: `export` then names the fault."""
        if not is_excel(self._path):
            return []
        try:
            from docvendor.adapters.sources.local.excel_sheets import (  # noqa: PLC0415
                hidden_sheet_names,
            )

            return hidden_sheet_names(self._data)
        except Exception:  # a damaged file raises errors of any kind
            return []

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
            markdown, findings = convert_office_file(
                self._data,
                suffix,
                assets_dir,
                assets_prefix,
                skip_hidden_sheets=self.skip_hidden_sheets,
            )
            # A later heading is mostly a chapter, such as "Introduction", and slides start with
            # their number. The title property of a file is mostly a default, "Presentation".
            title = document_title(markdown.partition("\n")[0])
            if suffix == EXCEL_SUFFIX:  # it has only the names of its sheets
                markdown = f"# {escape_literal_text(self._path.stem)}\n\n{markdown}"
            write_utf8(markdown_file, f"{markdown}\n")
        except OSError as exc:
            raise ExportError(f"Cannot save the converted file: {exc}") from exc
        return StagedDocument(
            markdown_file,
            assets_dir if assets_dir.is_dir() else None,
            findings=(*self._name_findings(), *findings),
            title=title,
        )

    def _name_findings(self) -> list[Finding]:
        """The file can have a new name, or a person downloaded another document."""
        name, expected = self._path.name, self._expected_name
        if not expected or path_key(PurePosixPath(name)) == path_key(PurePosixPath(expected)):
            return []
        text = (
            f"The address names {inline_code(expected)}, but the downloaded file is "
            f"{inline_code(name)}. Check that it is the right document"
        )
        return [Finding(FindingKind.CHECK, text)]


def _document_id(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:_MAX_ID_LENGTH].strip("-")
