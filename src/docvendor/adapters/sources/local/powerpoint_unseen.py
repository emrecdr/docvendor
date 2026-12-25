"""Finds text of a PowerPoint slide that nobody sees in the presentation."""

import re
from collections.abc import Iterator

from lxml import etree
from pptx.presentation import Presentation
from pptx.shapes.base import BaseShape
from pptx.slide import Slide

from docvendor.adapters.sources.local.office_archive import XML_TRUE
from docvendor.adapters.sources.local.unseen_text import (
    SMALLEST_READABLE_POINTS,
    is_light,
    parse_colour,
)

type _Box = tuple[int, int, int, int]  # left, top, right, bottom

_FILL_RE = re.compile(r"(?:blip|grad|grp|patt|solid)Fill")
_PLAIN_BACKGROUND = "1001"  # the first background of a theme; the others can have a picture


def unseen_texts(presentation: Presentation) -> list[str]:
    """Each passage that is white, very small, hidden or outside its slide."""
    area = (0, 0, presentation.slide_width or 0, presentation.slide_height or 0)
    texts = [
        text.strip()
        for slide in presentation.slides
        for shape in slide.shapes
        for text in _unseen_in_shape(shape, slide, area)
    ]
    return [text for text in texts if text]


def _unseen_in_shape(shape: BaseShape, slide: Slide, area: _Box) -> Iterator[str]:
    box = _box(shape)
    if box is not None and not _overlap(box, area):
        yield _text(shape._element)
        return
    hidden = {
        properties.getparent().getparent()
        for properties in shape._element.iter("{*}cNvPr")
        if properties.get("hidden") in XML_TRUE
    }
    yield from map(_text, hidden)
    is_on_white = _is_on_white(shape, slide)
    for paragraph in shape._element.iter("{*}p"):
        if hidden.isdisjoint(paragraph.iterancestors()):
            runs = paragraph.iterfind("{*}r")
            yield "".join(
                _text(run)
                for run in runs
                if _is_small(run) or (is_on_white and _is_white(run, slide))
            )


def _text(element: etree._Element) -> str:
    return "".join(text.text or "" for text in element.iter("{*}t"))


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
    channels = parse_colour(value)
    return channels is not None and is_light(channels)


def _is_on_white(shape: BaseShape, slide: Slide) -> bool:
    """True when the slide is white, and nothing with a colour can be behind the shape."""
    box = _box(shape)
    if box is None or _has_colour(shape) or not _has_white_background(slide):
        return False
    layout = slide.slide_layout
    return not any(
        _has_colour(other) and _overlap(box, _box(other) or box)
        for shapes in (slide.shapes, layout.shapes, layout.slide_master.shapes)
        for other in shapes
    )


def _has_white_background(slide: Slide) -> bool:
    layout = slide.slide_layout
    for level in (slide, layout, layout.slide_master):
        found = level._element.find("{*}cSld/{*}bg")
        if found is not None:
            plain = found.find("{*}bgRef")
            if plain is not None and plain.get("idx") != _PLAIN_BACKGROUND:
                return False
            colour = found.find("{*}bgPr/{*}solidFill/*" if plain is None else "{*}bgRef/*")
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


def _box(shape: BaseShape) -> _Box | None:
    left, top, width, height = shape.left, shape.top, shape.width, shape.height
    if left is None or top is None or width is None or height is None:
        return None
    return left, top, left + width, top + height


def _overlap(one: _Box, other: _Box) -> bool:
    return one[0] <= other[2] and other[0] <= one[2] and one[1] <= other[3] and other[1] <= one[3]
