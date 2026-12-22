"""Tests for the conversion of Word, PowerPoint and PDF files."""

import hashlib
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

import pytest
from pptx import Presentation
from pptx.util import Inches

from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.office import OfficeFileSource
from docvendor.adapters.sources.local.office_converter import convert_office_file
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import DocumentEntry, SourceKind
from tests.office_files import (
    make_archive,
    make_docx,
    make_pdf,
    make_png,
    make_pptx,
    paragraph,
    picture,
    relationships,
)

PREFIX = PurePosixPath("attachments/deck")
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
    [("Résumé (v2).PDF", "resume-v2-pdf"), ("指南.docx", "docx"), (f"{'a' * 200}.pdf", "a" * 80)],
)
def test_document_id_is_a_safe_folder_name(tmp_path: Path, name: str, document_id: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"content")
    assert OfficeFileSource(path).fetch_remote(ENTRY).document_id == document_id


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
        "Charts: 1. Each one is a table in source.md, or `[unsupported chart]`. Text after a "
        "chart can be part of its last table row.",
        "Merged table cells: 1. Only the first cell has the value.",
        "Hidden slides are included: 2",
        "Bullet points and their levels are plain lines in source.md.",
        "Speaker notes are included, below the heading `Notes:`",
    ]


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
    buffer = io.BytesIO()
    presentation.save(buffer)
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr("ppt/comments/comment1.xml", "<a/>")
        archive.writestr("ppt/diagrams/data1.xml", "<a/>")

    markdown, findings = _convert(buffer.getvalue(), ".pptx", tmp_path)
    assert "Internal use" not in markdown
    assert "Run \\<tool> for 106" in markdown
    assert "\n<!-- Slide number: 1 -->" in f"\n{markdown}"
    assert findings == [
        "Not converted: diagrams (1)",
        "Table cells with `|`: 1. The next values are in a wrong column.",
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
    buffer = io.BytesIO()
    presentation.save(buffer)
    markdown, _ = _convert(buffer.getvalue(), ".pptx", tmp_path)
    assert "# ![x]\\(data:image/png;base64,abc)" in markdown


def test_powerpoint_pictures_stay_pictures(tmp_path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # empty
    for alt in ("The <b> plan", "Not in the file"):
        shape = slide.shapes.add_picture(io.BytesIO(make_png(1)), Inches(0), Inches(0))
        next(shape._element.iter("{*}cNvPr")).set("descr", alt)
    next(shape._element.iter("{*}blip")).attrib.clear()
    buffer = io.BytesIO()
    presentation.save(buffer)

    markdown, _ = _convert(buffer.getvalue(), ".pptx", tmp_path)
    assert f"![The \\<b> plan]({PREFIX}/image-1.png)" in markdown
    assert "![Not in the file](" in markdown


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
    monkeypatch.delitem(sys.modules, "docvendor.adapters.sources.local.office_converter")
    monkeypatch.setitem(sys.modules, "pdfplumber", None)
    with pytest.raises(ConfigurationError, match=r"pdfplumber.*docvendor\[office\]"):
        source.export(ENTRY, source.fetch_remote(ENTRY), tmp_path, PREFIX)
