"""Finds what only the colours and sizes of a Word file say. source.md has only the text."""

from collections import Counter
from collections.abc import Iterator
from functools import cache
from itertools import groupby

from lxml import etree

from docvendor.adapters.markdown_utils import inline_code
from docvendor.adapters.sources.local.unseen_text import (
    EXAMPLE_LENGTH,
    SMALLEST_READABLE_POINTS,
    Colour,
    is_light,
    parse_colour,
    text_in,
    unseen_text_checks,
)
from docvendor.adapters.sources.local.word_styles import WordStyles, attribute, property_value

_GREY_HIGHLIGHTS: dict[str, Colour] = {
    "black": (0, 0, 0),
    "darkGray": (0.5, 0.5, 0.5),
    "lightGray": (0.75, 0.75, 0.75),
    "white": (1, 1, 1),
}
_ANY_HIGHLIGHT: Colour = (1, 1, 0)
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
        # A table with thousands of white texts asks for the same style and table each time.
        self._is_dark_style = cache(self._find_dark_style)
        self._is_dark_area = cache(self._find_dark_area)

    def add(self, root: etree._Element) -> None:
        runs = [run for run in root.iter("{*}r") if _own_text(run)]
        for paragraph, found in groupby(runs, _paragraph):
            passage = list(found)
            if unseen := "".join(_own_text(run) for run in passage if self._is_unseen(run)).strip():
                self._unseen.append(unseen)
            is_heading = self._styles.heading_level(paragraph) is not None
            for (colour, is_marked), same in groupby(passage, _look):
                text = "".join(map(_own_text, same))
                self._lengths[colour] += len(text)
                if is_marked and text.strip() and not is_heading:
                    self._marked.append((colour, text.strip()))
        for table in root.iter("{*}tbl"):
            for row in list(table.iterfind("{*}tr"))[1:]:  # the first one is probably a header
                if text := text_in(row).strip():
                    self._empty_cells += [
                        text
                        for cell in row.iterfind("{*}tc")
                        if not text_in(cell).strip()
                        and not _continues_a_cell(cell)
                        and any(map(_is_coloured, _backgrounds(cell)))
                    ]

    def checks(self) -> list[str]:
        """The texts for the report."""
        checks = unseen_text_checks(self._unseen, "white or very small")
        largest = self._lengths.total() * _LARGEST_SHARE
        design = {
            colour
            for colour, length in self._lengths.items()
            if colour is not None and length > largest
        }
        if marked := [text for colour, text in self._marked if colour not in design]:
            checks.append(
                f"Text with a colour or a highlight: {len(marked)}, for example "
                f"{inline_code(marked[0][:EXAMPLE_LENGTH])}. The colour can have a meaning, and "
                "source.md does not have it."
            )
        if rows := self._empty_cells:
            checks.append(
                f"Table cells with a colour but without text: {len(rows)}, for example in the row "
                f"{inline_code(rows[0][:EXAMPLE_LENGTH])}. The colour can have a meaning."
            )
        return checks

    def _is_unseen(self, run: etree._Element) -> bool:
        half_points = self._styles.run_value(run, "sz") or ""
        if half_points.isdecimal() and int(half_points) < 2 * SMALLEST_READABLE_POINTS:
            return True
        colour = parse_colour(self._styles.run_value(run, "color"))
        return is_light(colour) and not self._has_dark_background(run)

    def _has_dark_background(self, run: etree._Element) -> bool:
        paragraph = _paragraph(run)
        return (
            any(map(_is_dark, (run, *paragraph.iterfind("{*}pPr"))))
            or self._is_dark_style(property_value(run, "rPr/rStyle"))
            or self._is_dark_style(property_value(paragraph, "pPr/pStyle"))
            or any(map(self._is_dark_area, run.iterancestors("{*}tc", "{*}tbl", "{*}txbxContent")))
        )

    def _find_dark_area(self, area: etree._Element) -> bool:
        """True also for every shape, because its colour can come from many places."""
        if etree.QName(area).localname == "txbxContent":
            return True
        own = (*area.iterfind("{*}tcPr"), *area.iterfind("{*}tblPr"))
        return any(map(_is_dark, own)) or self._is_dark_style(
            property_value(area, "tblPr/tblStyle")
        )

    def _find_dark_style(self, style_id: str | None) -> bool:
        return any(map(_is_dark, self._styles.definitions(style_id)))


def _paragraph(run: etree._Element) -> etree._Element:
    return next(run.iterancestors("{*}p"), run)


def _own_text(run: etree._Element) -> str:
    """Without the text of a shape in the run: the shape has its own runs."""
    return "".join(text.text or "" for text in run.iterfind("{*}t"))


def _continues_a_cell(cell: etree._Element) -> bool:
    """True for a cell that is merged with the cell above it, which has the text."""
    merge = cell.find("{*}tcPr/{*}vMerge")
    return merge is not None and attribute(merge, "val") != "restart"


def _is_coloured(colour: Colour) -> bool:
    return max(colour) - min(colour) >= _GREY


def _is_dark(area: etree._Element) -> bool:
    return any(not is_light(colour) for colour in _backgrounds(area))


def _backgrounds(area: etree._Element) -> Iterator[Colour]:
    """The colours of each highlight and background in `area`."""
    for highlight in area.iter("{*}highlight"):
        value = attribute(highlight, "val")
        if value != "none":
            yield _GREY_HIGHLIGHTS.get(value, _ANY_HIGHLIGHT)
    for shading in area.iter("{*}shd"):
        is_solid = attribute(shading, "val") == "solid"
        if colour := parse_colour(attribute(shading, "color" if is_solid else "fill")):
            yield colour


def _look(run: etree._Element) -> tuple[str | None, bool]:
    """The colour that the author gave to this text, and if the text has any mark.

    A link has a colour too, and its text is underlined.
    """
    value = property_value(run, "rPr/color")
    colour = parse_colour(value)
    if (
        colour is None
        or not _is_coloured(colour)
        or run.find("{*}rPr/{*}u") is not None
        or next(run.iterancestors("{*}hyperlink"), None) is not None
    ):
        value = None
    return value, value is not None or any(map(_is_coloured, _backgrounds(run)))
