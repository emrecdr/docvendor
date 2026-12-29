"""The Office and PDF files that docvendor can convert."""

from pathlib import Path

EXCEL_SUFFIX = ".xlsx"
OFFICE_SUFFIXES = frozenset({".docx", ".pdf", ".pptx", EXCEL_SUFFIX})


def is_excel(path: Path) -> bool:
    return path.suffix.lower() == EXCEL_SUFFIX
