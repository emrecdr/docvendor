"""Finds what a PDF file loses in the conversion, for the report of `docvendor fetch`."""

import io
from collections.abc import Iterator
from functools import cache
from typing import Any

import pdfplumber
import pypdfium2
from pdfplumber.page import Page
from pdfplumber.utils import obj_to_bbox

from docvendor.adapters.sources.local.office_archive import label_checks
from docvendor.adapters.sources.local.unseen_text import (
    SMALLEST_READABLE_POINTS,
    Box,
    Colour,
    is_light,
    overlap,
    unseen_text_checks,
)
from docvendor.domain.models import Finding, FindingKind

type _Part = dict[str, Any]  # a character, a line or an image of pdfplumber

# In another colour space, such as `Separation` or `DeviceN`, 1 means full ink.
_KNOWN_COLOURS = frozenset(
    {"CalGray", "CalRGB", "DeviceCMYK", "DeviceGray", "DeviceRGB", "ICCBased"}
)


def pdf_findings(data: bytes) -> tuple[list[Finding], str]:
    """Return the findings, and the text that source.md should contain."""
    checks = ["Headings, lists and images of a PDF are not kept. Compare all pages."]
    empty: list[str] = []
    unseen: list[str] = []
    try:
        text, gradients = _read_with_second_program(data)
    except pypdfium2.PdfiumError:
        text, gradients = None, frozenset[int]()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        properties = {str(name): str(value) for name, value in (pdf.metadata or {}).items()}
        for page in pdf.pages:
            if not page.chars:
                empty.append(str(page.page_number))
            unseen += _unseen_texts(page, has_gradient=page.page_number in gradients)
            page.close()  # it would keep all its characters in memory
    if empty:
        checks.append(f"Pages without text, probably scans: {', '.join(empty)}")
    checks += unseen_text_checks(unseen, "white, very small or outside the page")
    if text is None:
        checks.append("The words of this PDF cannot be compared with source.md")
    findings = [Finding(FindingKind.CHECK, item) for item in label_checks(properties) + checks]
    return findings, text or ""


def _read_with_second_program(data: bytes) -> tuple[str, frozenset[int]]:
    """The text, and the numbers of the pages with a colour gradient. pdfplumber shows none."""
    texts = []
    gradients = set()
    with pypdfium2.PdfDocument(data) as pdf:
        for number, page in enumerate(pdf, start=1):
            texts.append(page.get_textpage().get_text_range())
            if any(page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_SHADING])):
                gradients.add(number)
            page.close()
    return "\n".join(texts), frozenset(gradients)


def _unseen_texts(page: Page, *, has_gradient: bool) -> Iterator[str]:
    """The passages in the order of the file. A space belongs to the text before it.

    White text on a page with a gradient counts as visible: the place of the gradient is not known.
    """
    coloured = [area for area in (*page.rects, *page.curves) if area["fill"]]
    coloured = [area for area in coloured if not _is_white(area)]
    boxes = [obj_to_bbox(area) for area in (*coloured, *page.images)]
    shown = _shown_area(page)

    @cache  # a line has many characters
    def boxes_at(y: float) -> list[Box]:
        return [box for box in boxes if box[1] <= y <= box[3]]

    def has_colour_behind(character: _Part) -> bool:
        x = (character["x0"] + character["x1"]) / 2
        y = (character["top"] + character["bottom"]) / 2
        return any(box[0] <= x <= box[2] for box in boxes_at(y))

    passage = ""
    for character in page.chars:
        text = character["text"]
        if not text.strip():
            passage += " " if passage else ""
        elif (
            _is_very_small(character)
            or not overlap(obj_to_bbox(character), page.mediabox)
            or not overlap(obj_to_bbox(character), shown)
            or (_is_white(character) and not has_gradient and not has_colour_behind(character))
        ):
            passage += text
        elif passage:
            yield passage.strip()
            passage = ""
    if passage:
        yield passage.strip()


def _shown_area(page: Page) -> Box:
    """What a viewer shows of the page. pdfplumber does not turn this area with the page."""
    left, top, right, bottom = page.cropbox
    if page.rotation in (180, 270):
        width = page.mediabox[0] + page.mediabox[2]
        left, right = width - right, width - left
    if page.rotation in (90, 180):
        height = page.mediabox[1] + page.mediabox[3]
        top, bottom = height - bottom, height - top
    return left, top, right, bottom


def _is_very_small(character: _Part) -> bool:
    # The size of pdfplumber is the width of a character in rotated text.
    return max(character["width"], character["height"]) < SMALLEST_READABLE_POINTS


def _is_white(part: _Part) -> bool:
    return is_light(_colour(part))


def _colour(part: _Part) -> Colour | None:
    """None for a colour that is not known, such as a pattern.

    A line has one number for grey and for a part of any other ink, so this is not known either.
    """
    values = part["non_stroking_color"]
    if part.get("ncs", "DeviceRGB") not in _KNOWN_COLOURS:
        return None
    if not isinstance(values, tuple) or not all(isinstance(v, int | float) for v in values):
        return None
    if len(values) == 4:
        *inks, black = values
        return tuple((1 - ink) * (1 - black) for ink in inks)
    return values or None
