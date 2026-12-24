"""Converts Office and PDF files. Needs the extra `docvendor[office]`.

MarkItDown converts all types except Excel, see `excel_sheets.py`.
"""

import base64
import binascii
import io
import os
import re
from pathlib import Path, PurePosixPath

# MarkItDown loads ONNX Runtime, which sends usage data to Microsoft unless this is set before.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import pdfplumber
from markitdown import ArchiveLimits, DocumentConverter, MarkItDown, StreamInfo
from markitdown.converters import DocxConverter, PdfConverter, PptxConverter

from docvendor.adapters.conversion_report import missing_words
from docvendor.adapters.markdown_utils import SLIDE_NUMBER_COMMENT, escape_literal_text
from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.excel_sheets import convert_excel
from docvendor.adapters.sources.local.powerpoint_checks import powerpoint_findings
from docvendor.adapters.sources.local.word_repair import repair_word
from docvendor.domain.errors import ExportError
from docvendor.domain.models import Finding, FindingKind

_IMAGE_SUFFIXES = {
    "image/bmp": ".bmp",
    "image/emf": ".emf",
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/svg+xml": ".svg",
    "image/tiff": ".tiff",
    "image/webp": ".webp",
    "image/wmf": ".wmf",
    "image/x-emf": ".emf",
    "image/x-wmf": ".wmf",
}
_SHOWN_IN_BROWSERS = frozenset({".bmp", ".gif", ".jpg", ".png", ".svg", ".webp"})
_DATA_URI_RE = re.compile(r"\]\(data:([^;,()\s]*);base64,([A-Za-z0-9+/=]*)")
_LINK_TARGET_RE = re.compile(r"(?<!\\)\]\([^()\s]*")
_NOTE_LINK_RE = re.compile(r"<sup>(\[\[\d+\]\]\(#(?:foot|end)note-\d+\))</sup>")
_SLIDE_NUMBER_RE = re.compile(SLIDE_NUMBER_COMMENT)
_SLIDE_PICTURE_RE = re.compile(r"(!\[[^\[\]]*)(\]\([^()]*\))")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f]")
_FORMULA_RE = re.compile(r"\$\$.+?\$\$|(?<!\$)\$(?![\s$])[^$\n]*(?<!\s)\$(?!\d)", re.DOTALL)


def convert_office_file(
    data: bytes, suffix: str, assets_dir: Path, assets_prefix: PurePosixPath
) -> tuple[str, tuple[Finding, ...]]:
    """Return the Markdown and the findings. Save the images in `assets_dir`.

    Raise ExportError when the file cannot be converted.
    """
    convert = {
        ".docx": _convert_word,
        ".pdf": _convert_pdf,
        ".pptx": _convert_powerpoint,
        ".xlsx": _convert_excel,
    }[suffix]
    try:
        markdown, findings = convert(data)
    except ExportError:
        raise
    except Exception as exc:  # the libraries raise errors of any kind for a damaged file
        reason = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise ExportError(f"Cannot convert this {suffix} file: {reason}") from exc
    if not markdown.strip():
        hint = "; it is probably a scan" if suffix == ".pdf" else ""
        raise ExportError(f"The file has no text{hint}")
    markdown, names = _save_images(markdown, assets_dir, assets_prefix)
    findings += [
        _check(f"Browsers do not show this image: `{assets_prefix / name}`")
        for name in names
        if PurePosixPath(name).suffix not in _SHOWN_IN_BROWSERS
    ]
    return markdown, tuple(findings)


def _check(text: str) -> Finding:
    return Finding(FindingKind.CHECK, text)


def _to_markdown(data: bytes, suffix: str, converter: DocumentConverter) -> str:
    """Use only the converter of this file type. The others return garbage for a broken file."""
    limit = office_archive.MAX_UNPACKED_BYTES
    markitdown = MarkItDown(
        enable_builtins=False,
        enable_plugins=False,
        archive_limits=ArchiveLimits(max_member_bytes=limit, max_total_bytes=2 * limit),
    )
    markitdown.register_converter(converter)
    result = markitdown.convert_stream(
        io.BytesIO(data),
        stream_info=StreamInfo(extension=suffix),
        keep_data_uris=True,
        sub_symbol="<sub>",
        sup_symbol="<sup>",
    )
    return _CONTROL_RE.sub(" ", result.markdown).strip()


def _save_images(
    markdown: str, assets_dir: Path, assets_prefix: PurePosixPath
) -> tuple[str, list[str]]:
    """Turn each data URI into a file. The same image gives one file. An example stays text."""
    names: dict[tuple[str, ...], str] = {}

    def save(uri: re.Match[str]) -> str:
        image = uri.groups()
        kind, content = image
        if image not in names:
            try:
                saved = base64.b64decode(content)
            except binascii.Error:
                return uri[0]
            names[image] = f"image-{len(names) + 1}{_IMAGE_SUFFIXES.get(kind.lower(), '.bin')}"
            assets_dir.mkdir(parents=True, exist_ok=True)
            (assets_dir / names[image]).write_bytes(saved)
        return f"]({assets_prefix / names[image]}"

    return _DATA_URI_RE.sub(save, markdown), list(names.values())


def _missing_words(text: str, markdown: str) -> list[Finding]:
    return list(missing_words(text, _DATA_URI_RE.sub("", markdown)))


def _convert_word(data: bytes) -> tuple[str, list[Finding]]:
    word = repair_word(data)
    markdown = _to_markdown(word.data, ".docx", DocxConverter())
    markdown = _NOTE_LINK_RE.sub(r"\1", markdown)
    # A bar in an address would end the table cell.
    markdown = _LINK_TARGET_RE.sub(lambda link: link[0].replace("|", "%7C"), markdown)
    findings = [*word.findings]
    if word.formulas:
        converted = len(_FORMULA_RE.findall(markdown))
        findings.append(_check(f"Formulas: {word.formulas} in the file, {converted} in source.md"))
    lost_images = word.images - len(_DATA_URI_RE.findall(markdown))
    if lost_images > 0:
        findings.append(_check(f"Images that are not saved, such as linked ones: {lost_images}"))
    return markdown, findings + _missing_words(word.text, markdown)


def _convert_excel(data: bytes) -> tuple[str, list[Finding]]:
    markdown, findings, text = convert_excel(data)
    return markdown, findings + _missing_words(text, markdown)


def _convert_powerpoint(data: bytes) -> tuple[str, list[Finding]]:
    findings, text = powerpoint_findings(data)
    markdown = _to_markdown(data, ".pptx", PptxConverter())
    markdown = "\n".join(_escape_slide_line(line) for line in markdown.split("\n"))
    return markdown, findings + _missing_words(text, markdown)


def _escape_slide_line(line: str) -> str:
    """Escape the text, but not the slide numbers and pictures that the converter writes."""
    if _SLIDE_NUMBER_RE.fullmatch(line):
        return line
    if picture := _SLIDE_PICTURE_RE.fullmatch(line):
        return escape_literal_text(picture[1]) + picture[2]
    return escape_literal_text(line)


def _convert_pdf(data: bytes) -> tuple[str, list[Finding]]:
    lines = _to_markdown(data, ".pdf", PdfConverter()).split("\n")
    markdown = "\n".join(escape_literal_text(line) for line in lines)
    findings = [_check("Headings, lists and images of a PDF are not kept. Compare all pages.")]
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        empty = []
        for page in pdf.pages:
            if not page.chars:
                empty.append(str(page.page_number))
            page.close()  # it would keep all its characters in memory
    if empty:
        findings.append(_check(f"Pages without text, probably scans: {', '.join(empty)}"))
    if unreadable := markdown.count("(cid:"):
        findings.append(_check(f"Characters that cannot be read, shown as `(cid:`: {unreadable}"))
    return markdown, findings
