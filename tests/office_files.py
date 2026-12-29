"""Builds small Word, PowerPoint, Excel and PDF files for the tests."""

import io
import re
import struct
import zipfile
import zlib
from collections.abc import Mapping

from markdown_it import MarkdownIt
from markdown_it.token import Token
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.presentation import Presentation as PptxPresentation
from pptx.util import Inches

from docvendor.adapters.processors import normalize_agent_markdown
from docvendor.domain.models import without_tag_characters

_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006"
_NAMESPACES = " ".join(
    f'xmlns:{prefix}="{uri}"'
    for prefix, uri in {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "r": f"{_OFFICE}/relationships",
        "m": f"{_OFFICE}/math",
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "wp": f"{_DRAWING}/wordprocessingDrawing",
        "a": f"{_DRAWING}/main",
        "pic": f"{_DRAWING}/picture",
        "v": "urn:schemas-microsoft-com:vml",
    }.items()
)
_SHEET_NAMESPACES = (
    'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    f'xmlns:r="{_OFFICE}/relationships" xmlns:a="{_DRAWING}/main" '
    f'xmlns:xdr="{_DRAWING}/spreadsheetDrawing" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)
_CONTENT_TYPES = f"""<Types xmlns="{_PACKAGE}/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="png" ContentType="image/png"/>
<Default Extension="emf" ContentType="image/x-emf"/>
</Types>"""


def make_png(red: int) -> bytes:
    """One pixel. Another value for `red` gives another image."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + checksum

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixel = zlib.compress(bytes([0, red, 0, 0]))
    chunks = chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + chunks


def word_xml(root: str, content: str) -> str:
    """A Word part, for example a header with the root element `hdr`."""
    return f"<w:{root} {_NAMESPACES}>{content}</w:{root}>"


def excel_xml(root: str, content: str) -> str:
    """An Excel part, for example the styles with the root element `styleSheet`."""
    return f"<{root} {_SHEET_NAMESPACES}>{content}</{root}>"


def relationships(targets: Mapping[str, str]) -> str:
    """The relationships `{id: target}`. The last part of the id is its type: `image`, ..."""
    items = "".join(
        f'<Relationship Id="{key}" Type="{_OFFICE}/relationships/{key.rpartition("-")[2]}" '
        f'Target="{target}"{' TargetMode="External"' if ":" in target else ""}/>'
        for key, target in targets.items()
    )
    return f'<Relationships xmlns="{_PACKAGE}/relationships">{items}</Relationships>'


def make_archive(parts: Mapping[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def rendered_tokens(markdown: str) -> list[Token]:
    """The parts of the saved document, as a reader gets them."""
    parser = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    return parser.parse(normalize_agent_markdown(without_tag_characters(markdown))[0])


def rendered_elements(markdown: str) -> set[str]:
    """What a reader of the saved document gets besides text, such as `image`."""
    tokens = rendered_tokens(markdown)
    kinds = {child.type for token in tokens for child in token.children or ()} - {"text"}
    return kinds | {token.type for token in tokens} & {"html_block"}


def live_elements(markdown: str) -> set[str]:
    """The elements that text of an Office or PDF file must never become."""
    return rendered_elements(markdown) & {"image", "link_open", "html_inline", "html_block"}


def presentation_bytes(presentation: PptxPresentation) -> bytes:
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def make_docx(body_xml: str, extra_parts: Mapping[str, str | bytes] | None = None) -> bytes:
    return make_archive(
        {
            "[Content_Types].xml": _CONTENT_TYPES,
            "_rels/.rels": relationships({"officeDocument": "word/document.xml"}),
            "word/document.xml": word_xml("document", f"<w:body>{body_xml}</w:body>"),
            **(extra_parts or {}),
        }
    )


def paragraph(text: str, run_properties: str = "") -> str:
    properties = f"<w:rPr>{run_properties}</w:rPr>" if run_properties else ""
    return f'<w:p><w:r>{properties}<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def styled(style: str, text: str, properties: str = "") -> str:
    found = f'<w:pPr><w:pStyle w:val="{style}"/>{properties}</w:pPr>'
    return paragraph(text).replace("<w:p>", f"<w:p>{found}")


def picture(attribute: str, alt: str = "Flow") -> str:
    return (
        f'<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="Picture 1" descr="{alt}"/>'
        f"<a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip {attribute}/></pic:blipFill>"
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


def make_pptx() -> bytes:
    """Two slides: a table, a chart, notes and two images with one name. The second is hidden."""
    presentation = Presentation()
    layout = presentation.slide_layouts[5]  # a title only
    first = presentation.slides.add_slide(layout)
    assert first.shapes.title is not None
    first.shapes.title.text = "Release\vplan"
    table = first.shapes.add_table(3, 2, Inches(0), Inches(2), Inches(4), Inches(1)).table
    for row, texts in enumerate((("Role", "Right"), ("Admin", "read"), ("", "write"))):
        for column, text in enumerate(texts):
            table.cell(row, column).text = text
    table.cell(1, 0).merge(table.cell(2, 0))
    data = ChartData()
    data.categories = ["Q1", "Q2"]
    data.add_series("Releases", (3, 5))
    first.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0), Inches(3), Inches(4), Inches(2), data
    )
    notes = first.notes_slide.notes_text_frame
    assert notes is not None
    notes.text = "Say this aloud"

    second = presentation.slides.add_slide(layout)
    second._element.set("show", "0")
    for red in (10, 20, 10):
        picture_shape = second.shapes.add_picture(io.BytesIO(make_png(red)), Inches(0), Inches(0))
        picture_shape.name = "Picture 1"
    return presentation_bytes(presentation)


def sheet_xml(
    cells: Mapping[str, str | float], *, rows: Mapping[int, str] | None = None, more: str = ""
) -> str:
    """The cells `{"A1": value}`. A text that starts with `<c ` is the XML of the whole cell.

    `rows` has the attributes of a row, and `more` the XML after the cells, such as merged cells.
    """
    lines: dict[int, str] = {}
    for reference, value in cells.items():
        if not isinstance(value, str):
            cell = f'<c r="{reference}"><v>{value}</v></c>'
        elif value.startswith("<c "):
            cell = value
        else:
            cell = f'<c r="{reference}" t="inlineStr"><is><t>{value}</t></is></c>'
        number = int(re.sub(r"\D", "", reference))
        lines[number] = lines.get(number, "") + cell
    content = "".join(
        f'<row r="{number}" {(rows or {}).get(number, "")}>{line}</row>'
        for number, line in lines.items()
    )
    return excel_xml("worksheet", f"<sheetData>{content}</sheetData>{more}")


def make_xlsx(
    sheets: Mapping[str, str],
    *,
    states: Mapping[str, str] | None = None,
    properties: str = "",
    parts: Mapping[str, str | bytes] | None = None,
) -> bytes:
    """The sheets `{name: sheet_xml(...)}`. Sheet 1 is the part `xl/worksheets/sheet1.xml`."""
    items = "".join(
        f'<sheet name="{name}" sheetId="{index}" r:id="{index}-worksheet" '
        f'state="{(states or {}).get(name, "visible")}"/>'
        for index, name in enumerate(sheets, start=1)
    )
    links = {f"{index}-worksheet": f"worksheets/sheet{index}.xml" for index in range(1, 9)}
    names = {name.lower() for name in parts or {}}
    links |= {
        f"a-{kind}": f"{kind}.xml"
        for kind in ("sharedStrings", "styles")
        if f"xl/{kind}.xml".lower() in names
    }
    return make_archive(
        {
            "[Content_Types].xml": _CONTENT_TYPES,
            "_rels/.rels": relationships({"a-officeDocument": "xl/workbook.xml"}),
            "xl/_rels/workbook.xml.rels": relationships(links),
            "xl/workbook.xml": excel_xml("workbook", f"{properties}<sheets>{items}</sheets>"),
            **{
                f"xl/worksheets/sheet{index}.xml": content
                for index, content in enumerate(sheets.values(), start=1)
            },
            **(parts or {}),
        }
    )


_SPOT_COLOUR = (  # here, 1 is full ink, not white
    "[/Separation /Black /DeviceGray << /FunctionType 2 /Domain [0 1] /C0 [1] /C1 [0] /N 1 >>]"
)
_RESOURCES = (
    f"<< /Font << /F1 3 0 R >> /ColorSpace << /Spot {_SPOT_COLOUR} "
    f"/Inks {_SPOT_COLOUR.replace('/Separation /Black', '/DeviceN [/Black]')} >> "
    "/Shading << /Blend << /ShadingType 2 /ColorSpace /DeviceRGB /Coords [0 0 612 0] "
    "/Extend [true true] /Function << /FunctionType 2 /Domain [0 1] /C0 [0 0 1] /C1 [0 0 0.5] "
    "/N 1 >> >> >> >>"
)


def make_pdf(
    *pages: str, properties: Mapping[str, str] | None = None, page_entries: str = ""
) -> bytes:
    """One page for each text. An empty text gives a page without text, like a scan.

    A text such as `a) Tj 1 1 1 rg (b` has an instruction between two texts: here, white follows.
    """
    count = len(pages)
    kids = " ".join(f"{4 + 2 * index} 0 R" for index in range(count))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for index, text in enumerate(pages):
        lines = " 0 -14 Td ".join(f"({line}) Tj" for line in text.split("\n"))
        stream = f"BT /F1 12 Tf 72 720 Td {lines} ET" if text else ""
        objects += [
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] {page_entries} "
            f"/Resources {_RESOURCES} /Contents {5 + 2 * index} 0 R >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        ]
    items = " ".join(f"/{name} ({value})" for name, value in (properties or {}).items())
    objects.append(f"<< {items} >>")
    body = b"%PDF-1.4\n"
    offsets = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n".encode()
    size = len(objects) + 1
    table = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    root = f"/Root 1 0 R /Info {size - 1} 0 R"
    trailer = f"trailer\n<< /Size {size} {root} >>\nstartxref\n{len(body)}\n%%EOF\n"
    return body + f"xref\n0 {size}\n0000000000 65535 f \n{table}{trailer}".encode()
