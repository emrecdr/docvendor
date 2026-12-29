"""Finds what a PowerPoint file loses in the conversion, for the report of `docvendor fetch`."""

import io
from collections.abc import Iterable, Iterator

from lxml import etree
from pptx import Presentation
from pptx.opc.package import XmlPart
from pptx.shapes.autoshape import Shape
from pptx.slide import Slide

from docvendor.adapters.markdown_utils import inline_code
from docvendor.adapters.sources.local.office_archive import (
    count_objects,
    open_archive,
    sensitivity_labels,
    unconverted_objects,
)
from docvendor.adapters.sources.local.powerpoint_unseen import unseen_texts
from docvendor.adapters.sources.local.unseen_text import unseen_text_checks
from docvendor.adapters.typed_marks import mark_typed, mark_typed_picture_text
from docvendor.domain.models import Finding, FindingKind


def powerpoint_findings(data: bytes) -> tuple[list[Finding], str]:
    """Return the findings, and the text that source.md should contain."""
    with open_archive(data) as archive:
        objects = count_objects(archive)
        checks = sensitivity_labels(archive)
        has_comments = any(name.startswith("ppt/comments/") for name in archive.namelist())
    presentation = Presentation(io.BytesIO(data))
    slides = list(presentation.slides)

    if charts := objects.pop("charts", 0):
        checks.append(
            f"Charts: {charts}. Each one is a table in source.md, or `[unsupported chart]`."
        )
    if formulas := sum(1 for slide in slides for _ in slide._element.iter("{*}oMath")):
        objects["formulas"] = formulas
    checks += unconverted_objects(objects)
    checks += _table_checks(slides)
    texts = [slide._element for slide in slides]
    texts += [slide.notes_slide._element for slide in slides if slide.has_notes_slide]
    if raised := sum(_is_raised(run) for text in texts for run in text.iter("{*}r")):
        checks.append(
            f"Superscript or subscript: {raised}. It is normal text in source.md, so a power looks "
            "like another number."
        )
    if hidden := [n for n, slide in enumerate(slides, 1) if slide._element.get("show") == "0"]:
        checks.append(f"Hidden slides are included: {', '.join(map(str, hidden))}")
    checks += unseen_text_checks(
        unseen_texts(presentation), "white, very small, hidden or outside the slide"
    )
    if has_comments:
        checks.append("Comments are not copied.")
    checks += [
        f"Text of the slide master is not in source.md: {inline_code(text)}"
        for text in _master_texts(slides)
    ]

    changes = ["Bullet points and their levels are plain lines in source.md."]
    if any(_has_notes(slide) for slide in slides):
        changes.append("Speaker notes are included, below the heading `Notes:`")
    findings = [
        *(Finding(FindingKind.CHECK, text) for text in checks),
        *(Finding(FindingKind.CHANGED, text) for text in changes),
    ]
    return findings, "\n".join(_paragraphs(slides))


def with_typed_marks(data: bytes) -> bytes:
    """The file with a stand-in for each typed mark, see `typed_marks.py`."""
    presentation = Presentation(io.BytesIO(data))
    for part in presentation.part.package.iter_parts():
        if not isinstance(part, XmlPart):
            continue
        for text in part._element.iter("{*}t", "{*}v"):  # `v` is a text or number of a chart
            text.text = mark_typed(text.text or "")
        for shape in part._element.iter("{*}cNvPr"):
            for name in {"descr", "name"} & {*shape.attrib}:
                shape.set(name, mark_typed_picture_text(shape.get(name, "")))
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _table_checks(slides: Iterable[Slide]) -> list[str]:
    cells = [cell for slide in slides for cell in slide._element.iter("{*}tc")]
    checks = []
    if merged := sum(cell.is_merge_origin for cell in cells):
        checks.append(f"Merged table cells: {merged}. Only the first cell has the value.")
    return checks


def _is_raised(run: etree._Element) -> bool:
    properties = run.find("{*}rPr")
    return properties is not None and properties.get("baseline", "0") != "0"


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
                yield "".join(part.text or " " for part in paragraph.iter("{*}t", "{*}br"))
