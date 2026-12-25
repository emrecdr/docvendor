"""Finds what a PDF file loses in the conversion, for the report of `docvendor fetch`."""

import io
from collections.abc import Iterator, Mapping
from typing import Any

import pdfplumber
import pypdfium2
from pdfplumber.page import Page

from docvendor.adapters.sources.local.office_archive import label_checks
from docvendor.adapters.sources.local.unseen_text import (
    SMALLEST_READABLE_POINTS,
    Colour,
    is_light,
    unseen_text_checks,
)

type _Part = Mapping[str, Any]  # a character, a line or an image of pdfplumber

# In another colour space, such as `Separation`, 1 means full ink.
_KNOWN_COLOURS = ("Device", "Cal", "ICCBased")


def pdf_checks(data: bytes) -> list[str]:
    """Return the texts for the report."""
    checks = ["Headings, lists and images of a PDF are not kept. Compare all pages."]
    empty: list[str] = []
    unseen: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        properties = {str(name): str(value) for name, value in (pdf.metadata or {}).items()}
        for page in pdf.pages:
            if not page.chars:
                empty.append(str(page.page_number))
            unseen += _unseen_texts(page)
            page.close()  # it would keep all its characters in memory
    if empty:
        checks.append(f"Pages without text, probably scans: {', '.join(empty)}")
    checks += unseen_text_checks(unseen, "white, very small or outside the page")
    return label_checks(properties) + checks


def pdf_text(data: bytes) -> str | None:
    """The text as another program reads it. None when it cannot open the file."""
    texts = []
    try:
        pdf = pypdfium2.PdfDocument(data)
        for page in pdf:
            texts.append(page.get_textpage().get_text_range())
            page.close()
        pdf.close()
    except pypdfium2.PdfiumError:
        return None
    return "\n".join(texts)


def _unseen_texts(page: Page) -> Iterator[str]:
    """The passages in the order of the file. A space belongs to the text before it."""
    passage = ""
    for character in page.chars:
        text = character["text"]
        if not text.strip():
            passage += " " if passage else ""
        elif _is_unseen(character, page):
            passage += text
        elif passage:
            yield passage.strip()
            passage = ""
    if passage:
        yield passage.strip()


def _is_unseen(character: _Part, page: Page) -> bool:
    # The size of pdfplumber is the width of a character in rotated text.
    if max(character["width"], character["height"]) < SMALLEST_READABLE_POINTS:
        return True
    left, top, right, bottom = page.bbox
    if (
        character["x1"] < left
        or character["x0"] > right
        or character["bottom"] < top
        or character["top"] > bottom
    ):
        return True
    return _is_white(character) and not _has_colour_behind(character, page)


def _is_white(part: _Part) -> bool:
    colour = _colour(part)
    return colour is not None and is_light(colour)


def _colour(part: _Part) -> Colour | None:
    """None for a colour that is not known, such as a pattern.

    A line has one number for grey and for a part of any other ink, so this is not known either.
    """
    values = part["non_stroking_color"]
    if not str(part.get("ncs", "DeviceRGB")).startswith(_KNOWN_COLOURS):
        return None
    if not isinstance(values, tuple) or not all(isinstance(v, int | float) for v in values):
        return None
    if len(values) == 4:
        *inks, black = values
        return tuple((1 - ink) * (1 - black) for ink in inks)
    return values or None


def _has_colour_behind(character: _Part, page: Page) -> bool:
    x = (character["x0"] + character["x1"]) / 2
    y = (character["top"] + character["bottom"]) / 2
    areas = [area for area in (*page.rects, *page.curves) if area["fill"] and not _is_white(area)]
    return any(
        area["x0"] <= x <= area["x1"] and area["top"] <= y <= area["bottom"]
        for area in (*areas, *page.images)
    )
