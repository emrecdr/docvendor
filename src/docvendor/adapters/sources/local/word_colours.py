"""Finds what only the colours and sizes of a Word file say. source.md has only the text."""

import re
from collections import Counter
from collections.abc import Iterator
from itertools import groupby

from lxml import etree

from docvendor.adapters.sources.local.unseen_text import (
    EXAMPLE_LENGTH,
    SMALLEST_READABLE_POINTS,
    is_light,
    unseen_text_checks,
)
from docvendor.adapters.sources.local.word_styles import WordStyles, property_value

type _Colour = tuple[float, ...]  # red, green and blue, each between 0 and 1

_COLOUR_RE = re.compile(r"[0-9A-Fa-f]{6}")
_GREY_HIGHLIGHTS: dict[str | None, _Colour] = {
    "black": (0, 0, 0),
    "darkGray": (0.5, 0.5, 0.5),
    "lightGray": (0.75, 0.75, 0.75),
    "white": (1, 1, 1),
}
_ANY_HIGHLIGHT: _Colour = (1, 1, 0)
_GREY = 16 / 255  # with a smaller difference between red, green and blue, a colour looks grey
_LARGEST_SHARE = 1 / 3  # of the text; a colour with more of it is the design of the document


class WordColours:
    """Collects the texts of all parts of one Word file."""

    def __init__(self, styles: WordStyles) -> None:
        self._styles = styles
        self._unseen: list[str] = []
        self._marked: list[tuple[str | None, str]] = []  # the colour of a text, and the text
        self._lengths: Counter[str | None] = Counter()  # of all text with this colour
        self._empty_cells: list[str] = []  # the text of the row

    def add(self, root: etree._Element) -> None:
        runs = [run for run in root.iter("{*}r") if _text(run)]
        for paragraph, found in groupby(runs, _paragraph):
            passage = list(found)
            if unseen := "".join(_text(run) for run in passage if self._is_unseen(run)).strip():
                self._unseen.append(unseen)
            is_heading = self._styles.heading_level(paragraph) is not None
            for (colour, is_marked), same in groupby(passage, _look):
                text = "".join(map(_text, same))
                self._lengths[colour] += len(text)
                if is_marked and text.strip() and not is_heading:
                    self._marked.append((colour, text.strip()))
        for table in root.iter("{*}tbl"):
            for row in list(table.iterfind("{*}tr"))[1:]:  # the first one is probably a header
                if text := _text(row).strip():
                    self._empty_cells += [
                        text
                        for cell in row.iterfind("{*}tc")
                        if not _text(cell).strip() and any(map(_is_coloured, _backgrounds(cell)))
                    ]

    def checks(self) -> list[str]:
        """The texts for the report."""
        checks = unseen_text_checks(self._unseen, "white or very small")
        design = {
            colour
            for colour, length in self._lengths.items()
            if colour is not None and length > self._lengths.total() * _LARGEST_SHARE
        }
        if marked := [text for colour, text in self._marked if colour not in design]:
            checks.append(
                f"Text with a colour or a highlight: {len(marked)}, for example "
                f"`{marked[0][:EXAMPLE_LENGTH]}`. The colour can have a meaning, and source.md "
                "does not have it."
            )
        if rows := self._empty_cells:
            checks.append(
                f"Table cells with a colour but without text: {len(rows)}, for example in the row "
                f"`{rows[0][:EXAMPLE_LENGTH]}`. The colour can have a meaning."
            )
        return checks

    def _is_unseen(self, run: etree._Element) -> bool:
        half_points = self._styles.run_value(run, "sz") or ""
        if half_points.isdecimal() and int(half_points) < 2 * SMALLEST_READABLE_POINTS:
            return True
        colour = _colour(self._styles.run_value(run, "color"))
        return colour is not None and is_light(colour) and not self._has_dark_background(run)

    def _has_dark_background(self, run: etree._Element) -> bool:
        """True also in every shape, because its colour can come from many places."""
        paragraph = _paragraph(run)
        areas = [run, *paragraph.iterfind("{*}pPr")]
        areas += self._styles.definitions(property_value(paragraph, "pPr/pStyle"))
        for area in run.iterancestors("{*}tc", "{*}tbl", "{*}txbxContent"):
            if etree.QName(area).localname == "txbxContent":
                return True
            areas += [*area.iterfind("{*}tcPr"), *area.iterfind("{*}tblPr")]
            areas += self._styles.definitions(property_value(area, "tblPr/tblStyle"))
        return any(not is_light(colour) for area in areas for colour in _backgrounds(area))


def _paragraph(run: etree._Element) -> etree._Element:
    return next(run.iterancestors("{*}p"), run)


def _text(element: etree._Element) -> str:
    return "".join(text.text or "" for text in element.iter("{*}t"))


def _colour(value: str | None) -> _Colour | None:
    """None for no colour, and for `auto`."""
    if value is None or not _COLOUR_RE.fullmatch(value):
        return None
    return tuple(int(value[start : start + 2], 16) / 255 for start in (0, 2, 4))


def _is_coloured(colour: _Colour) -> bool:
    return max(colour) - min(colour) >= _GREY


def _backgrounds(area: etree._Element) -> Iterator[_Colour]:
    """The colours of each highlight and background in `area`."""
    for highlight in area.iter("{*}highlight"):
        value = highlight.get(f"{{{etree.QName(highlight).namespace}}}val")
        if value != "none":
            yield _GREY_HIGHLIGHTS.get(value, _ANY_HIGHLIGHT)
    for shading in area.iter("{*}shd"):
        name = f"{{{etree.QName(shading).namespace}}}"
        is_solid = shading.get(f"{name}val") == "solid"
        if colour := _colour(shading.get(f"{name}{'color' if is_solid else 'fill'}")):
            yield colour


def _look(run: etree._Element) -> tuple[str | None, bool]:
    """The colour that the author gave to this text, and if the text has any mark.

    A link has a colour too, and its text is underlined.
    """
    value = property_value(run, "rPr/color")
    colour = _colour(value)
    is_link = next(run.iterancestors("{*}hyperlink"), None) is not None
    if is_link or colour is None or run.find("{*}rPr/{*}u") is not None or not _is_coloured(colour):
        value = None
    return value, value is not None or any(map(_is_coloured, _backgrounds(run)))
