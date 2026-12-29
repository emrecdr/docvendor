"""Converts Office and PDF files. Needs the extra `docvendor[office]`.

MarkItDown converts all types except Excel, see `excel_sheets.py`.
"""

import base64
import binascii
import io
import os
import re
from collections.abc import Sequence
from functools import partial
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit, urlunsplit

# MarkItDown loads ONNX Runtime, which sends usage data to Microsoft unless this is set before.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

from markitdown import ArchiveLimits, DocumentConverter, MarkItDown, StreamInfo
from markitdown.converters import DocxConverter, PdfConverter, PptxConverter
from pptx.chart.chart import Chart

from docvendor.adapters.conversion_report import missing_words
from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.excel_sheets import convert_excel
from docvendor.adapters.sources.local.pdf_checks import pdf_findings
from docvendor.adapters.sources.local.powerpoint_checks import powerpoint_findings, with_typed_marks
from docvendor.adapters.sources.local.unseen_text import removed_character_checks
from docvendor.adapters.sources.local.word_repair import repair_word
from docvendor.adapters.typed_marks import escape_typed_marks, mark_typed, restore_typed_marks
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
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f]")
# The converter of Word files wrote each mark that these patterns find. A typed one is a stand-in.
_FORMULA_RE = re.compile(r"\$\$(?:\\.|[^$\\])+\$\$|\$(?:\\.|[^$\\\n])+\$")
_NOTE_MARK_RE = re.compile(r"(<sup>)?\[\[(\d+)\]\]\(#(?:foot|end)note-[^()\n]*\)(?(1)</sup>)")
_NOTE_MARK_BEFORE_RE = re.compile(r"\[\^\d+\](?=\()|^\[\^\d+\](?=:)", re.MULTILINE)
_NOTE_RETURN_RE = re.compile(r"(?:\n\n +| ?)\[\u2191\]\(#(?:foot|end)note-ref-[^()\n]*\)")
# Without `+`, the time for a link with pictures doubles with each picture.
_LINK_TO_PLACE_RE = re.compile(
    r"(?<!!)\[((?:[^\[\]]++|\[[^\[\]]*+\](?:\([^()]*+\))?+)*+)\]\(#[^()\n]*\)"
)
_ELEMENTS = {
    "Headings": re.compile(r"^(?:\[\^\d+\]: | {4})?#{1,6} ", re.MULTILINE),  # also in a note
    "Tables": re.compile(r"^.*\| --- \|", re.MULTILINE),
}
_ADDRESS_RE = re.compile(r"\]\(([^()\n]*)\)|<((?:https?|file):[^<>\n]*)>")
# What the converter added to the text of the file: an address, the mark of a note, a comment.
_ADDED_RE = re.compile(r"(!\[[^\[\]]*)?\]\([^()\n]*\)|\[\^\d+\]|<!--.*?-->")
_NOTE_INDENT = " " * 4  # of the second and each later line of a note


def convert_office_file(
    data: bytes,
    suffix: str,
    assets_dir: Path,
    assets_prefix: PurePosixPath,
    *,
    skip_hidden_sheets: bool = False,
) -> tuple[str, tuple[Finding, ...]]:
    """Return the Markdown and the findings. Save the images in `assets_dir`.

    Raise ExportError when the file cannot be converted. Only an Excel file has sheets.
    """
    convert = {
        ".docx": _convert_word,
        ".pdf": _convert_pdf,
        ".pptx": _convert_powerpoint,
        ".xlsx": partial(_convert_excel, skip_hidden_sheets=skip_hidden_sheets),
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
    if suffix != ".xlsx":  # this reader escapes the text itself and writes no stand-in
        markdown = escape_typed_marks(markdown)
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


def _removed_characters(text: str) -> list[Finding]:
    return list(map(_check, removed_character_checks(text)))


def _lost_links(addresses: Sequence[str], markdown: str) -> list[Finding]:
    """Compare the addresses, not the number: the converter also joins links and makes new ones."""
    kept = {_same_form(one or other) for one, other in _ADDRESS_RE.findall(markdown)}
    found = sum(_same_form(address) in kept for address in addresses)
    if found == len(addresses):
        return []
    return [_check(f"Links: {len(addresses)} in the file, {found} in source.md")]


def _same_form(address: str) -> str:
    """The converter encodes the path, writes `HTTP:` in small letters and adds an anchor."""
    try:
        return unquote(urlunsplit(urlsplit(address)._replace(fragment="")))
    except ValueError:  # for example a broken IPv6 address
        return address


def _missing_words(text: str, markdown: str, *, has_markup: bool = True) -> list[Finding]:
    # A picture ends a word, but the end of a link does not.
    markdown = _ADDED_RE.sub(lambda added: f"{added[1]} " if added[1] else "", markdown)
    return list(missing_words(text, restore_typed_marks(markdown), has_markup=has_markup))


def _write_notes(markdown: str) -> str:
    """Write each footnote and endnote as `[^1]` with the text `[^1]: ...`.

    The converter writes a numbered list after the document, and links that have no target.
    """
    first = _NOTE_RETURN_RE.search(markdown)
    if first is None:
        return markdown
    start = markdown.rfind("\n1. ", 0, first.end()) + 1
    body = _NOTE_MARK_RE.sub(r"[^\2]", markdown[:start])
    # Markdown would read `[^1](` as a link, and `[^1]:` at the start of a line as the text.
    body = _NOTE_MARK_BEFORE_RE.sub(r"\g<0>\\", body)
    notes: list[str] = []
    number = 0
    for line in _NOTE_RETURN_RE.sub("", markdown[start:]).split("\n"):
        if line.startswith(f"{number + 1}."):
            number += 1
            notes.append(f"[^{number}]:{line.removeprefix(f'{number}.')}".rstrip())
        else:
            text = line.removeprefix(" " * len(f"{number}. "))
            notes.append(f"{_NOTE_INDENT}{text}" if text else "")
    return body + "\n".join(notes)


def _convert_word(data: bytes) -> tuple[str, list[Finding]]:
    word = repair_word(data)
    markdown = _to_markdown(word.data, ".docx", DocxConverter())
    markdown = _FORMULA_RE.sub(lambda found: re.sub(r"\\([_*])", r"\1", found[0]), markdown)
    markdown, places = _LINK_TO_PLACE_RE.subn(r"\1", _write_notes(markdown))
    findings = [*word.findings]
    if places:
        text = f"Links to a place in the document are normal text in source.md: {places}"
        findings.append(Finding(FindingKind.CHANGED, text))
    if word.formulas:
        converted = len(_FORMULA_RE.findall(markdown))
        findings.append(_check(f"Formulas: {word.formulas} in the file, {converted} in source.md"))
    lost_images = word.images - len(_DATA_URI_RE.findall(markdown))
    if lost_images > 0:
        findings.append(_check(f"Images that are not saved, such as linked ones: {lost_images}"))
    for name, pattern in _ELEMENTS.items():
        count = word.elements[name]
        if (converted := len(pattern.findall(markdown))) < count:
            findings.append(_check(f"{name}: {count} in the file, {converted} in source.md"))
    findings += _lost_links(word.links, markdown) + _removed_characters(word.typed_text)
    return markdown, findings + _missing_words(word.text, markdown)


def _convert_excel(data: bytes, *, skip_hidden_sheets: bool) -> tuple[str, list[Finding]]:
    markdown, findings, text = convert_excel(data, skip_hidden_sheets=skip_hidden_sheets)
    return markdown, [*findings, *missing_words(text, markdown)]


class _PowerPointConverter(PptxConverter):
    def _convert_chart_to_markdown(self, chart: Chart) -> str:
        # It returns nothing for a value such as `#N/A`. Without an empty line, the text or picture
        # after the chart is a row of its table.
        table = super()._convert_chart_to_markdown(chart) or "\n\n[unsupported chart]"
        return f"{table}\n\n"


def _convert_powerpoint(data: bytes) -> tuple[str, list[Finding]]:
    findings, text = powerpoint_findings(data)
    markdown = _to_markdown(with_typed_marks(data), ".pptx", _PowerPointConverter())
    findings += _removed_characters(text)
    return markdown, findings + _missing_words(text, markdown, has_markup=False)


def _convert_pdf(data: bytes) -> tuple[str, list[Finding]]:
    markdown = _to_markdown(data, ".pdf", PdfConverter())
    removed = _removed_characters(markdown)
    # The converter writes only the bars of its tables. A typed bar looks the same.
    markdown = "|".join(map(mark_typed, markdown.split("|")))
    findings, text = pdf_findings(data)
    if unreadable := markdown.count("(cid:"):
        findings.append(_check(f"Characters that cannot be read, shown as `(cid:`: {unreadable}"))
    return markdown, findings + removed + _missing_words(text, markdown, has_markup=False)
