"""Tests for the Word repair. Each one converts a file and reads the Markdown and the report."""

from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.sources.local.office_converter import convert_office_file
from tests.office_files import make_docx, paragraph, picture, relationships, word_xml

HIDDEN = "<w:vanish/>"


def _convert(folder: Path, body: str, parts: dict[str, str | bytes] | None = None) -> str:
    """Return the Markdown and the report as one text."""
    prefix = PurePosixPath("attachments/guide")
    markdown, findings = convert_office_file(
        make_docx(body, parts), ".docx", folder / prefix, prefix
    )
    return "\n".join([markdown, "== report ==", *(finding.text for finding in findings)])


def _cell(content: str, properties: str = "") -> str:
    return f"<w:tc><w:tcPr>{properties}</w:tcPr>{content}</w:tc>"


def _row(*cells: str, properties: str = "") -> str:
    texts = (cell if cell.startswith("<w:") else _cell(paragraph(cell)) for cell in cells)
    return f"<w:tr><w:trPr>{properties}</w:trPr>{''.join(texts)}</w:tr>"


def _table(*rows: str) -> str:
    return f"<w:tbl>{''.join(rows)}</w:tbl>"


def _wide(text: str) -> str:
    return _cell(paragraph(text), '<w:gridSpan w:val="2"/>')


def _tall(text: str = "") -> str:
    merge = '<w:vMerge w:val="restart"/>' if text else "<w:vMerge/>"
    return _cell(paragraph(text), merge)


CHANGES = "Tracked changes: {} insertion(s), {} deletion(s). source.md has the text with all "
CHANGES += "changes accepted."
MERGED = "Merged table cells: {}. The value is repeated down merged rows. Cells merged across "
MERGED += "columns are followed by empty cells."


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        (
            _table(
                _row("Role", _wide("Rights")),
                _row(_tall("Admin"), "read", "yes"),
                _row(_tall(), "write", "no"),
            ),
            "| Role | Rights |  |\n| --- | --- | --- |\n"
            "| Admin | read | yes |\n| Admin | write | no |\n"
            f"== report ==\n{MERGED.format(2)}",
        ),
        (  # a wide cell ends the merge above it, also in its second column
            _table(
                _row("A", _tall("old")),
                _row(_wide("wide")),
                _row("3", _cell(paragraph("new"), "<w:vMerge/>")),
            ),
            "| A | old |\n| --- | --- |\n| wide |  |\n| 3 | new |\n"
            f"== report ==\n{MERGED.format(1)}",
        ),
        (  # a row that starts in the second column
            _table(_row("A", "B"), _row("b", properties='<w:gridBefore w:val="1"/>')),
            "| A | B |\n| --- | --- |\n|  | b |\n== report ==",
        ),
        (  # a header row with less columns, and text that looks like markup
            _table(_row("A"), _row("2*3*4", "a_b&#xAD;c")),
            "| A |  |\n| --- | --- |\n| 2\\*3\\*4 | a\\_b\u00adc |\n== report ==",
        ),
        (  # a content control around a cell, and a deleted first row
            _table(
                _row("old", "old", properties="<w:del/>"),
                _row("A", "B|C"),
                _row(
                    f"<w:sdt><w:sdtContent>{_tall('x')}</w:sdtContent></w:sdt>",
                    "1",
                ),
                _row(_tall(), "2"),
            ),
            f"| A | B\\|C |\n| --- | --- |\n| x | 1 |\n| x | 2 |\n"
            f"== report ==\n{CHANGES.format(0, 1)}\n{MERGED.format(1)}",
        ),
        (
            _table(
                _row("A", "B"),
                _row("x", _cell(_table(_row("one", _wide("two")), _row("three", "four")))),
            ),
            "| A | B |\n| --- | --- |\n| x | one / two  three / four |\n"
            "== report ==\nTables inside a table cell: 1. Each one is a line of text, "
            "with ` / ` between its cells.",
        ),
    ],
)
def test_tables(tmp_path: Path, table: str, expected: str) -> None:
    assert _convert(tmp_path, table) == expected


def test_a_merged_picture_is_not_repeated(tmp_path: Path) -> None:
    merged = _cell(paragraph("x") + picture('r:link="one-image"'), '<w:vMerge w:val="restart"/>')
    result = _convert(
        tmp_path,
        _table(_row("A", "B"), _row(merged, "1"), _row(_tall(), "2")),
        {
            "word/_rels/document.xml.rels": relationships({"one-image": "file://server/a.png"}),
        },
    )
    assert "| x | 1 |\n| x | 2 |" in result
    assert "Images that are not saved, such as linked ones: 1" in result


def test_hidden_text_is_removed(tmp_path: Path) -> None:
    visible = paragraph("shown", '<w:vanish w:val="0"/>')
    result = _convert(tmp_path, paragraph("draft", HIDDEN) + visible)
    assert result == "shown\n== report ==\nHidden text is removed, passages: 1"


FIELD = '<w:fldSimple w:instr=" SEQ Figure "><w:r><w:t>7</w:t></w:r></w:fldSimple>'
BOLD_SPACE = (
    '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve"> </w:t></w:r><w:r><w:t>7</w:t></w:r>'
)
BOLD_TAB = "<w:r><w:rPr><w:b/></w:rPr><w:tab/></w:r><w:r><w:t>7</w:t></w:r>"
OVAL = f"<w:r><w:pict><v:oval><v:textbox><w:txbxContent>{paragraph('7')}</w:txbxContent>"
OVAL += "</v:textbox></v:oval></w:pict></w:r>"


@pytest.mark.parametrize(
    ("content", "words"),
    [
        (FIELD, ["Figure7"]),
        (BOLD_SPACE, ["Figure", "7"]),
        (BOLD_TAB, ["Figure", "7"]),
        (OVAL, ["Figure", "7"]),
    ],
)
def test_text_that_the_converter_would_drop_is_kept(
    tmp_path: Path, content: str, words: list[str]
) -> None:
    result = _convert(tmp_path, paragraph("Figure").replace("</w:p>", f"{content}</w:p>"))
    assert result.split() == [*words, "==", "report", "=="]


FORMULA = "<m:oMath><m:r><m:t>{}</m:t></m:r></m:oMath>"
BROKEN_FORMULA = "<m:oMath><m:limLow><m:e><m:r><m:t>x</m:t></m:r></m:e></m:limLow></m:oMath>"


@pytest.mark.parametrize(("second", "converted"), [(FORMULA.format("y"), 2), (BROKEN_FORMULA, 0)])
def test_formulas_are_counted(tmp_path: Path, second: str, converted: int) -> None:
    body = f"<w:p>{FORMULA.format('x')}</w:p><w:p>{second}</w:p>"
    result = _convert(tmp_path, paragraph("Costs $5 and $6.") + body)
    assert f"Formulas: 2 in the file, {converted} in source.md" in result


def test_word_findings(tmp_path: Path) -> None:
    inserted = "<w:p><w:ins><w:r><w:t>new</w:t></w:r></w:ins>"
    deleted = "<w:del><w:r><w:delText>old</w:delText></w:r></w:del></w:p>"
    result = _convert(
        tmp_path,
        paragraph("Text") + inserted + deleted,
        {
            "word/header1.xml": word_xml("hdr", paragraph("Restricted")),
            "word/header2.xml": word_xml("hdr", paragraph("Restricted") + paragraph("")),
            "word/footer1.xml": word_xml("ftr", paragraph("3")),
            "word/comments.xml": word_xml("comments", '<w:comment w:id="1"/><w:comment w:id="2"/>'),
            "word/charts/chart1.xml": "<c/>",
            "word/charts/_rels/chart1.xml.rels": relationships(
                {"one-package": "../embeddings/data.xlsx"}
            ),
            "word/diagrams/data1.xml": "<d/>",
            "word/embeddings/data.xlsx": b"the data of the chart",
            "word/embeddings/plan.xlsx": b"a file",
        },
    )
    assert result.split("\n")[2:] == [
        "new",
        "== report ==",
        CHANGES.format(1, 1),
        "Page header or footer text is not in source.md: `Restricted`",
        "Comments: 2. They are not copied.",
        "Not converted: charts (1), diagrams (1), embedded files (1)",
    ]


def test_text_that_the_converter_drops_is_reported(tmp_path: Path) -> None:
    ruby = "<w:p><w:ruby><w:rubyBase><w:r><w:t>Tokyo Osaka</w:t></w:r></w:rubyBase></w:ruby></w:p>"
    result = _convert(tmp_path, paragraph("Text **a|b** snake_case") + ruby)
    assert result.endswith("Words that are not in source.md: 2, for example `osaka`, `tokyo`")
