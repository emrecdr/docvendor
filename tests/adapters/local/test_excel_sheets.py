"""Tests for Excel files. Each one converts a file and reads the Markdown and the report."""

import random
from html import escape
from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.processors import normalize_agent_markdown
from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.excel_sheets import hidden_sheet_names
from docvendor.adapters.sources.local.office_converter import convert_office_file
from docvendor.adapters.typed_marks import mark_typed
from docvendor.domain.errors import ExportError
from docvendor.domain.models import FindingKind, without_tag_characters
from tests.office_files import (
    excel_xml,
    make_xlsx,
    relationships,
    rendered_elements,
    rendered_tokens,
    sheet_xml,
)

PREFIX = PurePosixPath("attachments/table")
SHEET_LINKS = "xl/worksheets/_rels/sheet1.xml.rels"
STYLES = excel_xml(
    "styleSheet",
    '<numFmts><numFmt numFmtId="164" formatCode="0000"/>'
    '<numFmt numFmtId="165" formatCode="# ?/?"/><numFmt numFmtId="166" formatCode="0;-0;;@"/>'
    '<numFmt numFmtId="167" formatCode=";;;"/></numFmts>'
    "<fonts><font/><font><strike/></font></fonts>"
    '<fills><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"/></fill></fills>'
    '<cellXfs><xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="14"/><xf fontId="1"/>'
    '<xf fillId="2"/><xf numFmtId="165"/><xf numFmtId="10"/><xf numFmtId="166"/>'
    '<xf numFmtId="167"/></cellXfs>',
)
ZERO_PADDED, DATE, STRUCK, FILLED, FRACTION, PERCENT, NO_ZERO, HIDDEN = range(1, 9)


def _convert(data: bytes, *, skip_hidden_sheets: bool = False) -> tuple[str, list[str]]:
    markdown, findings = convert_office_file(
        data, ".xlsx", Path("unused"), PREFIX, skip_hidden_sheets=skip_hidden_sheets
    )
    return markdown, [finding.text for finding in findings]


def _table(
    cells: dict[str, str | float], *, rows: dict[int, str] | None = None, more: str = ""
) -> str:
    """The Markdown of one sheet without its heading."""
    sheet = sheet_xml(cells, rows=rows, more=more)
    markdown, _ = _convert(make_xlsx({"Data": sheet}, parts={"xl/styles.xml": STYLES}))
    return markdown.removeprefix("## Data\n\n")


def _styled(reference: str, style: int, value: object = "") -> str:
    return f'<c r="{reference}" s="{style}"><v>{value}</v></c>'


def _formula(reference: str, source: str, result: str = "", kind: str = "") -> str:
    kind = f't="{kind}"' if kind else ""
    return f'<c r="{reference}" {kind}><f>{source}</f>{result}</c>'


def test_each_sheet_becomes_a_table() -> None:
    first = sheet_xml({"A1": "Name", "B1": "Cost", "A2": "app-01", "B2": 1200, "A3": "app-02"})
    second = sheet_xml({"A1": "Key", "B1": "Value"})
    markdown, findings = _convert(
        make_xlsx({"Servers": first, "Empty": sheet_xml({}), "Item #": second})
    )
    assert markdown == (
        "## Servers\n\n| Name | Cost |\n| --- | --- |\n| app-01 | 1200 |\n| app-02 |  |\n\n"
        "## Item \\#\n\n| Key | Value |\n| --- | --- |"
    )
    assert findings == []
    assert _convert(make_xlsx({"##": sheet_xml({"A1": 1})}))[0].startswith("## \\##\n")


def test_values_look_as_in_excel() -> None:
    strings = excel_xml(
        "sst",
        "<si><t>Owner</t><rPh><t>reading aid</t></rPh></si>"
        "<si><r><t>10</t></r><r><rPr><vertAlign val='superscript'/></rPr><t>6</t></r></si>",
    )
    cells: dict[str, str | float] = {
        "A1": '<c r="A1" t="s"><v>0</v></c>',
        "B1": '<c r="B1" t="s"><v>1</v></c>',
        "A2": _styled("A2", ZERO_PADDED, 7),
        "B2": _styled("B2", DATE, 46082),
        "A3": '<c r="A3" t="b"><v>1</v></c>',
        "B3": '<c r="B3" t="e"><v>#N/A</v></c>',
        "A4": _styled("A4", PERCENT, 0.5),
        "B4": '<c r="B4" t="str"><v>a_x000D_\nb</v></c>',
    }
    data = make_xlsx(
        {"Data": sheet_xml(cells)},
        parts={"xl/styles.xml": STYLES, "xl/sharedStrings.xml": strings},
    )
    markdown, findings = _convert(data)
    assert markdown.splitlines()[2:] == [
        "| Owner | 10<sup>6</sup> |",
        "| --- | --- |",
        "| 0007 | 2026-03-01 |",
        "| TRUE | #N/A |",
        "| 50.00% | a<br>b |",
    ]
    assert findings == []


def test_the_old_mac_date_system_of_a_file() -> None:
    data = make_xlsx(
        {"Data": sheet_xml({"A1": _styled("A1", DATE, 44620)})},
        properties='<workbookPr date1904="1"/>',
        parts={"xl/styles.xml": STYLES},
    )
    assert "| 2026-03-01 |" in _convert(data)[0]


def test_cells_without_a_reference() -> None:
    row = "<row><c><v>1</v></c><c><v>2</v></c></row>"
    sheet = excel_xml("worksheet", f"<sheetData>{row}{row}</sheetData>")
    assert _convert(make_xlsx({"Data": sheet}))[0].endswith("| 1 | 2 |\n| --- | --- |\n| 1 | 2 |")


def test_titles_are_above_the_table() -> None:
    cells: dict[str, str | float] = {"B2": "# Plan", "B3": "Version 2", "B5": "Name", "D5": "Id"}
    # An empty row inside the table can separate two tables, so it stays. An empty column goes.
    cells |= {"B6": "a", "D6": 1, "B9": "Role", "D9": "Right"}
    assert _table(cells) == (
        "\\# Plan\n\nVersion 2\n\n"
        "| Name | Id |\n| --- | --- |\n| a | 1 |\n|  |  |\n| Role | Right |"
    )


def test_one_column_is_a_table_too() -> None:
    assert _table({"A1": "---", "A2": "# not a heading"}) == (
        "| --- |\n| --- |\n| # not a heading |"
    )


def test_merged_cells() -> None:
    cells: dict[str, str | float] = {
        "A1": "Group",
        "B1": "Name",
        "C1": "Note",
        "A2": "Production",
        "B2": "app-01",
        "A3": "old value under the merged cell",
        "B3": "app-02",
        "A5": "Total",
    }
    merged = '<mergeCells><mergeCell ref="A2:A4"/><mergeCell ref="A5:C5"/></mergeCells>'
    markdown, findings = _convert(make_xlsx({"Data": sheet_xml(cells, more=merged)}))
    assert markdown.splitlines()[4:] == [
        "| Production | app-01 |  |",
        "| Production | app-02 |  |",
        "|  |  |  |",
        "| Total |  |  |",
    ]
    assert findings == [
        "Merged cells: 2. The value is repeated down merged rows. Cells merged across columns are "
        "followed by empty cells."
    ]


def test_markdown_characters_stay_text() -> None:
    cells: dict[str, str | float] = {
        "A1": "a|b",
        "B1": r"grep 'a\|b'",
        "A2": "run &lt;service&gt;",
        "B2": "&lt;!-- hidden --&gt;",
        "A3": "a ` b",
        "B3": "`x|y`",
        "A4": "line one\n\n line two\u2028three",
        "B4": "[x](https://example.com)",
        "A5": "10.0.*.*",
        "B5": "c ` d",
        "A6": "__init__ and snake_case",
        "B6": "`*.md`",
    }
    table = _table(cells)
    assert table.splitlines() == [
        r"| a\|b | grep 'a\\\|b' |",
        "| --- | --- |",
        r"| run \<service> | \<!-- hidden --> |",
        r"| a \` b | `x\|y` |",
        r"| line one<br>line two<br>three | [x]\(https://example.com) |",
        r"| 10.0.\*.\* | c \` d |",
        r"| \_\_init\_\_ and snake_case | `*.md` |",
    ]
    assert normalize_agent_markdown(table)[0] == f"{table}\n"


def _shown_cells(table: str) -> list[str]:
    """The text of each cell as a reader of the Markdown sees it."""
    return [
        "".join(
            child.content if child.type in ("text", "text_special") else f"<{child.type}>"
            for child in token.children or ()
        )
        for token in rendered_tokens(table)
        if token.type == "inline"
    ]


def test_a_reader_sees_the_same_text_as_in_excel() -> None:
    """The backtick is not here: a pair of them stays inline code."""
    texts = [
        "C:\\logs\\*.log",
        "\\\\server\\share\\",
        "\\<b>",
        "a\\|b|c",
        "~~old~~",
        "[a](b)",
        "&lt;b&gt;",
        "![x](y)",
        "\\\\[x]\\(y)",
    ]
    characters = random.Random(0)  # noqa: S311 - only test data
    texts += [
        "".join(characters.choices("\\\\*_~|<>[]()!&#;-ab1 ", k=8)).strip() for _ in range(3000)
    ]
    texts = [" ".join(text.split()) or "x" for text in texts]
    cells: dict[str, str | float] = {}
    for row, text in enumerate(texts, start=1):
        cells |= {f"A{row}": escape(text), f"B{row}": 1}
    assert _shown_cells(_table(cells))[::2] == texts


@pytest.mark.parametrize(
    "text",
    [
        "![a]{}(http://example.com/x.png)",
        "<{}img src=x>",
        "<{}!-- x --> y",
        "\\{}<!-- x --> y",
        "\\{}<img src=x>",
        "`<img src=x>`{}` y",
        "&{}lt;b",
        "{}[a]: http://example.com",
        "~{}~old~~",
    ],
)
def test_a_character_that_the_cleanup_removes_does_not_undo_an_escape(text: str) -> None:
    for hidden in ("\u200b", "\u200c", "\u2060", "\u00ad", "\ufeff", "\U000e0041"):
        cell = escape(text.format(hidden))
        assert rendered_elements(_table({"A1": cell, "A2": "[a]"})) == set()
        assert rendered_elements(_table({"A1": cell, "A2": "[a]", "B2": 1})) == set()


def test_tag_characters_stay_for_the_warning_of_the_cleanup() -> None:
    tag = "\U000e0041"
    table = _table({"A1": f"a{tag}b{tag}"})
    assert without_tag_characters(table) == "| ab |\n| --- |"
    assert len(table) - len(without_tag_characters(table)) == 2


def test_an_invisible_message_is_reported() -> None:
    message = "\u200b\u200c" * 2
    formula = f'<row r="2"><c r="A2" t="str"><f>B2</f><v>c{message}</v></c></row>'
    sheet = sheet_xml({"A1": f"a{message}"}).replace("</sheetData>", f"{formula}</sheetData>")
    markdown, findings = _convert(make_xlsx({"Data": sheet}))
    assert "\u200b" not in markdown
    assert [finding.partition(".")[0] for finding in findings] == [
        "Invisible characters are removed: 8",
        "Formulas: 1",
    ]


@pytest.mark.parametrize("empty", ["", "\u200b", "\U000e0041"])
@pytest.mark.parametrize(
    ("first", "second"),
    [("![a]", "(http://example.com/x.png)"), ("&", "lt;b"), ("<", "img src=x>"), ("\\", "<b>")],
)
def test_a_run_without_text_does_not_separate_two_runs(first: str, second: str, empty: str) -> None:
    struck = f"<r><rPr><strike/></rPr><t>{empty}</t></r>"
    runs = f"<r><t>{escape(first)}</t></r>{struck}<r><t>{escape(second)}</t></r>"
    table = _table({"A1": f'<c r="A1" t="inlineStr"><is>{runs}</is></c>'})
    assert rendered_elements(table) == set()


def test_a_title_cannot_define_a_link() -> None:
    cells: dict[str, str | float] = {"A1": "[a]: http://example.com", "A2": "![a]", "B2": "see [a]"}
    table = _table(cells)
    assert table.startswith("\\[a]: http://example.com\n")
    assert rendered_elements(table) == set()
    assert _table({"A1": "[a] [b]: c", "A2": 1, "B2": 2}).startswith("[a] [b]: c\n")


def test_a_struck_title() -> None:
    title = _styled("A1", STRUCK, 7)
    assert _table({"A1": title, "A2": "a", "B2": "b"}).startswith("~~7~~\n")
    # Without the backslash, it would start a code block.
    title = f'<c r="A1" t="str" s="{STRUCK}"><v>~7</v></c>'
    assert _table({"A1": title, "A2": "a", "B2": "b"}).startswith("\\~~~7~~\n")


def test_inline_code_ends_in_its_line_and_keeps_its_bar() -> None:
    cells: dict[str, str | float] = {"A1": "`a|b`", "A2": "don`t\ncan`t", "B2": "`c|d`"}
    assert _table(cells).startswith("`a|b`\n\n| don\\`t<br>can\\`t | `c\\|d` |")


def test_a_backslash_does_not_break_the_line_break_or_the_link() -> None:
    cells: dict[str, str | float] = {"A1": "C:\\\nD:\\", "B1": "\\\\srv\\share\\"}
    more = '<hyperlinks><hyperlink ref="B1" r:id="1-hyperlink"/></hyperlinks>'
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships({"1-hyperlink": "https://example.com/"})
    }
    markdown, _ = _convert(make_xlsx({"Data": sheet_xml(cells, more=more)}, parts=parts))
    assert _shown_cells(markdown)[1:] == [
        "C:\\<html_inline>D:\\",
        "<link_open>\\\\srv\\share\\<link_close>",
    ]


def test_a_cell_can_be_struck_except_for_a_part() -> None:
    """A part without its own font has the font of the cell."""
    part = "<r><rPr><b/></rPr><t>TLS 1.3</t></r>"
    runs = f"<is><r><t>TLS 1.1 </t></r>{part}<r><rPr><strike/></rPr><t> or 1.2</t></r></is>"
    strings = excel_xml("sst", f"<si>{runs[4:-5]}</si><si><t>old</t></si>")
    cells: dict[str, str | float] = {
        "A1": f'<c r="A1" s="{STRUCK}" t="inlineStr">{runs}</c>',
        "B1": f'<c r="B1" s="{STRUCK}" t="s"><v>0</v></c>',
        "C1": f'<c r="C1" s="{STRUCK}" t="s"><v>1</v></c>',
        "D1": '<c r="D1" t="s"><v>1</v></c>',
    }
    parts: dict[str, str | bytes] = {"xl/styles.xml": STYLES, "xl/sharedStrings.xml": strings}
    markdown, _ = _convert(make_xlsx({"Data": sheet_xml(cells)}, parts=parts))
    text = "~~TLS 1.1~~ TLS 1.3 ~~or 1.2~~"
    assert f"| {text} | {text} | ~~old~~ | old |" in markdown


def test_struck_text_is_marked() -> None:
    rich = (
        '<c r="A1" t="inlineStr"><is><r><t>Use </t></r><r><rPr><strike/></rPr><t>TLS 1.1 </t></r>'
        "<r><rPr><strike/><b/></rPr><t>or 1.2</t></r><r><rPr><strike val='0'/></rPr>"
        "<t> TLS 1.3</t></r></is></c>"
    )
    assert _table({"A1": rich, "B1": _styled("B1", STRUCK, 5)}).splitlines()[0] == (
        "| Use ~~TLS 1.1 or 1.2~~ TLS 1.3 | ~~5~~ |"
    )


def test_links() -> None:
    cells: dict[str, str | float] = {
        "A1": "Guide [new]",
        "B1": "https://example.com/a",
        "A2": "one",
        "A3": "two",
        "B2": _formula("B2", 'HYPERLINK("https://example.com/x","Say ""hi""")'),
        "B3": _formula("B3", "HYPERLINK(A1,A2)", "<v>name</v>", "str"),
        "A4": "Chapter",
        "B4": "other file",
    }
    more = (
        '<hyperlinks><hyperlink ref="A1" r:id="1-hyperlink"/>'
        '<hyperlink ref="B1" r:id="2-hyperlink"/><hyperlink ref="A2:A3" r:id="2-hyperlink"/>'
        '<hyperlink ref="A4" location="Data!A1"/><hyperlink ref="B4" r:id="3-hyperlink"/>'
        '<hyperlink ref="D9" r:id="1-hyperlink"/></hyperlinks>'
    )
    targets = {
        "1-hyperlink": "https://example.com/a (1)|b",
        "2-hyperlink": "https://example.com/a",
        "3-hyperlink": "file:///\\\\server\\plan.xlsx",
    }
    parts = {SHEET_LINKS: relationships(targets)}
    data = make_xlsx({"Data": sheet_xml(cells, more=more)}, parts=parts)
    markdown, findings = _convert(data)
    assert markdown.splitlines()[2:] == [
        r"| [Guide \[new\]](https://example.com/a%20%281%29%7Cb) | https://example.com/a |",
        "| --- | --- |",
        '| [one](https://example.com/a) | [Say "hi"](https://example.com/x) |',
        "| [two](https://example.com/a) | name |",
        "| Chapter | [other file](file://///server/plan.xlsx) |",
    ]
    assert findings == [
        "Links whose address is the result of a formula: 1, for example `Data!B3`. source.md has "
        "only their text.",
        "Links of text boxes, pictures and empty cells: 1, for example "
        "`https://example.com/a (1)|b`. source.md does not have them.",
        "Formulas: 2. source.md has their saved results.",
    ]


def test_a_link_keeps_the_part_of_the_page() -> None:
    """Excel saves the text after `#` in another place."""
    cells: dict[str, str | float] = {"A1": "Step two"}
    more = '<hyperlinks><hyperlink ref="A1" r:id="1-hyperlink" location="step (2)"/></hyperlinks>'
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships({"1-hyperlink": "https://example.com/guide"})
    }
    markdown, _ = _convert(make_xlsx({"Data": sheet_xml(cells, more=more)}, parts=parts))
    assert "| [Step two](https://example.com/guide#step%20%282%29) |" in markdown


def test_an_address_or_a_name_cannot_add_lines() -> None:
    formula = 'HYPERLINK("https://example.com/&#10;&#x2028;# b","c")'
    cells: dict[str, str | float] = {"A1": "a", "B1": _formula("B1", formula)}
    more = '<hyperlinks><hyperlink ref="A1" r:id="1-hyperlink"/></hyperlinks>'
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships({"1-hyperlink": "https://example.com/&#10;&#10;# b`"})
    }
    data = make_xlsx({"A&#10;&#10;# b": sheet_xml(cells, more=more)}, parts=parts)
    markdown, _ = _convert(data)
    assert markdown.splitlines() == [
        "## A<br># b",
        "",
        "| [a](https://example.com/%0A%0A#%20b%60) | [c](https://example.com/%0A%E2%80%A8#%20b) |",
        "| --- | --- |",
    ]


def test_a_shared_formula_with_a_link() -> None:
    """Only the first cell has the text of the formula."""
    link = 'HYPERLINK("https://example.com/","Open")'
    cells: dict[str, str | float] = {
        "A1": f'<c r="A1" t="str"><f t="shared" si="0">{link}</f><v>Open</v></c>',
        "A2": '<c r="A2" t="str"><f t="shared" si="0"/><v>Open</v></c>',
        "B1": '<c r="B1" t="str"><f t="shared" si="1">HYPERLINK(C1,C1)</f><v>x</v></c>',
        "B2": '<c r="B2" t="str"><f t="shared" si="1"/><v>y</v></c>',
    }
    markdown, findings = _convert(make_xlsx({"Data": sheet_xml(cells)}))
    assert "| [Open](https://example.com/) | y |" in markdown
    assert findings[0].startswith("Links whose address is the result of a formula: 2, for example")


def test_a_link_to_a_place_in_the_file_becomes_text() -> None:
    cells: dict[str, str | float] = {
        "A1": _formula("A1", 'HYPERLINK("#Data!C1","Go")', "<v>Go</v>", "str"),
        "B1": "Place",
    }
    links = "".join(f'<hyperlink ref="{cell}" r:id="1-hyperlink"/>' for cell in ("B1", "D9"))
    data = make_xlsx(
        {"Data": sheet_xml(cells, more=f"<hyperlinks>{links}</hyperlinks>")},
        parts={SHEET_LINKS: relationships({"1-hyperlink": "#Data!C1"})},
    )
    markdown, findings = _convert(data)
    assert markdown == "## Data\n\n| Go | Place |\n| --- | --- |"
    assert findings == ["Formulas: 1. source.md has their saved results."]


def test_a_link_without_a_cell_text_is_reported() -> None:
    more = '<hyperlinks><hyperlink ref="B2" r:id="1-hyperlink"/></hyperlinks>'
    click = '<a:hlinkClick r:id="{}"/>'
    shapes = (
        f"<xdr:pic>{click.format('1-hyperlink')}</xdr:pic><mc:Fallback>"
        f"{click.format('1-hyperlink')}</mc:Fallback><xdr:pic>{click.format('2-hyperlink')}"
        "</xdr:pic>"
    )
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships(
            {"1-hyperlink": "https://example.com/a", "1-drawing": "../drawings/drawing1.xml"}
        ),
        "xl/drawings/drawing1.xml": excel_xml("xdr:wsDr", shapes),
        "xl/drawings/_rels/drawing1.xml.rels": relationships(
            {"1-hyperlink": "https://example.com/b", "2-hyperlink": "#Data!A1"}
        ),
    }
    data = make_xlsx({"Data": sheet_xml({"A1": "x"}, more=more)}, parts=parts)
    assert _convert(data)[1] == [
        "Links of text boxes, pictures and empty cells: 2, for example `https://example.com/a`. "
        "source.md does not have them.",
        "Not converted: images (2)",
    ]


def test_a_row_that_occurs_twice_keeps_both_parts() -> None:
    more = '<sheetData><row r="1"><c r="B1"><v>2</v></c></row></sheetData>'
    assert _table({"A1": 1}, more=more) == "| 1 | 2 |\n| --- | --- |"


def test_a_picture_in_a_cell_is_reported() -> None:
    """Excel saves it as an error, for programs that do not know such pictures."""
    cells: dict[str, str | float] = {
        "A1": '<c r="A1" t="e" vm="1"><v>#VALUE!</v></c>',
        "B1": '<c r="B1" t="e"><v>#VALUE!</v></c>',
    }
    markdown, findings = _convert(make_xlsx({"Data": sheet_xml(cells)}))
    assert "| #VALUE! | #VALUE! |" in markdown
    assert findings == [
        "Cells that the file saves as an error, but that can show something else in Excel, such as "
        "a picture: 1, for example `Data!A1`"
    ]


def test_formulas() -> None:
    cells: dict[str, str | float] = {
        "A1": _formula("A1", "SUM(B1:B2)", "<v>3</v>"),
        "B1": _formula("B1", 'IF(C1="","",1)', "<v></v>", "str"),
        "C1": _formula("C1", 'IF(A1|"x",1)'),
        "D1": '<c r="D1"><f t="shared" si="0"/><v/></c>',
    }
    markdown, findings = _convert(make_xlsx({"Data": sheet_xml(cells)}))
    assert markdown.splitlines()[2] == r"""| 3 | `=IF(A1\|"x",1)` | `=...` |"""
    assert findings == [
        "Formulas without a saved result: 2, for example `Data!C1`. source.md has the formula. "
        "Open the file in Excel and save it to get the results.",
        "Formulas: 4. source.md has their saved results.",
    ]


def test_a_result_that_the_format_hides_is_not_missing() -> None:
    zero = f'<c r="A1" s="{NO_ZERO}"><f>B1-C1</f><v>0</v></c>'
    data = make_xlsx({"Data": sheet_xml({"A1": zero, "B1": 2})}, parts={"xl/styles.xml": STYLES})
    markdown, findings = _convert(data)
    assert "| 2 |" in markdown
    assert findings == ["Formulas: 1. source.md has their saved results."]


def test_an_inline_text_in_the_element_of_a_value() -> None:
    """An older version of LibreOffice saved the result of a formula in this way."""
    cells: dict[str, str | float] = {"A1": _formula("A1", "B1", "<v>text</v>", "inlineStr")}
    assert _table(cells) == "| text |\n| --- |"


def test_a_formula_cannot_leave_its_code() -> None:
    formula = _formula("A1", 'IF(B1,"`&lt;img src=x&gt;`",&#10;1)')
    assert _table({"A1": formula}).splitlines()[0] == '| `` =IF(B1,"`<img src=x>`", 1) `` |'


def test_a_text_that_the_format_hides_is_reported() -> None:
    cells: dict[str, str | float] = {
        "A1": f'<c r="A1" s="{HIDDEN}" t="inlineStr"><is><t>secret</t></is></c>'
    }
    markdown, findings = _convert(
        make_xlsx({"Data": sheet_xml(cells)}, parts={"xl/styles.xml": STYLES})
    )
    assert "| secret |" in markdown
    assert findings == [
        "Cells in a format that is not supported: 1, for example `Data!A1`. source.md has the "
        "plain value."
    ]


def test_an_unknown_number_format_is_reported() -> None:
    data = make_xlsx(
        {"Data": sheet_xml({"A1": _styled("A1", FRACTION, 0.5), "B1": 2})},
        parts={"xl/styles.xml": STYLES},
    )
    markdown, findings = _convert(data)
    assert "| 0.5 | 2 |" in markdown
    assert findings == [
        "Cells in a format that is not supported: 1, for example `Data!A1`. source.md has the "
        "plain value."
    ]


def test_hidden_content_is_included_and_reported() -> None:
    cells: dict[str, str | float] = {"A1": "Name", "B1": "Id", "A2": "app-01", "B2": 1}
    columns = '<cols><col min="2" max="4" hidden="1"/></cols>'
    sheet = sheet_xml(cells, rows={2: 'hidden="1"', 1: 'hidden="0"'})
    sheet = sheet.replace("<sheetData>", f"{columns}<sheetData>")
    states = {"Old `data`": "hidden", "Secret": "veryHidden"}
    markdown, findings = _convert(
        make_xlsx({"Data": sheet, **dict.fromkeys(states, sheet_xml({"A1": "x"}))}, states=states)
    )
    assert "| app-01 | 1 |" in markdown
    assert "\n\n## Secret\n\n*This sheet is hidden in the Excel file.*\n\n| x |" in markdown
    assert markdown.count("This sheet is hidden") == len(states)
    assert findings == [
        "Hidden sheets are included: `Old 'data'`, `Secret`",
        "Hidden rows and columns are included: `Data` (1 row(s), 1 column(s))",
    ]


def _string(reference: str, index: int) -> str:
    """A cell with a text that sheets share."""
    return f'<c r="{reference}" t="s"><v>{index}</v></c>'


def _file_with_hidden_sheets() -> bytes:
    """`Data` uses one text together with a hidden sheet."""
    strings = "".join(f"<si><t>{text}</t></si>" for text in ("Name", "Salary", "Sa\u2060lly"))
    return make_xlsx(
        {
            "Data": sheet_xml({"A1": _string("A1", 0), "B1": 1}),
            "Pay": sheet_xml(
                {"A1": _string("A1", 0), "B1": _string("B1", 1), "A2": "in\u2060line"}
            ),
            "Secret": sheet_xml(
                {"A1": _string("A1", 2)},
                more="<headerFooter><oddHeader>Private</oddHeader></headerFooter>",
            ),
            "Empty": sheet_xml({}),
        },
        states={"Pay": "hidden", "Secret": "veryHidden", "Empty": "hidden"},
        parts={"xl/sharedStrings.xml": excel_xml("sst", strings)},
    )


def test_hidden_sheets_can_be_left_out() -> None:
    """The report must not show the words of these sheets either."""
    data = _file_with_hidden_sheets()
    assert hidden_sheet_names(data) == ["Pay", "Secret"]
    markdown, findings = _convert(data, skip_hidden_sheets=True)
    assert markdown == "## Data\n\n| Name | 1 |\n| --- | --- |"
    assert findings == ["Hidden sheets are left out: `Pay`, `Secret`"]
    assert len(_convert(data)[1]) > len(findings)


def test_the_check_for_hidden_sheets_reads_no_texts_without_one() -> None:
    """A large file has many texts, and reading them takes seconds."""
    parts: dict[str, str | bytes] = {"xl/sharedStrings.xml": "<damaged"}
    data = make_xlsx({"Data": sheet_xml({"A1": _string("A1", 0)})}, parts=parts)
    assert hidden_sheet_names(data) == []
    with pytest.raises(ExportError, match="Cannot convert"):
        _convert(data)


def test_a_lost_text_is_reported_without_the_hidden_sheets_too() -> None:
    strings = "<si><t>Name</t></si><si><t>lost</t></si>"
    data = make_xlsx(
        {"Data": sheet_xml({"A1": _string("A1", 0)}), "Old": sheet_xml({"A1": 1})},
        states={"Old": "hidden"},
        parts={"xl/sharedStrings.xml": excel_xml("sst", strings)},
    )
    _, findings = _convert(data, skip_hidden_sheets=True)
    assert "`lost`" in findings[-1]


def test_a_file_with_text_only_in_hidden_sheets_fails_without_them() -> None:
    sheets = {"Data": sheet_xml({}), "Old": sheet_xml({"A1": 1})}
    data = make_xlsx(sheets, states={"Old": "hidden"})
    with pytest.raises(ExportError, match="Only the hidden sheets have text"):
        _convert(data, skip_hidden_sheets=True)


def test_what_a_table_does_not_show_is_reported() -> None:
    cells: dict[str, str | float] = {
        "A1": "Test",
        "B1": "Level 1",
        "C1": "Status",
        "A2": "app-01",
        "B2": _styled("B2", FILLED),
        "C2": "open",
        "D2": _styled("D2", FILLED),  # outside the table
        "A3": _styled("A3", FILLED),  # a coloured line without any value
        "A4": "Total",
        "B4": _styled("B4", FILLED),
    }
    more = (
        '<mergeCells><mergeCell ref="A4:B4"/></mergeCells>'
        '<headerFooter><oddHeader>&amp;L&amp;"Arial,Bold"&amp;12Internal use&amp;R&amp;P'
        "</oddHeader>"
        "<oddFooter>&amp;CPage &amp;P of &amp;N</oddFooter></headerFooter>"
    )
    box = "<xdr:sp><xdr:txBody><a:p><a:r><a:t>{}</a:t></a:r></a:p></xdr:txBody></xdr:sp>"
    parts: dict[str, str | bytes] = {
        "xl/styles.xml": STYLES,
        SHEET_LINKS: relationships(
            {"1-drawing": "../drawings/drawing1.xml", "1-comments": "../comments1.xml"}
        ),
        "xl/comments1.xml": excel_xml(
            "comments", "<commentList><comment/><comment/></commentList>"
        ),
        "xl/drawings/drawing1.xml": excel_xml(
            "xdr:wsDr",
            f"<xdr:pic/>{box.format('- see | wiki')}{box.format(' ')}<mc:AlternateContent>"
            f"<mc:Choice>{box.format('Legend')}</mc:Choice>"
            f"<mc:Fallback>{box.format('Legend')}</mc:Fallback></mc:AlternateContent>",
        ),
        "xl/charts/chart1.xml": "<a/>",
        "docMetadata/LabelInfo.xml": '<l><label id="{A}" enabled="1"/></l>',
    }
    data = make_xlsx({"Data": sheet_xml(cells, more=more)}, parts=parts)
    markdown, findings = _convert(data)
    assert markdown.endswith("| Total |  |  |\n\n\\- see \\| wiki\n\nLegend")
    assert findings == [
        "Sensitivity label of the file: `a` (the file has no name for it). source.md does not "
        "have it.",
        "Page header or footer text is not in source.md: `Internal use`",
        "Page header or footer text is not in source.md: `Page of`",
        "Comments: 2. They are not copied.",
        "Cells with a colour but without a value: 1, for example `Data!B2`. The colour can have a "
        "meaning.",
        "Not converted: charts (1), images (1)",
        "Merged cells: 1. The value is repeated down merged rows. Cells merged across columns are "
        "followed by empty cells.",
        "Text boxes: 2. Their text is below the table of the sheet.",
    ]


def test_the_objects_of_a_sheet_without_text_are_reported() -> None:
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships(
            {"1-drawing": "../drawings/drawing1.xml", "1-comments": "../comments1.xml"}
        ),
        "xl/drawings/drawing1.xml": excel_xml("wsDr", "<pic/>"),
        "xl/comments1.xml": excel_xml("comments", "<commentList><comment/></commentList>"),
    }
    sheets = {"Screenshot": sheet_xml({}), "Data": sheet_xml({"A1": "Name", "B1": "Cost"})}
    markdown, findings = _convert(make_xlsx(sheets, states={"Screenshot": "hidden"}, parts=parts))
    assert markdown.startswith("## Data")
    assert findings == ["Comments: 1. They are not copied.", "Not converted: images (1)"]


def test_a_huge_merged_area_takes_no_time() -> None:
    """A loop over the area instead of its rows never ends here."""
    last = f"XFD{10**15}"
    more = f'<mergeCells><mergeCell ref="A1:{last}"/></mergeCells>'
    cells: dict[str, str | float] = {"A1": "a", "B1": "b", "A2": _styled("A2", FILLED), last: 1}
    assert _table(cells, more=more) == "| a |\n| --- |"


def test_half_a_character_does_not_stop_the_save() -> None:
    table = _table({"A1": "_xD83D__xDE00_", "B1": "a_xD83D_b"})
    assert table.startswith("| \U0001f600 | a\ufffdb |")
    table.encode("utf-8")


def test_missing_words_are_reported() -> None:
    strings = excel_xml("sst", "<si><t>used*text</t></si><si><t>forgotten</t></si>")
    data = make_xlsx(
        {"Data": sheet_xml({"A1": '<c r="A1" t="s"><v>0</v></c>'})},
        parts={"xl/sharedStrings.xml": strings},
    )
    assert _convert(data)[1] == [
        "Words or numbers that are not in the Markdown file: 1, for example `forgotten`"
    ]


def test_a_large_file_is_reported() -> None:
    markdown, findings = _convert(make_xlsx({"Data": sheet_xml({"A1": "word " * 30_000})}))
    assert findings == [
        f"source.md is large: {len(markdown)} characters. An AI agent can read only a part of it "
        "at a time."
    ]


TEXT = '<c r="{}" t="s"><v>0</v></c>'


@pytest.mark.parametrize(
    "sheet",
    [
        sheet_xml({f"A{row}": TEXT.format(f"A{row}") for row in range(1, 30)}),
        sheet_xml(
            {"A1": TEXT.format("A1"), **{f"B{row}": 1 for row in range(1, 30)}},
            more='<mergeCells><mergeCell ref="A1:A1048576"/></mergeCells>',
        ),
        sheet_xml(
            {f"A{row}": 1 for row in range(1, 30)},
            more='<hyperlinks><hyperlink ref="A1:A30" r:id="1-hyperlink"/></hyperlinks>',
        ),
        # The table has a cell for each row and column, also when almost all are empty.
        sheet_xml(
            {
                f"{chr(ord('A') + row // 26)}{chr(ord('A') + row % 26)}{row}": 1
                for row in range(1, 90)
            }
        ),
    ],
)
def test_a_small_file_with_a_huge_result_fails(monkeypatch: pytest.MonkeyPatch, sheet: str) -> None:
    parts: dict[str, str | bytes] = {
        "xl/sharedStrings.xml": excel_xml("sst", f"<si><t>{'a' * 1000}</t></si>"),
        SHEET_LINKS: relationships({"1-hyperlink": f"https://example.com/{'a' * 1000}"}),
    }
    data = make_xlsx({"Data": sheet}, parts=parts)
    _convert(data)
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 20_000)
    with pytest.raises(ExportError, match="too large to convert"):
        _convert(data)


def test_a_small_file_with_many_large_areas_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 100_000)
    merged = "".join('<mergeCell ref="A2:A1048576"/>' for _ in range(1000))
    sheet = sheet_xml(
        {"A1": "x", **{f"B{row}": 1 for row in range(1, 100)}},
        more=f"<mergeCells>{merged}</mergeCells>",
    )
    with pytest.raises(ExportError, match="too large to convert"):
        _convert(make_xlsx({"Data": sheet}))


def test_a_text_box_that_many_sheets_repeat_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    box = f"<xdr:sp><a:p><a:t>{'a' * 10_000}</a:t></a:p></xdr:sp>"
    links = {f"{number}-worksheet": "worksheets/sheet1.xml" for number in range(1, 101)}
    parts: dict[str, str | bytes] = {
        "xl/_rels/workbook.xml.rels": relationships(links),
        SHEET_LINKS: relationships({"1-drawing": "../drawings/drawing1.xml"}),
        "xl/drawings/drawing1.xml": excel_xml("xdr:wsDr", box),
    }
    data = make_xlsx({f"S{number}": sheet_xml({}) for number in range(1, 101)}, parts=parts)
    _convert(data)
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 200_000)
    with pytest.raises(ExportError, match="too large to convert"):
        _convert(data)


def test_many_merged_areas_over_coloured_cells_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    cells: dict[str, str | float] = {"A1": "x", "A2": f'<c s="{FILLED}"/>' * 500}
    merged = "".join('<mergeCell ref="ZZ1:ZZ9"/>' for _ in range(1000))
    sheet = sheet_xml(cells, more=f"<mergeCells>{merged}</mergeCells>")
    data = make_xlsx({"Data": sheet}, parts={"xl/styles.xml": STYLES})
    _convert(data)
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 100_000)
    with pytest.raises(ExportError, match="too large to convert"):
        _convert(data)


@pytest.mark.parametrize("shared", ["sheet", "drawing"])
def test_a_large_part_that_many_sheets_use_fails(
    monkeypatch: pytest.MonkeyPatch, shared: str
) -> None:
    space = f"<!--{'a' * 10_000}-->"
    parts: dict[str, str | bytes] = {
        SHEET_LINKS: relationships({"1-drawing": "../drawings/drawing1.xml"}),
        "xl/drawings/drawing1.xml": excel_xml("xdr:wsDr", space if shared == "drawing" else ""),
        "xl/_rels/workbook.xml.rels": relationships(
            {f"{number}-worksheet": "worksheets/sheet1.xml" for number in range(1, 101)}
        ),
    }
    sheet = sheet_xml({"A1": 1}, more=space if shared == "sheet" else "")
    sheets = dict.fromkeys((f"S{number}" for number in range(1, 101)), sheet_xml({}))
    data = make_xlsx({**sheets, "S1": sheet}, parts=parts)
    _convert(data)
    monkeypatch.setattr(office_archive, "MAX_UNPACKED_BYTES", 200_000)
    with pytest.raises(ExportError, match="too large to convert"):
        _convert(data)


def test_hidden_columns_can_overlap() -> None:
    columns = "".join(
        f'<col min="{first}" max="{last}" hidden="1"/>'
        for first, last in ((5, 5), (2, 9), (3, 3), (11, 12))
    )
    cells: dict[str, str | float] = {f"{letter}1": 1 for letter in "ABCDEFGHIJK"}
    data = make_xlsx({"Data": sheet_xml(cells, more=f"<cols>{columns}</cols>")})
    assert _convert(data)[1] == [
        "Hidden rows and columns are included: `Data` (0 row(s), 9 column(s))"
    ]


def test_the_kinds_of_the_findings() -> None:
    cells: dict[str, str | float] = {"A1": _formula("A1", "1+1", "<v>2</v>"), "B1": "x"}
    data = make_xlsx({"Data": sheet_xml(cells)}, states={"Data": "hidden"})
    _, findings = convert_office_file(data, ".xlsx", Path("unused"), PREFIX)
    assert [finding.kind for finding in findings] == [FindingKind.CHECK, FindingKind.CHANGED]


def test_the_name_of_a_part_can_differ_in_case() -> None:
    cells: dict[str, str | float] = {"A1": _styled("A1", DATE, 46082)}
    data = make_xlsx({"Data": sheet_xml(cells)}, parts={"xl/Styles.xml": STYLES})
    assert "| 2026-03-01 |" in _convert(data)[0]
    parts: dict[str, str | bytes] = {"xl/styles.xml": STYLES, "xl/STYLES.xml": "<other/>"}
    assert "| 2026-03-01 |" in _convert(make_xlsx({"Data": sheet_xml(cells)}, parts=parts))[0]


def test_the_strict_format_of_excel() -> None:
    old = "http://schemas.openxmlformats.org/"
    strict = "http://purl.oclc.org/ooxml/"
    sheet = sheet_xml({"A1": "Name"}).replace(old, strict)
    assert "| Name |" in _convert(make_xlsx({"Data": sheet}))[0]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"just text", "password"),
        (make_xlsx({}, parts={"_rels/.rels": relationships({})}), "no Excel workbook"),
        (make_xlsx({"Data": sheet_xml({})}), "no text"),
        (make_xlsx({"Data": "<worksheet>"}), "Cannot convert"),
        (make_xlsx({"Data": sheet_xml({"A1": '<c r="A1" t="s"><v>5</v></c>'})}), "Cannot convert"),
        (
            make_xlsx(
                {"Data": sheet_xml({"A1": "x"})}, parts={"xl/_rels/workbook.xml.rels": "<a/>"}
            ),
            "sheet `Data` is missing",
        ),
        (
            make_xlsx(
                {"Data": sheet_xml({"A1": "x"})},
                parts={SHEET_LINKS: relationships({"1-comments": "../comments1.xml"})},
            ),
            "part `xl/comments1.xml` is missing",
        ),
    ],
)
def test_unreadable_files_fail(data: bytes, message: str) -> None:
    with pytest.raises(ExportError, match=message):
        _convert(data)


def test_a_private_character_does_not_undo_an_escape() -> None:
    stand_in = mark_typed("<")
    markdown, _ = _convert(make_xlsx({"Data": sheet_xml({"A1": f"\\{stand_in}img src=x&gt;"})}))
    assert f"| \\{stand_in}img src=x> |" in markdown
