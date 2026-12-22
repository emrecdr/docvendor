"""Finds what a PowerPoint file loses in the conversion, for the report of `docvendor fetch`."""

import io
from collections.abc import Iterable, Iterator

from pptx import Presentation
from pptx.shapes.autoshape import Shape
from pptx.shapes.base import BaseShape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.shapes.group import GroupShape
from pptx.slide import Slide

from docvendor.adapters.sources.local.office_archive import (
    count_objects,
    objects_text,
    open_archive,
)
from docvendor.domain.models import Finding, FindingKind


def powerpoint_findings(data: bytes) -> tuple[list[Finding], str]:
    """Return the findings, and the text that source.md should contain."""
    with open_archive(data) as archive:
        objects = count_objects(archive)
        has_comments = any(name.startswith("ppt/comments/") for name in archive.namelist())
    slides = list(Presentation(io.BytesIO(data)).slides)

    checks = []
    if charts := objects.pop("charts", 0):
        checks.append(
            f"Charts: {charts}. Each one is a table in source.md, or `[unsupported chart]`. Text "
            "after a chart can be part of its last table row."
        )
    if formulas := sum(1 for slide in slides for _ in slide._element.iter("{*}oMath")):
        objects["formulas"] = formulas
    if objects:
        checks.append(f"Not converted: {objects_text(objects)}")
    checks += _table_checks(slides)
    if hidden := [n for n, slide in enumerate(slides, 1) if slide._element.get("show") == "0"]:
        checks.append(f"Hidden slides are included: {', '.join(map(str, hidden))}")
    if has_comments:
        checks.append("Comments are not copied.")
    checks += [
        f"Text of the slide master is not in source.md: `{text}`" for text in _master_texts(slides)
    ]

    changes = ["Bullet points and their levels are plain lines in source.md."]
    if any(_has_notes(slide) for slide in slides):
        changes.append("Speaker notes are included, below the heading `Notes:`")
    findings = [
        *(Finding(FindingKind.CHECK, text) for text in checks),
        *(Finding(FindingKind.CHANGED, text) for text in changes),
    ]
    return findings, "\n".join(_paragraphs(slides))


def _table_checks(slides: Iterable[Slide]) -> list[str]:
    cells = [
        cell
        for slide in slides
        for shape in _with_grouped_shapes(slide.shapes)
        if isinstance(shape, GraphicFrame) and shape.has_table
        for cell in shape.table.iter_cells()
    ]
    checks = []
    if merged := sum(cell.is_merge_origin for cell in cells):
        checks.append(f"Merged table cells: {merged}. Only the first cell has the value.")
    if split := sum("|" in cell.text for cell in cells):
        checks.append(f"Table cells with `|`: {split}. The next values are in a wrong column.")
    return checks


def _with_grouped_shapes(shapes: Iterable[BaseShape]) -> Iterator[BaseShape]:
    for shape in shapes:
        yield shape
        if isinstance(shape, GroupShape):
            yield from _with_grouped_shapes(shape.shapes)


def _has_notes(slide: Slide) -> bool:
    frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
    return frame is not None and bool(frame.text.strip())


def _master_texts(slides: Iterable[Slide]) -> list[str]:
    """Texts on all slides, such as a classification. The converter reads only the slides."""
    texts = [
        " ".join(shape.text_frame.text.split())
        for slide in slides
        for base in (slide.slide_layout, slide.slide_layout.slide_master)
        for shape in base.shapes
        if isinstance(shape, Shape) and not shape.is_placeholder
    ]
    return [text for text in dict.fromkeys(texts) if text]


def _paragraphs(slides: Iterable[Slide]) -> Iterator[str]:
    for slide in slides:
        for paragraph in slide._element.iter("{*}p"):
            if next(paragraph.iterancestors("{*}Fallback"), None) is None:
                yield "".join(
                    " " if element.text is None else element.text
                    for element in paragraph.iter("{*}t", "{*}br")
                )
