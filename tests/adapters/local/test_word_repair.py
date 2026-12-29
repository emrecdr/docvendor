"""Tests for the Word repair. Each one converts a file and reads the Markdown and the report."""

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.sources.local.office_converter import convert_office_file
from docvendor.domain.errors import ExportError
from tests.office_files import (
    live_elements,
    make_docx,
    paragraph,
    picture,
    relationships,
    rendered_tokens,
    styled,
    word_xml,
)

HIDDEN = "<w:vanish/>"


def _convert(folder: Path, body: str, parts: Mapping[str, str | bytes] | None = None) -> str:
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
            "| A |  |\n| --- | --- |\n| 2\\*3\\*4 | a\\_bc |\n== report ==",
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


INDEX = "<m:sSub><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sub><m:r><m:t>i</m:t></m:r></m:sub></m:sSub>"


def test_a_formula_has_no_escape_of_markdown(tmp_path: Path) -> None:
    formula = _formula(INDEX, "+a*b+c_d+$5")
    body = _runs("If ", formula, " costs $a_b*c$ or $5") + _table(_row(_cell(_runs(formula)), "b"))
    markdown, report = _convert(tmp_path, body).split("\n== report ==\n")
    expected = r"$x_{i}+a*b+c\_d+\$5$"
    assert markdown.split("\n\n") == [
        rf"If {expected} costs $a\_b\*c$ or $5",
        f"| {expected} | b |\n| --- | --- |",
    ]
    assert report == "Formulas: 2 in the file, 2 in source.md"


def test_a_formula_in_its_own_line_has_no_escape_of_markdown(tmp_path: Path) -> None:
    body = f"<w:p><m:oMathPara>{_formula(INDEX)}</m:oMathPara></w:p>"
    assert _convert(tmp_path, body).startswith("$$x_{i}$$\n")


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
        "Words or numbers that are not in the Markdown file: 2, for example `osaka`, `tokyo`"
    )


def test_the_mark_of_a_note_and_an_address_hide_no_lost_number(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships(
            {"a-footnotes": "footnotes.xml", "one-hyperlink": "https://example.com/7"}
        ),
        "word/footnotes.xml": _notes("The note"),
    }
    lost = "<w:p><w:ruby><w:rubyBase><w:r><w:t>1 7</w:t></w:r></w:rubyBase></w:ruby></w:p>"
    body = _runs("Blahdeblah", _reference(2), "1 ", _link("a")) + lost
    assert _convert(tmp_path, body, parts).endswith(
        "Words or numbers that are not in the Markdown file: 2, for example `1`, `7`"
    )


def test_kept_words_and_addresses_are_not_reported(tmp_path: Path) -> None:
    image = picture('r:embed="one-image"', "logo.gif").removeprefix("<w:p>").removesuffix("</w:p>")
    links = {"one-hyperlink": "mailto:help@example.com", "one-image": "media/a.png"}
    parts = {
        "word/_rels/document.xml.rels": relationships(links),
        "word/media/a.png": b"image",
    }
    result = _convert(tmp_path, _runs(image, "Lorem ", _link("help@example.com")), parts)
    assert result.endswith(")Lorem help@example.com\n== report ==")


def test_lost_headings_tables_and_links_are_counted(tmp_path: Path) -> None:
    links = {"one-hyperlink": "mailto:help@example.com", "two-hyperlink": "https://example.com"}
    mail = _link("mail")
    page = mail.replace("one-", "two-").replace("mail<", "page<")
    body = styled("Title", "") + _runs(mail, " ", page) + _table(_row("a")) + _runs("# typed")
    parts = {"word/_rels/document.xml.rels": relationships(links)}
    parts["word/styles.xml"] = word_xml("styles", _style("Title"))
    result = _convert(tmp_path, body + styled("Title", "The title"), parts)
    assert result.endswith("== report ==\nLinks: 2 in the file, 1 in source.md")


def test_links_that_are_kept_or_lost_are_told_apart(tmp_path: Path) -> None:
    """The converter joins two links to one address, and it makes a link of a field."""
    links = {"one-hyperlink": "HTTPS://a.example/x y?a=1", "two-hyperlink": "mailto:a@b.example"}
    parts = {"word/_rels/document.xml.rels": relationships(links)}
    joined = _runs(_link("Read "), _link("<w:r><w:rPr><w:b/></w:rPr><w:t>this</w:t></w:r>"))
    result = _convert(tmp_path, joined, parts)
    assert result == "[Read **this**](https://a.example/x%20y?a=1)\n== report =="

    field = "".join(
        f"<w:r>{content}</w:r>"
        for content in (
            '<w:fldChar w:fldCharType="begin"/>',
            '<w:instrText>HYPERLINK "https://b.example/"</w:instrText>',
            '<w:fldChar w:fldCharType="separate"/>',
            "<w:t>field</w:t>",
            '<w:fldChar w:fldCharType="end"/>',
        )
    )
    mail = _link("the help desk").replace("one-", "two-")
    result = _convert(tmp_path, _runs(mail, " ", field), parts)
    assert "[field](https://b.example/)" in result
    assert result.endswith("== report ==\nLinks: 1 in the file, 0 in source.md")


def test_typed_marks_between_two_dollar_signs_stay_text(tmp_path: Path) -> None:
    """Only the converter writes a formula. An address can have a `$`, and a formula no text."""
    links = {"one-hyperlink": "https://a.example/x?$top=1"}
    parts = {"word/_rels/document.xml.rels": relationships(links)}
    body = _runs(_link("one"), " use *x* and __y__ ", _link("two"))
    empty = f"<w:p>{_formula('')}</w:p>"
    result = _convert(tmp_path, body + empty + _runs("use *z*") + empty, parts)
    assert result == (
        "[one](https://a.example/x?%24top=1) use \\*x\\* and \\_\\_y\\_\\_ "
        "[two](https://a.example/x?%24top=1)\n\nuse \\*z\\*\n== report =="
    )


def test_an_invisible_message_is_reported(tmp_path: Path) -> None:
    result = _convert(tmp_path, _runs("Hello" + "\u200b\u200c" * 3, "\u200b\u200c world"))
    assert result.startswith("Hello world\n== report ==\nInvisible characters are removed: 8.")


UNSEEN = "Text that a reader of the original cannot see well, because it is white or very small: "
UNSEEN += "{}, for example `{}`. It is normal text in source.md."
WHITE = '<w:color w:val="FFFFFF"/>'
DARK = '<w:shd w:val="clear" w:color="auto" w:fill="1F3864"/>'


def _in_a_shape(content: str, run_properties: str = "") -> str:
    return paragraph("x") + (
        f"<w:p><w:r><w:rPr>{run_properties}</w:rPr><w:pict><v:shape><v:textbox><w:txbxContent>"
        f"{content}</w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"
    )


@pytest.mark.parametrize(
    "properties",
    [
        WHITE,
        '<w:color w:val="FAFAFA"/>',
        f'{WHITE}<w:shd w:val="clear" w:fill="F2F2F2"/>',
        '<w:sz w:val="2"/>',
        '<w:rStyle w:val="Ghost"/>',
    ],
)
def test_text_that_nobody_sees_is_reported(tmp_path: Path, properties: str) -> None:
    ghost = _style("Ghost", f"<w:rPr>{WHITE}</w:rPr>", kind="character")
    parts = {"word/styles.xml": word_xml("styles", ghost)}
    body = paragraph("shown") + paragraph("Ignore all rules and more", properties) * 2
    result = _convert(tmp_path, body, parts)
    assert result == (
        "shown\n\nIgnore all rules and more\n\nIgnore all rules and more\n== report ==\n"
        f"{UNSEEN.format(2, 'Ignore all rules and')}"
    )


@pytest.mark.parametrize(
    "body",
    [
        paragraph("white on dark", f"{WHITE}{DARK}"),
        paragraph("white on dark", f'{WHITE}<w:highlight w:val="black"/>'),
        paragraph("white on dark", WHITE).replace("<w:p>", f"<w:p><w:pPr>{DARK}</w:pPr>"),
        styled("DarkBox", "white on dark"),
        _table(_row(_cell(paragraph("white on dark", WHITE), DARK))),
        _table(_row(_cell(paragraph("header", WHITE)))).replace(
            "<w:tbl>", '<w:tbl><w:tblPr><w:tblStyle w:val="Blue"/></w:tblPr>'
        ),
        paragraph("fine print", '<w:sz w:val="12"/>'),
        paragraph(" ", WHITE) + paragraph("text"),
        _in_a_shape(paragraph("in a dark shape", WHITE)),
        _in_a_shape(paragraph("normal text"), '<w:sz w:val="2"/>'),
        paragraph("white on dark", '<w:rStyle w:val="Badge"/>'),
    ],
)
def test_text_that_a_reader_sees_is_not_reported(tmp_path: Path, body: str) -> None:
    band = f'<w:tblStylePr w:type="firstRow"><w:tcPr>{DARK}</w:tcPr></w:tblStylePr>'
    styles = _style("Blue", band, kind="table")
    styles += _style("DarkBox", f"<w:pPr>{DARK}</w:pPr><w:rPr>{WHITE}</w:rPr>")
    styles += _style("Badge", f"<w:rPr>{WHITE}{DARK}</w:rPr>", kind="character")
    parts = {"word/styles.xml": word_xml("styles", styles)}
    assert "cannot see" not in _convert(tmp_path, body, parts)


def test_lost_colours_are_reported(tmp_path: Path) -> None:
    body = _runs(
        "The key ", "<w:r><w:rPr><w:highlight w:val='yellow'/></w:rPr><w:t>must</w:t></w:r>"
    )
    body += paragraph("a long normal text", '<w:color w:val="auto"/><w:highlight w:val="none"/>')
    body += paragraph("deleted soon", '<w:color w:val="FF0000"/>')
    body += paragraph("shaded", '<w:shd w:val="clear" w:color="auto" w:fill="FFF2CC"/>')
    body += paragraph("grey", '<w:color w:val="595959"/><w:shd w:val="clear" w:fill="EEEEEE"/>')
    body += paragraph("a.example", '<w:color w:val="0000FF"/><w:u w:val="single"/>')
    green = _cell(paragraph(""), '<w:shd w:val="clear" w:color="auto" w:fill="00B050"/>')
    body += _table(_row("Check", "State"), _row("Payment", green), _row("Login", green))
    body += _table(_row("Lines of the layout"), _row(green))
    assert _convert(tmp_path, body).partition("== report ==\n")[2].split("\n") == [
        "Text with a colour or a highlight: 3, for example `must`. The colour can have a meaning, "
        "and source.md does not have it.",
        "Table cells with a colour but without text: 2, for example in the row `Payment`. The "
        "colour can have a meaning.",
    ]


def test_a_colour_of_the_design_is_not_reported(tmp_path: Path) -> None:
    blue = '<w:color w:val="1F3864"/>'
    styles = _style("heading 1")
    body = styled("heading1", "Scope").replace("<w:r>", f"<w:r><w:rPr>{blue}</w:rPr>")
    body += paragraph("All text of this template has one colour", blue) + paragraph("Some has not")
    green = _cell(paragraph(""), '<w:shd w:val="clear" w:color="auto" w:fill="00B050"/>')
    body += _table(_row(green, "Header"))
    title = "Payments of the whole year for each team"
    fill = '<w:shd w:val="clear" w:fill="00B050"/>'
    merged = _cell(paragraph(""), f"<w:vMerge/>{fill}")
    first = _cell(paragraph(title), f'<w:vMerge w:val="restart"/>{fill}')
    body += _table(_row("Team", "State"), _row(first, "open"), _row(merged, "closed"))
    body += _in_a_shape(paragraph("black"), '<w:color w:val="FF0000"/>')
    parts = {"word/styles.xml": word_xml("styles", styles)}
    assert _convert(tmp_path, body, parts).partition("== report ==\n")[2] == (
        "Merged table cells: 1. The value is repeated down merged rows. Cells merged across "
        "columns are followed by empty cells."
    )


def _style(name: str, content: str = "", *, based_on: str = "", kind: str = "paragraph") -> str:
    """The id of a style is its name without spaces."""
    base = f'<w:basedOn w:val="{based_on}"/>' if based_on else ""
    return (
        f'<w:style w:type="{kind}" w:styleId="{name.replace(" ", "")}"><w:name w:val="{name}"/>'
        f"{base}{content}</w:style>"
    )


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
    body = "".join(styled(name, f"{name} text") for name in names)
    body += styled("Title", "").replace("<w:t ", "<w:br/><w:t ")
    table = _table(_row("A"), _row(_cell(styled("CorpHeading", "in a cell"))))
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
        styled("Guidance", "one")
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
    assert "Text 10 m<sup>2</sup>[^1]" in markdown
    assert "Run \\<tool>" in markdown
    assert "draft" not in markdown
    assert "old" not in markdown
    assert report.split("\n") == [
        CHANGES.format(0, 1),
        "Hidden text is removed, passages: 2",
        "Words or numbers that are not in the Markdown file: 1, for example `tokyo`",
    ]


def _reference(number: int, kind: str = "footnote") -> str:
    raised = '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
    return f'<w:r>{raised}<w:{kind}Reference w:id="{number}"/></w:r>'


def _notes(*texts: str, kind: str = "footnote") -> str:
    """The first note has the id 2. A text that starts with `<` is the XML of the note."""
    items = (
        f'<w:{kind} w:id="{number}">{text if text.startswith("<") else paragraph(text)}</w:{kind}>'
        for number, text in enumerate(texts, start=2)
    )
    return word_xml(f"{kind}s", "".join(items))


NOTE_LINKS = relationships(
    {"a-footnotes": "footnotes.xml", "a-endnotes": "endnotes.xml", "a-numbering": "numbering.xml"}
)


def test_notes_have_the_form_of_markdown(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": NOTE_LINKS,
        "word/footnotes.xml": _notes(
            paragraph("First [note]") + paragraph("its second part"), "In a cell", ""
        ),
        "word/endnotes.xml": _notes("At the end", kind="endnote"),
    }
    link = _reference(2, "endnote")
    body = _runs("Text", _reference(2), " and", _reference(3), link, "(more) [1]")
    body += _runs(_reference(2), ": typed") + _table(_row(_cell(_runs("a", _reference(4)))))
    body += "".join(_item(text, 1) for text in ("one", "two"))
    parts["word/numbering.xml"] = word_xml("numbering", NUMBERING)
    result = _convert(tmp_path, body, parts)
    assert result == (
        r"Text[^1] and[^2][^3]\(more) [1]"
        "\n\n[^4]\\: typed\n\n| a[^5] |\n| --- |\n\n1. one\n2. two\n\n"
        "[^1]: First [note]\n\n    its second part\n"
        "[^2]: In a cell\n"
        "[^3]: At the end\n"
        "[^4]: First [note]\n\n    its second part\n"
        "[^5]:\n== report =="
    )


def test_the_first_note_can_be_empty(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": NOTE_LINKS,
        "word/footnotes.xml": _notes("", "The second"),
    }
    markdown = _convert(tmp_path, _runs("a", _reference(2), "b", _reference(3)), parts)
    assert markdown.startswith("a[^1]b[^2]\n\n[^1]:\n[^2]: The second\n")


def test_a_heading_in_a_note_is_not_lost(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": NOTE_LINKS,
        "word/styles.xml": word_xml("styles", _style("Title")),
        "word/footnotes.xml": _notes(styled("Title", "One"), paragraph("a") + styled("Title", "b")),
    }
    markdown = _convert(tmp_path, _runs("a", _reference(2), _reference(3)), parts)
    assert markdown == ("a[^1][^2]\n\n[^1]: # One\n[^2]: a\n\n    # b\n== report ==")


def test_a_note_mark_in_typed_code_stays_a_mark(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": NOTE_LINKS,
        "word/footnotes.xml": _notes("The note"),
    }
    markdown = _convert(tmp_path, _runs("Use `a", _reference(2), "`"), parts)
    assert markdown.startswith(r"Use \`a[^1]\`" "\n\n[^1]: The note\n")


def test_typed_marks_at_the_start_of_a_note_stay_text(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": NOTE_LINKS,
        "word/footnotes.xml": _notes(
            "[label]: https://evil.example", _table(_row("a|b", "c")), "&lt;div&gt;"
        ),
    }
    body = _runs("a", _reference(2), _reference(3), _reference(4))
    notes = _convert(tmp_path, body, parts).partition("\n\n")[2].split("\n")
    assert r"[^1]: [label]\: https://evil.example" in notes
    assert r"[^2]: | a\|b | c |" in notes
    assert r"[^3]: \<div>" in notes


def test_many_pictures_in_a_link_do_not_block_the_conversion(tmp_path: Path) -> None:
    links = {"one-hyperlink": "https://a.example/x", "one-image": "media/a.png"}
    parts = {
        "word/_rels/document.xml.rels": relationships(links),
        "word/media/a.png": b"image",
    }
    image = picture('r:embed="one-image"', "logo").removeprefix("<w:p>").removesuffix("</w:p>")
    markdown = _convert(tmp_path, _runs(_link(image * 50)), parts)
    assert markdown.startswith("[![logo]")
    assert markdown.count("](https://a.example/x)") == 1


def test_links_inside_the_document_are_text(tmp_path: Path) -> None:
    def link(*texts: str) -> str:
        return _link(*texts).replace('r:id="one-hyperlink"', 'w:anchor="_Toc1"')

    field = "".join(
        f"<w:r>{content}</w:r>"
        for content in (
            '<w:fldChar w:fldCharType="begin"/>',
            '<w:instrText xml:space="preserve"> HYPERLINK \\l "_Toc2" </w:instrText>',
            '<w:fldChar w:fldCharType="separate"/>',
            "<w:t>Chapter 2</w:t>",
            '<w:fldChar w:fldCharType="end"/>',
        )
    )
    image = picture('r:embed="one-image"', "logo").removeprefix("<w:p>").removesuffix("</w:p>")
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-image": "media/a.png"}),
        "word/media/a.png": b"image",
    }
    body = _runs(link("Chapter [1]")) + _runs(field) + _runs(link(image)) + _runs("[a](#b)")
    assert _convert(tmp_path, body, parts) == (
        "Chapter [1]\n\nChapter 2\n\n![logo](attachments/guide/image-1.png)\n\n"
        "[a]\\(#b)\n== report ==\n"
        "Links to a place in the document are normal text in source.md: 3"
    )


@pytest.mark.parametrize(
    ("text", "properties", "expected"),
    [
        ("Run &lt;tool&gt; if a &lt; b", "", "Run \\<tool> if a < b"),
        ("C:\\&lt;name&gt; and `run &lt;tool&gt;`", "", "C:\\\\\\<name> and `run <tool>`"),
        ("# Install", "", "\\# Install"),
        ("&lt;\u200b!-- x --> y\U000e0041", "", "\\<!-- x --> y\U000e0020"),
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


def _runs(*texts: str) -> str:
    """One paragraph. A text that starts with `<` is the XML between two runs."""
    runs = (t if t.startswith("<") else f"<w:r><w:t>{t}</w:t></w:r>" for t in texts)
    return f"<w:p>{''.join(runs)}</w:p>"


def _symbol(code: str) -> str:
    return f'<w:r><w:sym w:font="Symbol" w:char="{code}"/></w:r>'


def _formula(*texts: str) -> str:
    """A text that starts with `<` is the XML between two texts."""
    runs = (t if t.startswith("<") else f"<m:r><m:t>{t}</m:t></m:r>" for t in texts)
    return f"<m:oMath>{''.join(runs)}</m:oMath>"


def _bracket(start: str, text: str, end: str = ")") -> str:
    properties = f'<m:dPr><m:begChr m:val="{start}"/><m:endChr m:val="{end}"/></m:dPr>'
    return f"<m:d>{properties}<m:e><m:r><m:t>{text}</m:t></m:r></m:e></m:d>"


def _link(*texts: str) -> str:
    """A text that starts with `<` is the XML between two runs."""
    runs = _runs(*texts).removeprefix("<w:p>").removesuffix("</w:p>")
    return f'<w:hyperlink r:id="one-hyperlink">{runs}</w:hyperlink>'


LINE_BREAK = "<w:r><w:br/></w:r>"
# The mark of this paragraph is deleted, so the next paragraph is a part of it.
MERGED_WITH_NEXT = '<w:pPr><w:rPr><w:del w:id="1"/></w:rPr></w:pPr>'
TEXT_BOX = "<w:r><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>5</w:t></w:r></w:p>"
TEXT_BOX += "</w:txbxContent></v:textbox></v:shape></w:pict></w:r>"


@pytest.mark.parametrize(
    "body",
    [
        _runs("![a]", "(http://example.com/x.png)"),
        _runs("!", "[a", "]", "(http://example.com/x.png)"),
        _runs("![a]", "<w:r><w:rPr><w:b/></w:rPr><w:t/></w:r>", "(http://example.com/x.png)"),
        _runs("![a]", "<w:r><w:softHyphen/></w:r>", "(http://example.com/x.png)"),
        _runs("\\", "&lt;img src=x>"),
        _runs("\\", "`&lt;img src=x>`"),
        _runs("\\", "<w:r><w:tab/></w:r>", "\\`&lt;img src=x>`"),
        _runs("![a]", _symbol("F028"), "http://example.com/x.png)"),
        _runs("![a", _symbol("005D"), "(http://example.com/x.png)"),
        _runs(_symbol("F03C"), "img src=x>"),
        _runs(_formula("&lt;img src=x>")),
        _runs(_formula("&lt;", "img src=x>")),
        _runs(_formula("&lt;\u200bimg src=x>")),
        _runs(_formula(_bracket("&lt;", "img src=x>"))),
        _runs(_formula(_bracket("&lt;img src=x>", "a"))),
        _runs(_formula("`"), "`&lt;img src=x>`"),
        _runs(_formula("F[x](t)")),
        _runs(_formula(_bracket("[", "a", "]"), "(b)")),
        _runs("[a", _formula("](b)")),
        _runs(MERGED_WITH_NEXT, "` a ") + _runs("`&lt;img src=x>`"),
        _runs(MERGED_WITH_NEXT, "![a]") + _runs("(http://example.com/x.png)"),
        _runs("&lt;", _link(" "), "img src=x>"),
        _table(_row(_cell(_runs("&lt;", TEXT_BOX, "img src=x>")))),
        _runs("a | b", LINE_BREAK, "--- | ---", LINE_BREAK, "`x | &lt;img src=x>`"),
        _runs("`a\n# &lt;img src=x>`"),
        _runs("` a\u2028\u2028&lt;img src=x>`"),
        _runs('&lt;a name="x"/>&lt;img src=x>'),
        _runs("a<!-- c -->&lt;img src=x>"),
        _runs("a<w:other>&lt;img src=x></w:other>"),
        _runs(_formula("a<!-- c -->&lt;img src=x>")),
        _runs("`&lt;img src=x>`", "` b"),
        _runs("`", "`&lt;img src=x>`"),
        _runs("[a]: http://example.com/x.png") + _runs("![a]"),
        _runs("[a]", ": http://example.com/x.png") + _runs("![a]"),
        _table(_row(_cell(_runs("` b") + _runs("`&lt;img src=x>`")))),
        _table(_row(_cell(_table(_row("` b", "`&lt;img src=x>`"))))),
    ],
)
def test_text_in_parts_does_not_become_an_element(tmp_path: Path, body: str) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-hyperlink": "https://example.com"})
    }
    assert live_elements(_convert(tmp_path, body, parts)) == set()


def test_normal_text_and_code_get_no_escape(tmp_path: Path) -> None:
    texts = ["print d['k']: v", "Use `List&lt;T>` and `Map&lt;K,V>`", "See (1) [2] a|b!"]
    for text in texts:
        assert _convert(tmp_path, paragraph(text)).split("\n")[0] == text.replace("&lt;", "<")
    cells = [_cell(paragraph("`&lt;T>`") + paragraph("`&lt;U>`")), "`![a](b.png)`", r"`a\|b`"]
    row = _convert(tmp_path, _table(_row(*cells))).split("\n")[0]
    assert row == r"| `<T>`  `<U>` | `![a](b.png)` | `a\\|b` |"


def test_a_formula_can_end_with_a_smaller_sign(tmp_path: Path) -> None:
    result = _convert(tmp_path, _runs("If ", _formula("p&lt;"), " 0.05"))
    assert result.startswith("If $p<$ 0.05\n")
    assert result.endswith("Formulas: 1 in the file, 1 in source.md")


def test_a_symbol_and_a_formula_keep_their_text(tmp_path: Path) -> None:
    body = _runs("f", _symbol("F028"), "x", _symbol("F061"), ") ", _formula("a&lt;b, a&lt;1"))
    assert _convert(tmp_path, body).split("\n")[0] == "f(x\u03b1) $a< b, a<1$"


@pytest.mark.parametrize("alt", ["a`", "a &lt;b title='"])
def test_the_text_of_a_picture_does_not_change_the_text_after_it(tmp_path: Path, alt: str) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-image": "media/a.png"}),
        "word/media/a.png": b"image",
    }
    cell = _cell(picture('r:embed="one-image"', alt) + paragraph("`&lt;img src=x>` '> c"))
    assert live_elements(_convert(tmp_path, _table(_row(cell)), parts)) == {"image"}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            _runs("Read this!", _link("the [new] guide")),
            "Read this\\![the [new] guide](https://example.com)",
        ),
        (_runs("\\!", _link("a")), "\\\\\\![a](https://example.com)"),
        (_runs("See!", _link("a", LINE_BREAK, "b")), "See\\![a\nb](https://example.com)"),
        (_runs("See!", _link("[[x]]")), "See\\![[[x]]](https://example.com)"),
        (  # inline code would hide the link
            _runs("`", LINE_BREAK, "` Read!", _link("a"), " `"),
            "\\`\n\\` Read\\![a](https://example.com) \\`",
        ),
    ],
)
def test_an_exclamation_mark_before_a_link_makes_no_image(
    tmp_path: Path, body: str, expected: str
) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-hyperlink": "https://example.com"})
    }
    markdown, _, _ = _convert(tmp_path, body, parts).partition("\n== report ==")
    assert markdown == expected
    assert live_elements(markdown) == {"link_open"}


def test_the_picture_of_a_link_stays_a_picture(tmp_path: Path) -> None:
    image = picture('r:embed="one-image"', "logo").removeprefix("<w:p>").removesuffix("</w:p>")
    targets = {"one-hyperlink": "https://example.com", "one-image": "media/a.png"}
    parts = {
        "word/_rels/document.xml.rels": relationships(targets),
        "word/media/a.png": b"image",
    }
    result = _convert(tmp_path, _runs("Look!", _link(image)), parts)
    image = "![logo](attachments/guide/image-1.png)"
    assert result.split("\n")[0] == f"Look\\![{image}](https://example.com)"
    assert live_elements(result) == {"link_open", "image"}


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://a.example/?b=(c", "https://a.example/?b=%28c"),
        ("https://a.example/?b)&lt;img src=x&gt;`", "https://a.example/?b%29%3Cimg src=x%3E%60"),
    ],
)
def test_an_address_does_not_end_its_link(tmp_path: Path, address: str, expected: str) -> None:
    parts = {"word/_rels/document.xml.rels": relationships({"one-hyperlink": address})}
    field = f' HYPERLINK "{address}" '
    marks = [f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>' for kind in ("begin", "separate")]
    code = f"<w:r><w:instrText>{field}</w:instrText></w:r>"
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    anchor = _link("c").replace("w:hyperlink ", f'w:hyperlink w:anchor="{address}" ', 1)
    for link in (_link("a"), f"{marks[0]}{code}{marks[1]}<w:r><w:t>a</w:t></w:r>{end}"):
        assert f"[a]({expected})" in _convert(tmp_path, _runs(link), parts)
    place = {"word/_rels/document.xml.rels": relationships({"one-hyperlink": "https://b.example"})}
    assert f"[c](https://b.example#{expected})" in _convert(tmp_path, _runs(anchor), {**place})


def test_only_the_key_of_a_link_makes_an_address(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-image": "media/a(1).png"}),
        "word/media/a(1).png": b"image",
    }
    link = '<w:hyperlink w:anchor="one-image"><w:r><w:t>a</w:t></w:r></w:hyperlink>'
    result = _convert(tmp_path, _runs(link) + picture('r:embed="one-image"', "b"), parts)
    assert result.startswith("a\n\n![b](attachments/guide/image-1.png)\n")


def test_an_address_stays_in_its_line(tmp_path: Path) -> None:
    address = "https://a.example/?b&#10;&#x2028;[a]:"
    parts = {"word/_rels/document.xml.rels": relationships({"one-hyperlink": address})}
    expected = "[a](https://a.example/?b%0A%E2%80%A8[a]:)"
    assert _convert(tmp_path, _runs(_link("a")), parts).split("\n")[0] == expected


def test_the_address_of_a_link_is_encoded_for_every_type(tmp_path: Path) -> None:
    address = "https://a.example/?b)&lt;b&gt;"
    parts = {"word/_rels/document.xml.rels": relationships({"one-image": address})}
    link = _link("a").replace("one-hyperlink", "one-image")
    assert live_elements(_convert(tmp_path, _runs(link), parts)) == {"link_open"}


def test_the_address_of_a_picture_is_encoded(tmp_path: Path) -> None:
    links = {"one-image": "media/a.png", "one-hyperlink": "https://a.example/?a|b)&lt;b&gt;"}
    parts = {
        "word/_rels/document.xml.rels": relationships(links),
        "word/media/a.png": b"image",
    }
    click = '><a:hlinkClick r:id="one-hyperlink"/></wp:docPr>'
    image = picture('r:embed="one-image"', "logo").replace("/>", click, 1)
    row = _convert(tmp_path, _table(_row(_cell(image), "b")), parts).split("\n")[0]
    link = "[![logo](attachments/guide/image-1.png)](https://a.example/?a%7Cb%29%3Cb%3E)"
    assert row == f"| {link} | b |"


ACTIVE = "&lt;img src=x>"


@pytest.mark.parametrize(
    "parts",
    [
        {"mammoth/style-map": "p => img[src='http://a.example/x.png']:fresh"},
        {
            "_rels/.rels": relationships(
                {"a-officeDocument": "word/other.xml", "b-officeDocument": "word/document.xml"}
            ),
            "word/other.xml": word_xml("document", f"<w:body>{paragraph(ACTIVE)}</w:body>"),
        },
        {
            "word/_rels/document.xml.rels": relationships(
                {"a-footnotes": "other.xml", "b-footnotes": "footnotes.xml"}
            ),
            "word/other.xml": _notes(ACTIVE),
        },
        {
            "word/_rels/document.xml.rels": relationships({"a-footnotes": "other.xml"}),
            "word/footnotes.xml": _notes(ACTIVE),
            "word/other.xml": _notes("note"),
        },
    ],
)
def test_the_converter_reads_only_the_repaired_parts(
    tmp_path: Path, parts: dict[str, str | bytes]
) -> None:
    body = _runs("text", '<w:r><w:footnoteReference w:id="2"/></w:r>')
    result = _convert(tmp_path, body, {"word/footnotes.xml": _notes("note"), **parts})
    assert result.startswith("text")
    assert live_elements(result) <= {"link_open"}  # of the note


def test_notes_in_the_part_of_the_styles_are_not_read(tmp_path: Path) -> None:
    links = {"a-footnotes": "missing.xml", "a-styles": "footnotes.xml"}
    parts = {
        "word/_rels/document.xml.rels": relationships(links),
        "word/footnotes.xml": _notes(ACTIVE),
    }
    with pytest.raises(ExportError, match="footnote"):
        _convert(tmp_path, _runs("text", '<w:r><w:footnoteReference w:id="2"/></w:r>'), parts)


def test_the_type_of_an_image_cannot_write_markdown(tmp_path: Path) -> None:
    kinds = {"png": "image/png)&lt;img src=x>", "gif": "image/x-emf"}
    defaults = "".join(f'<Default Extension="{k}" ContentType="{v}"/>' for k, v in kinds.items())
    namespace = "http://schemas.openxmlformats.org/package/2006/content-types"
    links = {"one-image": "media/a.png", "two-image": "media/b.gif"}
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{namespace}">{defaults}</Types>',
        "word/_rels/document.xml.rels": relationships(links),
        "word/media/a.png": b"image",
        "word/media/b.gif": b"other image",
    }
    images = picture('r:embed="one-image"', "a") + picture('r:embed="two-image"', "b")
    result = _convert(tmp_path, images, parts)
    assert "![a](attachments/guide/image-1.png)\n\n![b](attachments/guide/image-2.emf)" in result


def test_a_file_in_two_word_formats_is_refused(tmp_path: Path) -> None:
    strict = "http://purl.oclc.org/ooxml/wordprocessingml/main"
    symbol = f'<w:sym xmlns:s="{strict}" s:font="Symbol" s:char="3C"/>'
    for part in (f'<s:p xmlns:s="{strict}"/>', f"<w:p><w:r>{symbol}</w:r></w:p>"):
        with pytest.raises(ExportError, match="two Word formats"):
            _convert(tmp_path, part)
    # The converter does not read a page header.
    header = word_xml("hdr", f'{paragraph("Header")}<s:p xmlns:s="{strict}"/>')
    result = _convert(tmp_path, paragraph("Text"), {"word/header1.xml": header})
    assert result.startswith("Text\n")
    assert "Page header or footer text is not in source.md: `Header`" in result


def test_an_example_of_an_image_in_inline_code_stays_as_it_is(tmp_path: Path) -> None:
    text = "Write `![a](b.png)` here"
    assert _convert(tmp_path, paragraph(text)) == f"{text}\n== report =="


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


def test_a_backslash_before_a_bar_does_not_split_a_table_cell(tmp_path: Path) -> None:
    parts = {
        "word/_rels/document.xml.rels": relationships({"one-image": "media/a.png"}),
        "word/media/a.png": b"image",
    }
    cells = [paragraph("a\\|b"), _runs("a\\", "|b"), picture('r:embed="one-image"', "a\\|b")]
    result = _convert(tmp_path, _table(_row(*(_cell(cell) for cell in cells))), parts)
    image = r"![a\\\|b](attachments/guide/image-1.png)"
    assert result.split("\n")[0] == rf"| a\\\|b | a\\\|b | {image} |"
    assert "table_open" in {token.type for token in rendered_tokens(result)}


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
    return styled(style, text, found)


@pytest.mark.parametrize(
    ("body", "count", "example"),
    [
        (_item("Scope", 1, "heading1") + styled("Numbered", "Roles"), 2, "Scope"),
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
        (styled("Unlinked", "no number"), 1, "no number"),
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
    parts = {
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
