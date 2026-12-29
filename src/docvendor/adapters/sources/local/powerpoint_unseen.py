"""Finds text of a PowerPoint slide that nobody sees in the presentation."""

import re
from collections.abc import Callable, Iterable, Iterator
from functools import cache, partial

from lxml import etree
from pptx.presentation import Presentation
from pptx.shapes.base import BaseShape
from pptx.shapes.group import GroupShape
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

_FILL_RE = re.compile(r"(?:blip|grad|grp|no|patt|solid)Fill")
_INNER_AREA = ("chOff", "chExt")
_PLAIN_BACKGROUND = "1001"  # the first background of a theme; the others can have a picture


def unseen_texts(presentation: Presentation) -> list[str]:
    """Each passage that is white, very small, hidden or outside its slide."""
    area = (0, 0, presentation.slide_width or 0, presentation.slide_height or 0)
    texts: list[str] = []
    for slide in presentation.slides:
        coloured_boxes = cache(partial(_coloured_boxes, slide))  # only white text needs them
        for shape, box in _placed(slide.shapes):
            if _is_hidden(shape) or (box is not None and not overlap(box, area)):
                texts.append(text_in(shape._element))
            else:
                texts += _unseen_in_shape(shape, box, slide, coloured_boxes)
    return [text.strip() for text in texts if text.strip()]


def _placed(
    shapes: Iterable[BaseShape], move: Callable[[Box], Box] = lambda box: box
) -> Iterator[tuple[BaseShape, Box | None]]:
    """Each shape, also in a group, and its place on the slide. A hidden group is one shape."""
    for shape in shapes:
        box = _box(shape)
        place = None if box is None else move(box)
        if isinstance(shape, GroupShape) and not _is_hidden(shape):
            inner = _inner_box(shape)
            is_moved = place is not None and inner is not None
            yield from _placed(shape.shapes, partial(_moved, inner, place) if is_moved else move)
        else:
            yield shape, place


def _inner_box(group: GroupShape) -> Box | None:
    """The area of the group in the measure of its shapes."""
    start, size = (group._element.find(f"{{*}}grpSpPr/{{*}}xfrm/{{*}}{n}") for n in _INNER_AREA)
    if start is None or size is None:
        return None
    left, top = int(start.get("x", 0)), int(start.get("y", 0))
    return left, top, left + int(size.get("cx", 0)), top + int(size.get("cy", 0))


def _moved(inner: Box, outer: Box, box: Box) -> Box:
    """The place of `box` when the area `inner` becomes the area `outer`."""
    width, height = inner[2] - inner[0] or 1, inner[3] - inner[1] or 1
    scale_x, scale_y = (outer[2] - outer[0]) / width, (outer[3] - outer[1]) / height
    return (
        outer[0] + (box[0] - inner[0]) * scale_x,
        outer[1] + (box[1] - inner[1]) * scale_y,
        outer[0] + (box[2] - inner[0]) * scale_x,
        outer[1] + (box[3] - inner[1]) * scale_y,
    )


def _is_hidden(shape: BaseShape) -> bool:
    properties = next(shape._element.iter("{*}cNvPr"), None)
    return properties is not None and properties.get("hidden") in XML_TRUE


def _unseen_in_shape(
    shape: BaseShape,
    box: Box | None,
    slide: Slide,
    coloured_boxes: Callable[[], list[Box | None]],
) -> Iterator[str]:
    @cache
    def is_on_white() -> bool:
        return box is not None and not any(overlap(box, other or box) for other in coloured_boxes())

    for paragraph in shape._element.iter("{*}p"):
        yield "".join(
            text_in(run)
            for run in paragraph.iterfind("{*}r")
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
        box
        for shapes in (slide.shapes, layout.shapes, layout.slide_master.shapes)
        for shape, box in _placed(shapes)
        if _has_colour(shape, slide)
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


def _has_colour(shape: BaseShape, slide: Slide) -> bool:
    """True also for a picture, a table and a chart. The style counts only without an own fill."""
    element = shape._element
    if next(element.iter("{*}pic", "{*}graphicFrame"), None) is not None:
        return True
    for fill in element.iterfind("{*}spPr/*"):
        if _FILL_RE.fullmatch(name := etree.QName(fill).localname):
            return name != "noFill" and not _is_white_colour(fill.find("*"), slide)
    fill = element.find("{*}style/{*}fillRef")
    return (
        fill is not None and fill.get("idx") != "0" and not _is_white_colour(fill.find("*"), slide)
    )


def _box(shape: BaseShape) -> Box | None:
    left, top, width, height = shape.left, shape.top, shape.width, shape.height
    if left is None or top is None or width is None or height is None:
        return None
    return left, top, left + width, top + height
