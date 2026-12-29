"""Tests for the conversion of Word, PowerPoint and PDF files."""

import hashlib
import html
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

import pypdfium2
import pytest
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.dml.color import ColorFormat, RGBColor
from pptx.dml.fill import FillFormat
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.enum.shapes import MSO_SHAPE
from pptx.presentation import Presentation as PptxPresentation
from pptx.shapes.autoshape import Shape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.slide import Slide
from pptx.text.text import Font
from pptx.util import Inches, Pt

from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.office import OfficeFileSource
from docvendor.adapters.sources.local.office_converter import convert_office_file
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import DocumentEntry, SourceKind
from tests.office_files import (
    live_elements,
    make_archive,
    make_docx,
    make_pdf,
    make_png,
    make_pptx,
    paragraph,
    picture,
    presentation_bytes,
    relationships,
    styled,
    word_xml,
)

PREFIX = PurePosixPath("attachments/deck")
BLUE = RGBColor(0, 32, 96)
SHOW_TELEMETRY_SWITCH = """
import os, sys
class Finder:
    def find_spec(self, name, path=None, target=None):
        if name == "onnxruntime":
            print(os.environ.get("ORT_DISABLE_TELEMETRY"))
sys.meta_path.insert(0, Finder())
import docvendor.adapters.sources.local.office_converter
"""
ENTRY = DocumentEntry(
    SourceKind.LOCAL, "https://contoso.sharepoint.com/guide.docx", PurePosixPath("source.md")
)


def _convert(data: bytes, suffix: str, folder: Path) -> tuple[str, list[str]]:
    markdown, findings = convert_office_file(data, suffix, folder / PREFIX, PREFIX)
    return markdown, [finding.text for finding in findings]


def _damaged_pptx() -> bytes:
    """A slide with the wrong content type. python-pptx raises AttributeError for it."""
    with zipfile.ZipFile(io.BytesIO(make_pptx())) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    types = parts["[Content_Types].xml"]
    parts["[Content_Types].xml"] = types.replace(b"presentationml.slide+xml", b"x+xml")
    return make_archive(parts)


def test_onnxruntime_sends_no_usage_data() -> None:
    """MarkItDown loads ONNX Runtime, which reads the switch only when it is loaded."""
    env = {key: value for key, value in os.environ.items() if key != "ORT_DISABLE_TELEMETRY"}
    command = [sys.executable, "-c", SHOW_TELEMETRY_SWITCH]
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["1"]


def test_source_describes_the_file(tmp_path: Path) -> None:
    path = tmp_path / "Release guideline.docx"
    path.write_bytes(make_docx(paragraph("Hello")))
    source = OfficeFileSource(path)
    source.validate(ENTRY)
    remote = source.fetch_remote(ENTRY)

    assert remote.document_id == "release-guideline-docx"
    assert remote.title == "Release guideline"
    assert remote.revision == hashlib.sha256(path.read_bytes()).hexdigest()
    assert remote.last_modified is None
    assert source.canonical_key(ENTRY) == ENTRY.url

    path.unlink()  # the revision and the conversion use the same bytes
    staged = source.export(ENTRY, remote, tmp_path, PREFIX)
    assert staged.markdown_file.read_bytes() == b"Hello\n"
    with pytest.raises(RemoteDocumentError, match="Cannot read"):
        OfficeFileSource(path).fetch_remote(ENTRY)


@pytest.mark.parametrize(
    ("name", "document_id"),
    [("Résumé (v2).PDF", "resume-v2-pdf"), ("指南.docx", "docx"), (f"{'a' * 100}.pdf", "a" * 80)],
)
def test_document_id_is_a_safe_folder_name(tmp_path: Path, name: str, document_id: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"content")
    assert OfficeFileSource(path).fetch_remote(ENTRY).document_id == document_id


@pytest.mark.parametrize(
    ("name", "content", "title"),
    [
        (
            "a.docx",
            make_docx(styled("Heading1", "Release guideline") + paragraph("Text")),
            "Release guideline",
        ),
        # A later heading is a chapter, such as "Introduction".
        ("a.docx", make_docx(paragraph("Text") + styled("Heading1", "Introduction")), None),
        # Its first heading is often not the title, and its title property is mostly a default.
        ("a.pptx", make_pptx(), None),
    ],
)
def test_title_of_a_word_file_is_its_first_line_when_that_is_a_heading(
    tmp_path: Path, name: str, content: bytes, title: str | None
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    source = OfficeFileSource(path)
    staged = source.export(ENTRY, source.fetch_remote(ENTRY), tmp_path, PREFIX)
    assert staged.title == title


def test_powerpoint(tmp_path: Path) -> None:
    markdown, findings = _convert(make_pptx(), ".pptx", tmp_path)

    assert "# Release plan" in markdown
    assert "| Admin | read |" in markdown
    assert "Say this aloud" in markdown
    saved = {path.name: path.read_bytes() for path in (tmp_path / PREFIX).iterdir()}
    assert saved == {"image-1.png": make_png(10), "image-2.png": make_png(20)}
    assert markdown.count("](attachments/deck/image-1.png)") == 2
    assert markdown.count("](attachments/deck/image-2.png)") == 1
    assert findings == [
        "Charts: 1. Each one is a table in source.md, or `[unsupported chart]`.",
        "Merged table cells: 1. Only the first cell has the value.",
        "Hidden slides are included: 2",
        "Bullet points and their levels are plain lines in source.md.",
        "Speaker notes are included, below the heading `Notes:`",
    ]


def test_content_after_a_chart_is_not_part_of_its_table(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    data = ChartData()
    data.categories = ["Q1"]
    data.add_series("Releases", (3,))
    size = Inches(1), Inches(1)
    for top in (1, 3):
        slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0), Inches(top), *size, data)
    slide.shapes.add_textbox(Inches(0), Inches(2), *size).text_frame.text = "After the chart"
    slide.shapes.add_picture(io.BytesIO(make_png(1)), Inches(0), Inches(4), *size)

    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)

    table = "| Category | Releases |\n|---|---|\n| Q1 | 3.0 |\n\n"
    assert f"{table}After the chart\n" in markdown
    assert f"{table}![image.png](attachments/deck/image-1.png)" in markdown


def test_a_chart_with_an_error_value_is_named(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    data = ChartData()
    data.categories = ["Q1"]
    data.add_series("Releases", (3,))
    area = Inches(0), Inches(0), Inches(1), Inches(1)
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *area, data)
    frame = slide.shapes[0]
    assert isinstance(frame, GraphicFrame)
    next(frame.chart._chartSpace.iter("{*}val")).find(".//{*}v").text = "#N/A"
    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert markdown == "<!-- Slide number: 1 -->\n\n[unsupported chart]"


UNSEEN = (
    "Text that a reader of the original cannot see well, because it is white, very small, hidden "
)
UNSEEN += "or outside the slide: {}, for example `{}`. It is normal text in source.md."


def _text_box(slide: Slide, text: str, left: float = 1, top: float = 1) -> Shape:
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(2), Inches(1))
    box.text_frame.text = text
    return box


def _font(box: Shape) -> Font:
    return box.text_frame.paragraphs[0].runs[0].font


def _paint(fill: FillFormat, value: RGBColor | MSO_THEME_COLOR = BLUE) -> None:
    fill.solid()
    colour: ColorFormat = fill.fore_color
    if isinstance(value, RGBColor):
        colour.rgb = value
    else:
        colour.theme_color = value


def _unseen(presentation: PptxPresentation, folder: Path) -> list[str]:
    markdown, findings = _convert(presentation_bytes(presentation), ".pptx", folder)
    assert "secret" in markdown
    return [text for text in findings if "cannot see" in text]


@pytest.mark.parametrize(
    "kind",
    [
        "white",
        "theme",
        "small",
        "hidden",
        "outside",
        "group",
        "far away in a group",
        "hidden group",
        "white on a white box",
        "white on a box without a fill",
        "white on a white panel",
    ],
)
def test_text_on_a_slide_that_nobody_sees_is_reported(tmp_path: Path, kind: str) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shown = _text_box(slide, "shown", top=4)
    box = _text_box(slide, "secret", left=-3 if kind in {"outside", "group"} else 1)
    panel = Inches(0), Inches(0), Inches(5), Inches(2)
    if kind.startswith("white on"):
        _font(box).color.rgb = RGBColor(255, 255, 255)
    match kind:
        case "white":
            _font(box).color.rgb = RGBColor(255, 255, 255)
        case "theme":
            _font(box).color.theme_color = MSO_THEME_COLOR.BACKGROUND_1
        case "small":
            _font(box).size = Pt(1)
        case "hidden":
            box._element.nvSpPr.cNvPr.set("hidden", "1")
        case "group":
            slide.shapes.add_group_shape([box])
        case "hidden group":
            group = slide.shapes.add_group_shape([box])
            next(group._element.iter("{*}cNvPr")).set("hidden", "1")
        case "far away in a group":
            box.left = Inches(40)
            group = slide.shapes.add_group_shape([shown, box])
            inner = slide.shapes.add_group_shape([group])
            inner.left = Inches(2)
        case "white on a white box":
            _paint(box.fill, MSO_THEME_COLOR.BACKGROUND_1)
        case "white on a box without a fill":
            shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *panel)
            shape.fill.background()
        case "white on a white panel":
            shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *panel)
            _paint(shape.fill, RGBColor(255, 255, 255))
    assert _unseen(presentation, tmp_path) == [UNSEEN.format(1, "secret")]


@pytest.mark.parametrize(
    "behind", ["fill", "shape", "style", "group", "layout", "slide", "partly outside"]
)
def test_white_text_with_a_colour_behind_it_is_not_reported(tmp_path: Path, behind: str) -> None:
    presentation = Presentation()
    layout = presentation.slide_layouts[6]
    slide = presentation.slides.add_slide(layout)
    box = _text_box(slide, "no secret", left=-1 if behind == "partly outside" else 1)
    if behind != "partly outside":
        _font(box).color.rgb = RGBColor(255, 255, 255)
    size = Inches(0), Inches(0), Inches(9), Inches(2)
    match behind:
        case "fill":
            _paint(box.fill)
        case "shape":
            _paint(slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *size).fill)
        case "style":  # a new shape has the colour of the theme
            slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *size)
        case "group":
            group = slide.shapes.add_group_shape([box])
            _paint(group.shapes.add_shape(MSO_SHAPE.RECTANGLE, *size).fill)
        case "layout":
            image = slide.shapes.add_picture(io.BytesIO(make_png(1)), *size)
            layout.shapes._spTree.append(image._element)
        case "slide":
            _paint(slide.background.fill)
    assert _unseen(presentation, tmp_path) == []


def test_powerpoint_content_that_is_lost_is_reported(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    area = (Inches(0), Inches(0), Inches(4), Inches(1))
    label = slide.shapes.add_textbox(*area)
    label.text_frame.text = "Internal use"
    slide.slide_layout.shapes._spTree.append(label._element)  # moves it out of the slide
    slide.shapes.add_table(1, 1, *area).table.cell(0, 0).text = "read|write"
    limit = slide.shapes.add_textbox(*area).text_frame.paragraphs[0]
    limit.add_run().text = "Run <tool> for 10"
    limit.add_run().text = "6"
    limit.runs[1].font._element.set("baseline", "30000")
    notes = slide.notes_slide.notes_text_frame
    assert notes is not None
    notes.text = "10"
    notes.paragraphs[0].runs[0].font._element.set("baseline", "30000")
    buffer = io.BytesIO(presentation_bytes(presentation))
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr("ppt/comments/comment1.xml", "<a/>")
        archive.writestr("ppt/diagrams/data1.xml", "<a/>")

    markdown, findings = _convert(buffer.getvalue(), ".pptx", tmp_path)
    assert "Internal use" not in markdown
    assert "Run \\<tool> for 106" in markdown
    assert "| read\\|write |" in markdown
    assert "\n<!-- Slide number: 1 -->" in f"\n{markdown}"
    assert findings == [
        "Not converted: diagrams (1)",
        "Superscript or subscript: 2. It is normal text in source.md, so a power looks like "
        "another number.",
        "Comments are not copied.",
        "Text of the slide master is not in source.md: `Internal use`",
        "Bullet points and their levels are plain lines in source.md.",
        "Speaker notes are included, below the heading `Notes:`",
    ]


def test_images_that_browsers_do_not_show_are_reported(tmp_path: Path) -> None:
    data = make_docx(
        picture('r:embed="one-image"', alt="Flow [new]") + picture('r:embed="two-image"'),
        {
            "word/_rels/document.xml.rels": relationships(
                {"one-image": "media/a.png", "two-image": "media/b.emf"}
            ),
            "word/media/a.png": make_png(10),
            "word/media/b.emf": b"drawing",
        },
    )
    markdown, findings = _convert(data, ".docx", tmp_path)
    assert "![Flow (new)](attachments/deck/image-1.png)" in markdown
    assert (tmp_path / PREFIX / "image-2.emf").read_bytes() == b"drawing"
    assert findings == ["Browsers do not show this image: `attachments/deck/image-2.emf`"]


def test_an_example_of_an_embedded_image_is_text(tmp_path: Path) -> None:
    text = "![x](data:image/png;base64,abc)"
    markdown, _ = _convert(make_pdf(f"{text} <tool>"), ".pdf", tmp_path)
    assert markdown == "![x]\\(data:image/png;base64,abc) \\<tool>"
    assert not (tmp_path / PREFIX).exists()

    presentation = Presentation(io.BytesIO(make_pptx()))
    title = presentation.slides[0].shapes.title
    assert title is not None
    title.text = text
    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert "# ![x]\\(data:image/png;base64,abc)" in markdown


def test_powerpoint_pictures_stay_pictures(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    for alt in ("The <b> plan", "Not in the file"):
        shape = slide.shapes.add_picture(io.BytesIO(make_png(1)), Inches(0), Inches(0))
        next(shape._element.iter("{*}cNvPr")).set("descr", alt)
    next(shape._element.iter("{*}blip")).attrib.clear()

    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert f"![The \\<b> plan]({PREFIX}/image-1.png)" in markdown
    assert "![Not in the file](" in markdown


@pytest.mark.parametrize(
    "lines",
    [
        ["![a](http://example.com/x.png)"],
        ["![img](photo.jpg)"],
        ["![img](data:image/png;base64,aGVsbG8=)"],
        ["` b", "`<img src=x>`"],
        ["[a]: http://example.com/x.png", "", "![a]"],
        ["- [a]: http://example.com/x.png", "", "![a]"],
    ],
)
def test_the_lines_of_a_slide_or_a_pdf_do_not_become_an_element(
    tmp_path: Path, lines: list[str]
) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    box = slide.shapes.add_textbox(Inches(0), Inches(0), Inches(5), Inches(5))
    box.text_frame.text = "\n".join(lines)
    slides = presentation_bytes(presentation)
    for data, suffix in ((slides, ".pptx"), (make_pdf("\n".join(lines)), ".pdf")):
        markdown, _ = _convert(data, suffix, tmp_path)
        text = markdown.replace("<!-- Slide number: 1 -->", "")
        assert "example.com" in text or "img" in text
        assert live_elements(text) == set()


def test_code_on_a_slide_gets_no_escape(tmp_path: Path) -> None:
    text = "Use `List<T>` for lists\nand `Map<K,V>`\ndef f(a) -> dict[str, int]:"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    box = slide.shapes.add_textbox(Inches(0), Inches(0), Inches(5), Inches(5))
    box.text_frame.text = text
    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert markdown.endswith(text)


def test_a_line_break_keeps_two_texts_apart(tmp_path: Path) -> None:
    markdown, _ = _convert(make_pdf("[1]\n(see page 2)"), ".pdf", tmp_path)
    assert markdown == "[1]\n(see page 2)"


def test_inline_code_in_a_table_of_a_slide_ends_in_its_cell(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    size = Inches(1)
    table = slide.shapes.add_table(1, 2, size, size, size, size).table
    table.cell(0, 0).text = "`<img src=x>"
    table.cell(0, 1).text = "`"
    markdown, _ = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert "`\\<img src=x>" in markdown


LABEL_ID = "f42aa342-8706-4288-bd11-ebb85995028c"
OLD_ID = "05e00237-919f-4fc7-9a8c-91282f710a99"
LABEL_PROPERTIES = {
    f"MSIP_Label_{LABEL_ID}_Enabled": "True",
    f"MSIP_Label_{LABEL_ID}_Name": "Confidential",
    f"MSIP_Label_{OLD_ID}_Enabled": "false",
    f"MSIP_Label_{OLD_ID}_Name": "Public",
    "Department": "IT",
}
PDF_FINDING = "Headings, lists and images of a PDF are not kept. Compare all pages."
WHITE = "1 1 1 rg"
AREA = "ET {} 60 700 200 40 re f BT /F1 12 Tf 72 720 Td"


@pytest.mark.parametrize(
    "change",
    [
        WHITE,
        "1 g",
        "0 0 0 0 k",
        f"{AREA.format('0.97 0.97 0.97 rg')} {WHITE}",
        "/F1 1 Tf",
        "0 1 -1 0 300 300 Tm /F1 1 Tf",
        "900 0 Td",
        "0 -900 Td",
    ],
)
def test_text_of_a_pdf_that_nobody_sees_is_reported(tmp_path: Path, change: str) -> None:
    pages = [f"shown) Tj {change} (se) Tj (cret one", "shown"]
    _, findings = _convert(make_pdf(*pages), ".pdf", tmp_path)
    text = "white, very small or outside the page: 1, for example `secret one`."
    assert [finding for finding in findings if "cannot see" in finding] == [
        "Text that a reader of the original cannot see well, because it is "
        f"{text} It is normal text in source.md.",
    ]


@pytest.mark.parametrize(
    "change",
    [
        f"{AREA.format('0 0 0.4 rg')} {WHITE}",
        f"/Spot cs {AREA.format('1 scn')} {WHITE}",
        "/Spot cs 1 scn",
        "/Inks cs 1 scn",
        f"ET /Blend sh BT /F1 12 Tf 72 720 Td {WHITE}",
        "0 1 -1 0 300 300 Tm",
        "0.5 g",
        f"{WHITE} ( ) Tj 0 g",
    ],
)
def test_text_of_a_pdf_that_a_reader_sees_is_not_reported(tmp_path: Path, change: str) -> None:
    _, findings = _convert(make_pdf(f"a) Tj {change} (fill"), ".pdf", tmp_path)
    assert not any("cannot see" in finding for finding in findings)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_text_outside_the_shown_part_of_a_pdf_page_is_reported(
    tmp_path: Path, rotation: int
) -> None:
    entries = f"/CropBox [0 0 300 400] /Rotate {rotation}"
    data = make_pdf("cut away) Tj 0 -500 Td (shown", page_entries=entries)
    _, findings = _convert(data, ".pdf", tmp_path)
    unseen = [finding for finding in findings if "cannot see" in finding]
    assert ["1, for example `cut away`" in finding for finding in unseen] == [True]


@pytest.mark.parametrize("text", ["Size 10*20 and width*height", "a <sub>x1</sub> b2", "~~old~~"])
def test_marks_in_a_pdf_or_a_slide_do_not_make_a_word_missing(tmp_path: Path, text: str) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    _text_box(slide, text)
    for data, suffix in ((make_pdf(text), ".pdf"), (presentation_bytes(presentation), ".pptx")):
        _, findings = _convert(data, suffix, tmp_path)
        assert not any("Words or numbers" in finding for finding in findings)


def test_an_invisible_message_on_a_slide_is_reported(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    _text_box(slide, "Hello" + "\u200b\u200c" * 4)
    _, findings = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert any(finding.startswith("Invisible characters are removed: 8.") for finding in findings)


def test_lost_words_of_a_pdf_are_reported(tmp_path: Path) -> None:
    turned = "text) Tj 0 1 -1 0 300 300 Tm (sideways 1.5"
    markdown, findings = _convert(make_pdf(turned, "text"), ".pdf", tmp_path)
    assert "sideways" not in markdown
    lost = "Words or numbers that are not in the Markdown file: 2, for example `sideways`, `1.5`"
    assert findings == [PDF_FINDING, lost]


def test_a_pdf_that_cannot_be_compared_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(data: bytes) -> None:
        raise pypdfium2.PdfiumError("no")

    monkeypatch.setattr(pypdfium2, "PdfDocument", fail)
    _, findings = _convert(make_pdf("text"), ".pdf", tmp_path)
    assert findings == [PDF_FINDING, "The words of this PDF cannot be compared with source.md"]


def test_the_sensitivity_label_of_a_pdf_is_reported(tmp_path: Path) -> None:
    _, findings = _convert(make_pdf("text", properties=LABEL_PROPERTIES), ".pdf", tmp_path)
    assert findings == [
        "Sensitivity label of the file: `Confidential`. source.md does not have it.",
        PDF_FINDING,
    ]


def test_pdf(tmp_path: Path) -> None:
    markdown, findings = _convert(make_pdf("First page", "", "Third page"), ".pdf", tmp_path)
    assert markdown.split() == ["First", "page", "Third", "page"]
    assert findings == [
        "Headings, lists and images of a PDF are not kept. Compare all pages.",
        "Pages without text, probably scans: 2",
    ]


@pytest.mark.parametrize(
    ("data", "suffix", "message"),
    [
        (make_pdf(""), ".pdf", "scan"),
        (b"just text", ".pdf", "Cannot convert"),
        (b"just text", ".docx", "password"),
        (make_archive({"readme.txt": "no document"}), ".docx", "no Word document"),
        (make_pptx(), ".docx", "no Word document"),
        (make_docx(paragraph("Hello")), ".pptx", "Cannot convert"),
        (make_docx("<w:p>"), ".docx", "Cannot convert"),
        (make_docx(paragraph("")), ".docx", "no text"),
        (_damaged_pptx(), ".pptx", "Cannot convert"),
    ],
)
def test_unreadable_files_fail(tmp_path: Path, data: bytes, suffix: str, message: str) -> None:
    with pytest.raises(ExportError, match=message):
        _convert(data, suffix, tmp_path)


def test_a_file_that_unpacks_to_too_much_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 1000)
    with pytest.raises(ExportError, match="unpacks to more than"):
        _convert(make_docx(paragraph("a" * 2000)), ".docx", tmp_path)


def test_missing_extra(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "markitdown", None)
    with pytest.raises(ConfigurationError, match=r"docvendor\[office\]"):
        OfficeFileSource(tmp_path / "guide.docx").validate(ENTRY)


def test_converter_that_cannot_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "guide.docx"
    path.write_bytes(make_docx(paragraph("Hello")))
    source = OfficeFileSource(path)
    for name in ("office_converter", "pdf_checks"):
        monkeypatch.delitem(sys.modules, f"docvendor.adapters.sources.local.{name}")
    monkeypatch.setitem(sys.modules, "pdfplumber", None)
    with pytest.raises(ConfigurationError, match=r"pdfplumber.*docvendor\[office\]"):
        source.export(ENTRY, source.fetch_remote(ENTRY), tmp_path, PREFIX)


def _custom_properties(properties: dict[str, str]) -> str:
    items = "".join(
        f'<property name="{name}"><vt:lpwstr>{value}</vt:lpwstr></property>'
        for name, value in properties.items()
    )
    schema = "http://schemas.openxmlformats.org/officeDocument/2006"
    return (
        f'<Properties xmlns="{schema}/custom-properties" xmlns:vt="{schema}/docPropsVTypes">'
        f"{items}</Properties>"
    )


def _label_info(label_id: str, *, enabled: str = "1", removed: str = "0") -> str:
    return (
        '<clbl:labelList xmlns:clbl="http://schemas.microsoft.com/office/2020/mipLabelMetadata">'
        f'<clbl:label id="{{{label_id.upper()}}}" enabled="{enabled}" removed="{removed}"/>'
        "</clbl:labelList>"
    )


NAMED = _custom_properties(LABEL_PROPERTIES)


def _label_findings(folder: Path, suffix: str, parts: dict[str, str]) -> list[str]:
    data = make_docx(paragraph("Text")) if suffix == ".docx" else make_pptx()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = {name: archive.read(name) for name in archive.namelist()}
    _, findings = _convert(make_archive({**content, **parts}), suffix, folder)
    return [text for text in findings if "ensitivity label" in text]


@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
@pytest.mark.parametrize("part", ["docProps/custom.xml", "docMetadata/LabelInfo.xml"])
def test_a_damaged_label_does_not_stop_the_conversion(
    tmp_path: Path, suffix: str, part: str
) -> None:
    (finding,) = _label_findings(tmp_path, suffix, {part: "<a><b></a>"})
    assert "cannot be read" in finding


@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
@pytest.mark.parametrize(
    ("parts", "label"),
    [
        ({"docProps/custom.xml": NAMED}, "`Confidential`"),
        # LabelInfo.xml is newer. It has no names, and custom.xml can still have the name.
        (
            {"docMetadata/LabelInfo.xml": _label_info(LABEL_ID), "docProps/custom.xml": NAMED},
            "`Confidential`",
        ),
        (
            {"docMetadata/LabelInfo.xml": _label_info(LABEL_ID)},
            f"`{LABEL_ID}` (the file has no name for it)",
        ),
        (
            {
                "docMetadata/LabelInfo.xml": _label_info(LABEL_ID, enabled="0", removed="1"),
                "docProps/custom.xml": NAMED,
            },
            None,
        ),
        (
            {"docMetadata/LabelInfo.xml": _label_info(LABEL_ID, enabled="true", removed="false")},
            f"`{LABEL_ID}` (the file has no name for it)",
        ),
        ({"docMetadata/LabelInfo.xml": _label_info(LABEL_ID, removed="true")}, None),
        ({"docProps/custom.xml": _custom_properties({"Department": "IT"})}, None),
        ({}, None),
    ],
)
def test_sensitivity_label_is_reported(
    tmp_path: Path, suffix: str, parts: dict[str, str], label: str | None
) -> None:
    found = _label_findings(tmp_path, suffix, parts)
    expected = f"Sensitivity label of the file: {label}. source.md does not have it."
    assert found == ([] if label is None else [expected])


LEAVES_THE_CODE = "a` <img src=x> `b"


def _label_properties(name: str) -> str:
    return _custom_properties(
        {f"MSIP_Label_{LABEL_ID}_Enabled": "true", f"MSIP_Label_{LABEL_ID}_Name": name}
    )


def test_text_of_a_word_file_stays_code_in_the_report(tmp_path: Path) -> None:
    text = html.escape(LEAVES_THE_CODE)
    data = make_docx(
        paragraph("Normal text of the document")
        + paragraph(text, '<w:color w:val="FFFFFF"/>')
        + paragraph(text, '<w:color w:val="FF0000"/>'),
        {
            "docProps/custom.xml": _label_properties(text),
            "word/header1.xml": word_xml("hdr", paragraph(text)),
        },
    )
    _, findings = _convert(data, ".docx", tmp_path)
    assert sum("img src" in finding for finding in findings) == 4
    assert live_elements("\n".join(findings)) == set()


def test_text_of_a_slide_stays_code_in_the_report(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    _font(_text_box(slide, LEAVES_THE_CODE)).size = Pt(1)
    _, findings = _convert(presentation_bytes(presentation), ".pptx", tmp_path)
    assert sum("img src" in finding for finding in findings) == 1
    assert live_elements("\n".join(findings)) == set()
