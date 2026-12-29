"""Finds text of a PowerPoint slide that nobody sees in the presentation."""

import re
from collections.abc import Callable, Iterator
from functools import cache, partial

from lxml import etree
from pptx.presentation import Presentation
from pptx.shapes.base import BaseShape
from pptx.slide import Slide

from docvendor.adapters.sources.local.office_archive import XML_TRUE
from docvendor.adapters.sources.local.unseen_text import (
    SMALLEST_READABLE_POINTS,
    Box,
    is_light,
    overlap,
    parse_colour,
    text_in,
)

_FILL_RE = re.compile(r"(?:blip|grad|grp|patt|solid)Fill")
_PLAIN_BACKGROUND = "1001"  # the first background of a theme; the others can have a picture


def unseen_texts(presentation: Presentation) -> list[str]:
    """Each passage that is white, very small, hidden or outside its slide."""
    area = (0, 0, presentation.slide_width or 0, presentation.slide_height or 0)
    texts: list[str] = []
    for slide in presentation.slides:
        coloured_boxes = cache(partial(_coloured_boxes, slide))  # only white text needs them
        for shape in slide.shapes:
            texts += _unseen_in_shape(shape, slide, area, coloured_boxes)
    return [text.strip() for text in texts if text.strip()]


def _unseen_in_shape(
    shape: BaseShape, slide: Slide, area: Box, coloured_boxes: Callable[[], list[Box | None]]
) -> Iterator[str]:
    box = _box(shape)
    if box is not None and not overlap(box, area):
        yield text_in(shape._element)
        return

    @cache
    def is_on_white() -> bool:
        return box is not None and not any(overlap(box, other or box) for other in coloured_boxes())

    hidden = {
        properties.getparent().getparent()
        for properties in shape._element.iter("{*}cNvPr")
        if properties.get("hidden") in XML_TRUE
    }
    yield from map(text_in, hidden)
    for paragraph in shape._element.iter("{*}p"):
        if hidden.isdisjoint(paragraph.iterancestors()):
            runs = paragraph.iterfind("{*}r")
            yield "".join(
                text_in(run)
                for run in runs
                if _is_small(run) or (_is_white(run, slide) and is_on_white())
            )


def _is_small(run: etree._Element) -> bool:
    properties = run.find("{*}rPr")
    size = "" if properties is None else properties.get("sz", "")
    return size.isdecimal() and int(size) < 100 * SMALLEST_READABLE_POINTS


def _is_white(run: etree._Element, slide: Slide) -> bool:
    return _is_white_colour(run.find("{*}rPr/{*}solidFill/*"), slide)


def _is_white_colour(colour: etree._Element | None, slide: Slide) -> bool:
    if colour is None or len(colour):  # with a child, such as `lumMod`, it is another colour
        return False
    value = colour.get("lastClr") or colour.get("val", "")
    if etree.QName(colour).localname == "schemeClr":
        names = slide.slide_layout.slide_master._element.find("{*}clrMap")
        return value == "lt1" or (names is not None and names.get(value) == "lt1")
    return is_light(parse_colour(value))


def _coloured_boxes(slide: Slide) -> list[Box | None]:
    """The place of each shape with a colour. None when the colour can be everywhere."""
    if not _has_white_background(slide):
        return [None]
    layout = slide.slide_layout
    return [
        _box(shape)
        for shapes in (slide.shapes, layout.shapes, layout.slide_master.shapes)
        for shape in shapes
        if _has_colour(shape)
    ]


def _has_white_background(slide: Slide) -> bool:
    layout = slide.slide_layout
    for level in (slide, layout, layout.slide_master):
        found = level._element.find("{*}cSld/{*}bg")
        if found is not None:
            colour = found.find("{*}bgPr/{*}solidFill/*")
            if colour is None:
                colour = found.find(f"{{*}}bgRef[@idx='{_PLAIN_BACKGROUND}']/*")
            return _is_white_colour(colour, slide)
    return True


def _has_colour(shape: BaseShape) -> bool:
    """True also for a picture, a table and a chart."""
    element = shape._element
    if next(element.iter("{*}pic", "{*}graphicFrame"), None) is not None:
        return True
    fills = [part for area in element.iter("{*}spPr", "{*}grpSpPr") for part in area]
    return any(_FILL_RE.fullmatch(etree.QName(fill).localname) for fill in fills) or any(
        fill.get("idx") != "0" for fill in element.iter("{*}fillRef")
    )


def _box(shape: BaseShape) -> Box | None:
    left, top, width, height = shape.left, shape.top, shape.width, shape.height
    if left is None or top is None or width is None or height is None:
        return None
    return left, top, left + width, top + height
