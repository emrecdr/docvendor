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
    assert result.endswith(
        "Words that are not in the Markdown file: 2, for example `osaka`, `tokyo`"
    )


def _style(name: str, content: str = "", *, based_on: str = "", kind: str = "paragraph") -> str:
    """The id of a style is its name without spaces."""
    base = f'<w:basedOn w:val="{based_on}"/>' if based_on else ""
    return (
        f'<w:style w:type="{kind}" w:styleId="{name.replace(" ", "")}"><w:name w:val="{name}"/>'
        f"{base}{content}</w:style>"
    )


def _styled(style: str, text: str, properties: str = "") -> str:
    found = f'<w:pPr><w:pStyle w:val="{style}"/>{properties}</w:pPr>'
    return paragraph(text).replace("<w:p>", f"<w:p>{found}")


def test_headings_of_a_company_template_are_kept(tmp_path: Path) -> None:
    styles = (
        _style("heading 2")
        + _style("Title")
        + _style("Corp Heading", based_on="heading2")
        + _style("Corp Chapter", '<w:pPr><w:outlineLvl w:val="2"/></w:pPr>')
        + _style("TOC Heading", '<w:pPr><w:outlineLvl w:val="9"/></w:pPr>', based_on="heading2")
        + _style("Loop", based_on="Loop")
    )
    names = ("Title", "CorpHeading", "CorpChapter", "TOCHeading", "Loop", "Unknown")
    body = "".join(_styled(name, f"{name} text") for name in names)
    body += _styled("Title", "").replace("<w:t ", "<w:br/><w:t ")
    table = _table(_row("A"), _row(_cell(_styled("CorpHeading", "in a cell"))))
    result = _convert(tmp_path, body + table, {"word/styles.xml": word_xml("styles", styles)})
    assert [line for line in result.split("\n") if line] == [
        "# Title text",
        "## CorpHeading text",
        "### CorpChapter text",
        "TOCHeading text",
        "Loop text",
        "Unknown text",
        "| A |",
        "| --- |",
        "| in a cell |",
        "== report ==",
    ]


def test_text_that_a_style_hides_is_removed(tmp_path: Path) -> None:
    vanish = "<w:rPr><w:vanish/></w:rPr>"
    styles = _style("Guidance", vanish) + _style("Secret", vanish, kind="character")
    body = (
        _styled("Guidance", "one")
        + paragraph("two", '<w:rStyle w:val="Secret"/>')
        + paragraph("three", '<w:rStyle w:val="Secret"/><w:vanish w:val="0"/>')
    )
    result = _convert(tmp_path, body, {"word/styles.xml": word_xml("styles", styles)})
    assert result == "three\n== report ==\nHidden text is removed, passages: 2"


def test_footnotes_are_repaired_too(tmp_path: Path) -> None:
    note = paragraph("draft", HIDDEN) + paragraph("Run &lt;tool&gt;")
    note += "<w:p><w:del><w:r><w:t>old</w:t></w:r></w:del></w:p>"
    ruby = "<w:p><w:ruby><w:rubyBase><w:r><w:t>Tokyo</w:t></w:r></w:rubyBase></w:ruby></w:p>"
    raised = '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
    body = paragraph("Text 10 m").replace(
        "</w:p>",
        f'<w:r>{raised}<w:t>2</w:t></w:r><w:r>{raised}<w:footnoteReference w:id="2"/></w:r></w:p>',
    )
    body += paragraph("gone", HIDDEN).replace("</w:t>", '</w:t><w:footnoteReference w:id="3"/>')
    result = _convert(
        tmp_path,
        body,
        {
            "word/_rels/document.xml.rels": relationships({"one-footnotes": "footnotes.xml"}),
            "word/footnotes.xml": word_xml(
                "footnotes",
                f'<w:footnote w:id="1" w:type="separator">{paragraph("Notes")}</w:footnote>'
                f'<w:footnote w:id="2">{note}{ruby}</w:footnote>'
                f'<w:footnote w:id="3">{paragraph("internal")}</w:footnote>',
            ),
        },
    )
    markdown, report = result.split("== report ==\n")
    assert "Text 10 m<sup>2</sup>[[1]](#footnote-2)" in markdown
    assert "Run \\<tool>" in markdown
    assert "draft" not in markdown
    assert "old" not in markdown
    assert report.split("\n") == [
        CHANGES.format(0, 1),
        "Hidden text is removed, passages: 2",
        "Words that are not in the Markdown file: 1, for example `tokyo`",
    ]


@pytest.mark.parametrize(
    ("text", "properties", "expected"),
    [
        ("Run &lt;tool&gt; if a &lt; b", "", "Run \\<tool> if a < b"),
        ("C:\\&lt;name&gt; and `run &lt;tool&gt;`", "", "C:\\\\\\<name> and `run <tool>`"),
        ("# Install", "", "\\# Install"),
        ("6", '<w:vertAlign w:val="superscript"/>', "<sup>6</sup>"),
        ("2", '<w:vertAlign w:val="subscript"/>', "<sub>2</sub>"),
        (
            "Use ![x](data:image/png;base64,abc) here",
            "",
            "Use ![x]\\(data:image/png;base64,abc) here",
        ),
    ],
)
def test_text_keeps_its_meaning(tmp_path: Path, text: str, properties: str, expected: str) -> None:
    assert _convert(tmp_path, paragraph(text, properties)) == f"{expected}\n== report =="


def test_a_bar_does_not_split_a_table_cell(tmp_path: Path) -> None:
    norm = '<m:d><m:dPr><m:begChr m:val="|"/><m:endChr m:val="|"/></m:dPr>'
    norm += "<m:e><m:r><m:t>a|b</m:t></m:r></m:e></m:d>"
    link = '<w:p><w:hyperlink r:id="one-hyperlink"><w:r><w:t>site</w:t></w:r></w:hyperlink></w:p>'
    cells = [f"<w:p><m:oMath>{norm}</m:oMath></w:p>", picture('r:embed="one-image"', "a|b"), link]
    result = _convert(
        tmp_path,
        _table(_row("A", "B", "C"), _row(*(_cell(cell) for cell in cells))),
        {
            "word/_rels/document.xml.rels": relationships(
                {"one-image": "media/a.png", "one-hyperlink": "https://example.com/?q=a|b"}
            ),
            "word/media/a.png": b"image",
        },
    )
    row = result.split("\n")[2]
    assert row.count("|") - row.count("\\|") == len(cells) + 1
    assert r"\left\vert a\vert b\right\vert" in row
    assert r"![a\|b](attachments/guide/image-1.png)" in row
    assert "[site](https://example.com/?q=a%7Cb)" in row


def test_text_of_a_shape_without_a_text_fallback_is_kept(tmp_path: Path) -> None:
    box = f"<w:txbxContent>{paragraph('Boxed text')}</w:txbxContent>"
    shape = "<w:r><mc:AlternateContent><mc:Choice><w:drawing>{}</w:drawing></mc:Choice>"
    shape = shape.format(box) + "<mc:Fallback/></mc:AlternateContent></w:r>"
    result = _convert(tmp_path, paragraph("Text").replace("</w:p>", f"{shape}</w:p>"))
    assert result.split("\n") == ["Text", "", "Boxed text", "== report =="]


def test_imported_documents_and_all_media_are_reported(tmp_path: Path) -> None:
    result = _convert(
        tmp_path,
        paragraph("Text") + '<w:altChunk r:id="one-aFChunk"/>',
        {"word/media/clip.MP4": b"film", "word/media/clip.webm": b"film"},
    )
    assert "Not converted: audio or video files (2), imported documents (1)" in result


NUMBERING = "".join(
    f'<w:abstractNum w:abstractNumId="{key}"><w:lvl w:ilvl="0"><w:start w:val="{start}"/>'
    f'<w:numFmt w:val="{kind}"/><w:lvlText w:val="{text}"/><w:pStyle w:val="{style}"/></w:lvl>'
    f'</w:abstractNum><w:num w:numId="{key}"><w:abstractNumId w:val="{key}"/></w:num>'
    for key, start, kind, text, style in (
        (1, 1, "decimal", "%1.", "Numbered"),
        (2, 1, "bullet", "-", ""),
        (3, 1, "decimal", "%1.%2", ""),
        (5, 1, "lowerLetter", "%1)", ""),
        (6, 5, "decimal", "%1.", ""),
        (8, 1, "decimal", "", ""),
    )
)
NUMBERING += (
    '<w:abstractNum w:abstractNumId="7"><w:numStyleLink w:val="Steps"/></w:abstractNum>'
    '<w:num w:numId="7"><w:abstractNumId w:val="7"/></w:num>'
    '<w:num w:numId="9"><w:abstractNumId w:val="1"/>'
    '<w:lvlOverride w:ilvl="1"><w:startOverride w:val="3"/></w:lvlOverride></w:num>'
    '<w:num w:numId="4"><w:abstractNumId w:val="1"/>'
    '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'
)
IMAGE = "<w:p><w:r><w:drawing/></w:r></w:p>"


def _item(text: str, number: int, style: str = "Normal") -> str:
    found = f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{number}"/></w:numPr>'
    return _styled(style, text, found)


@pytest.mark.parametrize(
    ("body", "count", "example"),
    [
        (_item("Scope", 1, "heading1") + _styled("Numbered", "Roles"), 2, "Scope"),
        (_item("one", 1) + paragraph("between") + _item("two", 1), 1, "two"),
        (_item("one", 1) + _item("two", 1) + paragraph("after"), 0, ""),
        (_item("one", 1) + paragraph("between") + _item("new list", 4), 0, ""),
        (_item("one", 2) + paragraph("between") + _item("two", 2), 0, ""),
        (_item("one", 0) + _item("Scope", 0, "heading1"), 0, ""),
        (_item("The clause", 3), 1, "The clause"),
        (_item("one", 1) + IMAGE + _item("two", 1) + _item("three", 1), 2, "two"),
        (_item("one", 1) + _item("next list", 4), 1, "next list"),
        (_item("one", 1) + "<w:p><w:r><w:tab/></w:r></w:p>" + _item("two", 1), 1, "two"),
        (_item("one", 1) + "<w:p/>" + _item("two", 1), 0, ""),
        (_item("restarts below", 9), 0, ""),
        (_item("Word shows no number", 8), 1, "Word shows no number"),
        (_item("letter", 5), 1, "letter"),
        (_item("five", 6), 1, "five"),
        (_item("one", 7) + paragraph("between") + _item("two", 7), 1, "two"),
        (_styled("Unlinked", "no number"), 1, "no number"),
        (_table(_row("No", "Name"), _row(_cell(_item("", 1)), "Ann")), 1, "Ann"),
    ],
)
def test_numbers_that_change_are_reported(
    tmp_path: Path, body: str, count: int, example: str
) -> None:
    number = '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>'
    styles = (
        _style("Normal") + _style("heading 1") + _style("Numbered", number, based_on="heading1")
    )
    styles += _style("Unlinked", number) + _style("Steps", number, kind="numbering")
    parts: dict[str, str | bytes] = {
        "word/styles.xml": word_xml("styles", styles),
        "word/numbering.xml": word_xml("numbering", NUMBERING),
        "word/_rels/document.xml.rels": relationships({"one-numbering": "numbering.xml"}),
    }
    report = _convert(tmp_path, body, parts).partition("== report ==\n")[2]
    expected = (
        f"Automatic numbers that are missing or different in source.md: {count}, for example at "
        f"`{example}`. Check references such as `section 2`."
    )
    assert report == (expected if count else "")
