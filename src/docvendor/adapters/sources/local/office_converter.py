"""Converts Word, PowerPoint and PDF files with MarkItDown. Needs the extra `docvendor[office]`."""

import base64
import io
import os
import re
from collections import Counter
from pathlib import Path, PurePosixPath

# MarkItDown loads ONNX Runtime, which sends usage data to Microsoft unless this is set before.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import pdfplumber
from markitdown import ArchiveLimits, DocumentConverter, MarkItDown, StreamInfo
from markitdown.converters import DocxConverter, PdfConverter, PptxConverter

from docvendor.adapters.sources.local import office_archive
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
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f]")
# The star of an escaped "\*" is text.
_MARKUP_RE = re.compile(r"\\(?=[*_|])|(?<!\\)\*|~~|</?(?:s|sub|sup|u)>")
_WORD_RE = re.compile(r"\w{2,}")
_FORMULA_RE = re.compile(r"\$\$.+?\$\$|(?<!\$)\$(?![\s$])[^$\n]*(?<!\s)\$(?!\d)", re.DOTALL)
_WORDS_SHOWN = 10


def convert_office_file(
    data: bytes, suffix: str, assets_dir: Path, assets_prefix: PurePosixPath
) -> tuple[str, tuple[Finding, ...]]:
    """Return the Markdown and the findings. Save the images in `assets_dir`.

    Raise ExportError when the file cannot be converted.
    """
    convert = {".docx": _convert_word, ".pdf": _convert_pdf, ".pptx": _convert_powerpoint}[suffix]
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
        io.BytesIO(data), stream_info=StreamInfo(extension=suffix), keep_data_uris=True
    )
    return _CONTROL_RE.sub(" ", result.markdown).strip()


def _save_images(
    markdown: str, assets_dir: Path, assets_prefix: PurePosixPath
) -> tuple[str, list[str]]:
    """Turn each data URI into a file. The same image gives one file."""
    names: dict[tuple[str, ...], str] = {}

    def save(uri: re.Match[str]) -> str:
        image = uri.groups()
        kind, content = image
        if image not in names:
            names[image] = f"image-{len(names) + 1}{_IMAGE_SUFFIXES.get(kind.lower(), '.bin')}"
            assets_dir.mkdir(parents=True, exist_ok=True)
            (assets_dir / names[image]).write_bytes(base64.b64decode(content))
        return f"]({assets_prefix / names[image]}"

    return _DATA_URI_RE.sub(save, markdown), list(names.values())


def _words(text: str) -> Counter[str]:
    soft_hyphen = "\xad"  # it splits a word on the page only
    return Counter(_WORD_RE.findall(text.replace(soft_hyphen, "").casefold()))


def _missing_words(text: str, markdown: str) -> list[Finding]:
    """Report words of the file that `markdown` does not have, whatever the reason is."""
    prose = _MARKUP_RE.sub("", _DATA_URI_RE.sub("", markdown))
    missing = _words(text) - _words(prose)
    if not missing:
        return []
    examples = ", ".join(f"`{word}`" for word in sorted(missing)[:_WORDS_SHOWN])
    return [_check(f"Words that are not in source.md: {missing.total()}, for example {examples}")]


def _convert_word(data: bytes) -> tuple[str, list[Finding]]:
    word = repair_word(data)
    markdown = _to_markdown(word.data, ".docx", DocxConverter())
    findings = [*word.findings]
    if word.formulas:
        converted = len(_FORMULA_RE.findall(markdown))
        findings.append(_check(f"Formulas: {word.formulas} in the file, {converted} in source.md"))
    lost_images = word.images - len(_DATA_URI_RE.findall(markdown))
    if lost_images > 0:
        findings.append(_check(f"Images that are not saved, such as linked ones: {lost_images}"))
    return markdown, findings + _missing_words(word.text, markdown)


def _convert_powerpoint(data: bytes) -> tuple[str, list[Finding]]:
    findings, text = powerpoint_findings(data)
    markdown = _to_markdown(data, ".pptx", PptxConverter())
    return markdown, findings + _missing_words(text, markdown)


def _convert_pdf(data: bytes) -> tuple[str, list[Finding]]:
    markdown = _to_markdown(data, ".pdf", PdfConverter())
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
