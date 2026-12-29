"""Turns each sheet of an Excel file into a Markdown table, and reports what a table cannot show."""

import re
import zipfile
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from functools import cached_property, lru_cache
from itertools import accumulate, groupby
from operator import itemgetter
from typing import NamedTuple
from urllib.parse import quote

from lxml import etree

from docvendor.adapters.markdown_utils import (
    HTML_START_PART,
    LINK_TARGET_START_PART,
    inline_code,
    split_hidden,
    split_inline_code,
)
from docvendor.adapters.sources.local import office_archive
from docvendor.adapters.sources.local.excel_formats import (
    CellStyles,
    changes_text,
    is_struck,
    plain_number,
    shown_number,
)
from docvendor.adapters.sources.local.office_archive import (
    XML_TRUE,
    count_objects,
    linked_parts,
    main_part,
    open_archive,
    part_size,
    read_part,
    sensitivity_labels,
    unconverted_objects,
)
from docvendor.adapters.sources.local.unseen_text import removed_character_checks
from docvendor.domain.errors import ExportError
from docvendor.domain.models import Finding, FindingKind

type _Area = tuple[int, int, int, int]  # first row, first column, last row, last column

_HIDDEN_SHEET_MARK = "*This sheet is hidden in the Excel file.*"
_LARGE_TEXT = 100_000  # characters; AI tools read a file only up to a limit near this size
_WINDOWS_EPOCH = datetime(1899, 12, 30)  # noqa: DTZ001 - Excel has no time zones
_OLD_MAC_EPOCH = datetime(1904, 1, 1)  # noqa: DTZ001
_NO_MARKS = ("", "")
_STRUCK = ("~~", "~~")
_REFERENCE_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
_ESCAPED_CHARACTER_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
# What Markdown or its table does not show as text. An underscore inside a word is only text.
_MARK_RE = re.compile(
    rf"""
    \\(?=[!-/:-@\[-`{{-~\s]|\Z)  # before a line break or a mark, it would change its meaning
    | [`*|] | ~(?=~) | (?<=~)~ | (?<![^\W_])_ | _(?![^\W_])
    | &(?=\#?\w+;) | {HTML_START_PART} | {LINK_TARGET_START_PART}
    """,
    re.VERBOSE,
)
_BRACKET_RE = re.compile(r"[\[\]]")
# The start of a heading, a quote, a list, a line or a code block, or of `[label]: address`.
_BLOCK_MARK_RE = re.compile(r"\A(?=[#>+=-]|~~~|\[(?:\\.|[^\[\]\\])*\]:)")
_CLOSING_MARK_RE = re.compile(r"(?:(?<=\s)|\A)(?=#+\Z)")
_LINK_FORMULA_RE = re.compile(
    r'\s*HYPERLINK\(\s*"((?:[^"]|"")+)"\s*(?:,\s*"((?:[^"]|"")*)"\s*)?\)\s*', re.IGNORECASE
)
_ADDRESS_MARK_RE = re.compile(r"[\s\x00-\x1f\x7f()<>|`]")
_PAGE_CODE_RE = re.compile(r'&(?:"[^"]*"|K[0-9A-Fa-f]{6}|\d+|[A-Za-z])')


def hidden_sheet_names(data: bytes) -> list[str]:
    """The hidden sheets that have text, also those that Excel does not list under "Unhide"."""
    with open_archive(data) as archive:
        sheets = _Workbook(archive).sheets(only_hidden=True)
        return [sheet.name for sheet in sheets if sheet.has_text]


def convert_excel(
    data: bytes, *, skip_hidden_sheets: bool = False
) -> tuple[str, list[Finding], str]:
    """Return the Markdown, the findings, and the text that the Markdown should contain.

    Nothing of a sheet that is left out is in them, except its name in the findings.
    """
    with open_archive(data) as archive:
        workbook = _Workbook(archive)
        # Before the sheets: the XML of both at the same time needs much more memory.
        _ = workbook._strings
        sheets = list(workbook.sheets())
        left_out = [sheet for sheet in sheets if sheet.is_hidden] if skip_hidden_sheets else []
        sheets = [sheet for sheet in sheets if sheet not in left_out]
        written = [sheet for sheet in sheets if sheet.has_text]
        if not written and any(sheet.has_text for sheet in left_out):
            raise ExportError("Only the hidden sheets have text, and they are left out")
        markdown = "\n\n".join(sheet.markdown() for sheet in written)
        checks = [*sensitivity_labels(archive), *_checks(sheets, left_out)]
        objects = count_objects(archive)
        text = workbook.text(sheets, left_out)
    if images := sum(sheet.images for sheet in sheets):
        objects["images"] = images
    checks += unconverted_objects(objects)
    other_texts = [text for sheet in sheets for text in sheet.other_texts]
    checks += removed_character_checks("\n".join([text, *other_texts]))
    if len(markdown) > _LARGE_TEXT:
        checks.append(
            f"source.md is large: {len(markdown)} characters. An AI agent can read only a part of "
            "it at a time."
        )
    findings = [
        *(Finding(FindingKind.CHECK, text) for text in checks),
        *(Finding(FindingKind.CHANGED, text) for text in _changes(sheets)),
    ]
    marks = [_HIDDEN_SHEET_MARK for sheet in written if sheet.is_hidden]
    return markdown, findings, "\n".join([text, *marks])


class _SharedText(NamedTuple):
    plain: str
    markdown: str
    struck_runs: str | None  # for a cell that is struck through, when the text has several parts


def _shared_text(item: etree._Element) -> _SharedText:
    has_runs = item.find("{*}r") is not None
    struck_runs = _rich_text(item, is_struck=True) if has_runs else None
    return _SharedText(_plain_text(item), _rich_text(item), struck_runs)


class _Workbook:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        name, root = main_part(archive, "Excel", "workbook")
        self._archive = archive
        self._root = root
        self._work = 0
        self._used_parts: set[str] = set()
        self._links = linked_parts(archive, name)
        parts = dict(self._links.values())
        self._strings_part = parts.get("sharedStrings")
        self.styles = CellStyles(_linked_part(archive, parts.get("styles")))
        properties = root.find("{*}workbookPr")
        is_old_mac = properties is not None and properties.get("date1904") in XML_TRUE
        self.epoch = _OLD_MAC_EPOCH if is_old_mac else _WINDOWS_EPOCH

    @cached_property
    def _strings(self) -> list[_SharedText]:
        """Read only when a cell needs one: a large file has many."""
        root = _linked_part(self._archive, self._strings_part)
        return [] if root is None else [_shared_text(item) for item in root.iterfind("{*}si")]

    def string(self, index: int, *, is_struck: bool) -> str:
        text = self._strings[index]
        if not is_struck:
            return text.markdown
        return _struck(text.markdown) if text.struck_runs is None else text.struck_runs

    def text(self, sheets: list[_Sheet], left_out: list[_Sheet]) -> str:
        """The texts that sheets share, without those that only the sheets in `left_out` use."""
        private = set[int]().union(*(sheet.strings for sheet in left_out))
        private.difference_update(*(sheet.strings for sheet in sheets))
        return "\n".join(
            text.plain for index, text in enumerate(self._strings) if index not in private
        )

    def add_work(self, amount: int) -> None:
        """Count characters and visited cells.

        It stops a small file that repeats a large text or area, before that takes all memory or
        hours.
        """
        self._work += amount
        if self._work > office_archive.MAX_UNPACKED_BYTES:
            raise ExportError("The sheets are too large to convert")

    def _count_part(self, name: str) -> None:
        """A small file can use the same large part for many sheets."""
        if name in self._used_parts:
            self.add_work(part_size(self._archive, name))
        self._used_parts.add(name)

    def sheets(self, *, only_hidden: bool = False) -> Iterator[_Sheet]:
        for item in self._root.iterfind("{*}sheets/{*}sheet"):
            is_hidden = item.get("state", "visible") != "visible"
            if only_hidden and not is_hidden:
                continue
            kind, part = self._links.get(_link_id(item), ("worksheet", ""))
            if kind != "worksheet":
                continue  # a sheet that is only a chart
            self._count_part(part)
            root = read_part(self._archive, part)
            name = item.get("name", "")
            if root is None:
                raise ExportError(f"The sheet {inline_code(name)} is missing in the file")
            sheet = _Sheet(self, name, is_hidden=is_hidden)
            links = linked_parts(self._archive, part)
            sheet.read(root, links)
            del root  # it is large, and the next sheet needs the memory
            for kind, target in links.values():
                if kind not in ("comments", "drawing"):
                    continue
                self._count_part(target)
                if (linked := _linked_part(self._archive, target)) is not None:
                    sheet.read_linked(linked, linked_parts(self._archive, target))
            yield sheet


class _Sheet:
    def __init__(self, workbook: _Workbook, name: str, *, is_hidden: bool) -> None:
        self._workbook = workbook
        self.name = name
        self.is_hidden = is_hidden
        self.rows: dict[int, dict[int, str]] = {}  # the Markdown of each cell with a value
        self.coloured: dict[int, set[int]] = defaultdict(set)  # cells without a value
        self._sorted_rows: list[int] = []
        self.boxes: list[str] = []
        self.strings: set[int] = set()  # the texts of the workbook that its cells use
        self.other_texts: list[str] = []  # those that a cell has itself
        self.page_texts: list[str] = []
        self.formulas_without_result: list[str] = []
        self.formula_links: list[str] = []
        self.unknown_formats: list[str] = []
        self.saved_as_error: list[str] = []
        self.lost_links: list[str] = []
        self._linked: set[tuple[int, int]] = set()
        self._shared_formulas: dict[str, str] = {}
        self.formulas = self.merged = self.comments = self.images = 0
        self.hidden_rows = self.hidden_columns = 0

    @property
    def has_text(self) -> bool:
        return bool(self.rows or self.boxes)

    def read(self, root: etree._Element, links: dict[str, tuple[str, str]]) -> None:
        hidden_rows = []
        number = 0
        for row in root.iterfind("{*}sheetData/{*}row"):
            number = int(row.get("r", number + 1))
            self._read_row(row, number)
            if row.get("hidden") in XML_TRUE:
                hidden_rows.append(number)
        self._sorted_rows = sorted(self.rows)
        for link in root.iterfind("{*}hyperlinks/{*}hyperlink"):
            _, address = links.get(_link_id(link), ("", ""))
            if address:
                part = link.get("location", "")  # Excel splits an address at `#`
                address = f"{address}#{part}" if part and "#" not in address else address
                self._add_link(_area(link.get("ref", "")), address)
        for merged in root.iterfind("{*}mergeCells/{*}mergeCell"):
            self.merged += 1
            self._repeat_merged_value(_area(merged.get("ref", "")))
        self.rows = {number: cells for number, cells in self.rows.items() if cells}
        self.coloured = {row: cells for row, cells in self.coloured.items() if row in self.rows}

        self.hidden_rows = sum(number in self.rows for number in hidden_rows)
        hidden = sorted(
            (int(column.get("min", "0")), int(column.get("max", "0")))
            for column in root.iterfind("{*}cols/{*}col")
            if column.get("hidden") in XML_TRUE
        )
        firsts = [first for first, _ in hidden]
        lasts = [0, *accumulate((last for _, last in hidden), max)]
        self.hidden_columns = sum(
            column <= lasts[bisect_right(firsts, column)] for column in self._columns()
        )
        for part in root.iterfind("{*}headerFooter/*"):
            text = " ".join(_PAGE_CODE_RE.sub(" ", part.text or "").split())
            if any(character.isalpha() for character in text):  # not only a page number
                self.page_texts.append(text)

    def read_linked(self, root: etree._Element, links: dict[str, tuple[str, str]]) -> None:
        """Read the comments or the drawing of the sheet."""
        self.comments += sum(1 for _ in root.iter("{*}comment"))
        for item in root.iter("{*}pic", "{*}sp", "{*}hlinkClick"):
            if next(item.iterancestors("{*}Fallback"), None) is not None:
                continue  # Excel saves some shapes twice
            kind = etree.QName(item).localname
            if kind == "pic":
                self.images += 1
            elif kind == "hlinkClick":
                _, address = links.get(_link_id(item), ("", ""))
                if address and not address.startswith("#"):
                    self.lost_links.append(address)
            elif text := _one_line(_escaped("\n".join(_paragraphs(item)))):
                self._workbook.add_work(len(text))
                self.boxes.append(text)

    def markdown(self) -> str:
        """The lines above the table with one value are titles, and the next line is its header."""
        name = _CLOSING_MARK_RE.sub(r"\\", _one_line(_escaped(self.name)))
        blocks = [f"## {name}", *([_HIDDEN_SHEET_MARK] if self.is_hidden else [])]
        numbers = sorted(self.rows)
        if any(len(cells) > 1 for cells in self.rows.values()):
            header = next(i for i, number in enumerate(numbers) if len(self.rows[number]) > 1)
            for number in numbers[:header]:
                blocks += map(_paragraph, self.rows[number].values())
            numbers = numbers[header:]
        if numbers:
            blocks.append("\n".join(self._table(numbers)))
        return "\n\n".join([*blocks, *map(_paragraph, self.boxes)])

    def coloured_cells(self) -> list[str]:
        """Cells of the table that have a colour but no value."""
        columns = self._columns()
        return [
            _reference(row, column)
            for row in sorted(self.rows)
            for column in sorted(self.coloured.get(row, set()) & columns)
        ]

    def _columns(self) -> set[int]:
        return {column for cells in self.rows.values() for column in cells}

    def _table(self, numbers: list[int]) -> Iterator[str]:
        columns = sorted({column for number in numbers for column in self.rows[number]})
        self._workbook.add_work(len(numbers) * len(columns) * len(" | "))
        previous = numbers[0]
        for number in numbers:
            if number > previous + 1:
                yield _table_row("" for _ in columns)  # it can separate two tables
            yield _table_row(self.rows[number].get(column, "") for column in columns)
            if number == numbers[0]:
                yield _table_row("---" for _ in columns)
            previous = number

    def _read_row(self, row: etree._Element, number: int) -> None:
        cells = self.rows.setdefault(number, {})
        column = 0
        for cell in row.iterfind("{*}c"):
            reference = cell.get("r")
            column = _position(reference)[1] if reference else column + 1
            if text := self._cell_text(cell, number, column):
                self._put(cells, column, text)
            elif self._workbook.styles.is_filled(cell):
                self.coloured[number].add(column)

    def _put(self, cells: dict[int, str], column: int, text: str) -> None:
        self._workbook.add_work(len(text))
        cells[column] = text

    def _cell_text(self, cell: etree._Element, number: int, column: int) -> str:
        reference = _reference(number, column)
        text = self._value(cell, reference)
        formula = cell.find("{*}f")
        if formula is None:
            return text
        self.formulas += 1
        # Only the first cell of a shared formula has its text.
        shared = formula.get("si", "")
        source = formula.text or self._shared_formulas.get(shared, "")
        if shared:
            self._shared_formulas[shared] = source
        address, name, is_unknown = _link_formula(source)
        if address:
            self._linked.add((number, column))
            return _link(text or _one_line(_escaped(name or address)), address)
        if is_unknown:
            self.formula_links.append(reference)
        # The format can hide the result. An empty text is a result too, and has a type.
        result = cell.find("{*}v")
        if result is not None and (result.text or cell.get("t") == "str"):
            return text
        self.formulas_without_result.append(reference)
        return _formula(formula.text or "...")

    def _value(self, cell: etree._Element, reference: str) -> str:
        """The Markdown of the value, without the formula of the cell."""
        kind = cell.get("t", "n")
        value = cell.findtext("{*}v") or ""
        styles = self._workbook.styles
        is_struck = styles.is_struck(cell)
        item = cell.find("{*}is") if kind == "inlineStr" else None
        if item is not None:
            self.other_texts.append(_plain_text(item))
            text = _rich_text(item, is_struck=is_struck)
        elif kind == "s" and value:
            self.strings.add(int(value))
            text = self._workbook.string(int(value), is_struck=is_struck)
        else:
            text = _one_line(_escaped(self._shown(cell, value, reference))) if value else ""
            text = _struck(text) if is_struck else text
        is_text = kind in ("inlineStr", "s", "str")
        if text and is_text and changes_text(styles.number_format(cell)):
            self.unknown_formats.append(reference)
        return text

    def _shown(self, cell: etree._Element, value: str, reference: str) -> str:
        kind = cell.get("t", "n")
        if kind == "b":
            return "TRUE" if value in XML_TRUE else "FALSE"
        if kind == "e" and cell.get("vm"):
            self.saved_as_error.append(reference)
        if kind != "n":
            text = _unescaped(value)
            self.other_texts.append(text)
            return text
        number = float(value)
        text = shown_number(number, self._workbook.styles.number_format(cell), self._workbook.epoch)
        if text is None:
            self.unknown_formats.append(reference)
            return plain_number(number)
        return text

    def _add_link(self, area: _Area, address: str) -> None:
        if address.startswith("#"):
            return  # a place in the file
        self._workbook.add_work(len(address))
        places = self._places(area)
        if not places:
            self.lost_links.append(address)
        for place in places:
            if place not in self._linked:  # the link of a formula wins
                self._linked.add(place)
                number, column = place
                self._put(self.rows[number], column, _link(self.rows[number][column], address))

    def _repeat_merged_value(self, area: _Area) -> None:
        """Excel shows only the first cell. The others can still hold an old value."""
        top, left, bottom, right = area
        value = self.rows.get(top, {}).get(left)
        for number, column in self._places(area):
            if (number, column) != (top, left):
                del self.rows[number][column]
        for number in self._numbers(top, bottom):
            if number in self.coloured:
                self._workbook.add_work(len(self.coloured[number]))
                self.coloured[number] -= {c for c in self.coloured[number] if left <= c <= right}
            if value and self.rows[number]:
                self._put(self.rows[number], left, value)

    def _places(self, area: _Area) -> list[tuple[int, int]]:
        """The cells with a value in `area`."""
        top, left, bottom, right = area
        numbers = self._numbers(top, bottom)
        self._workbook.add_work(sum(len(self.rows[number]) + 1 for number in numbers))
        return [
            (number, column)
            for number in numbers
            for column in self.rows[number]
            if left <= column <= right
        ]

    def _numbers(self, first: int, last: int) -> list[int]:
        """The rows of the file from `first` to `last`. An area can be a million rows long."""
        return self._sorted_rows[
            bisect_left(self._sorted_rows, first) : bisect_right(self._sorted_rows, last)
        ]


def _checks(sheets: list[_Sheet], left_out: list[_Sheet]) -> Iterator[str]:
    for text in dict.fromkeys(text for sheet in sheets for text in sheet.page_texts):
        yield f"Page header or footer text is not in source.md: {inline_code(text)}"
    for found, state in ((sheets, "included"), (left_out, "left out")):
        if hidden := [inline_code(s.name) for s in found if s.is_hidden and s.has_text]:
            yield f"Hidden sheets are {state}: {', '.join(hidden)}"
    if parts := [
        f"{inline_code(sheet.name)} ({sheet.hidden_rows} row(s), {sheet.hidden_columns} column(s))"
        for sheet in sheets
        if sheet.hidden_rows or sheet.hidden_columns
    ]:
        yield f"Hidden rows and columns are included: {', '.join(parts)}"
    if found := _examples(sheets, lambda sheet: sheet.formulas_without_result):
        yield (
            f"Formulas without a saved result: {found}. source.md has the formula. Open the file "
            "in Excel and save it to get the results."
        )
    if found := _examples(sheets, lambda sheet: sheet.formula_links):
        yield (
            f"Links whose address is the result of a formula: {found}. source.md has only their "
            "text."
        )
    if found := _examples(sheets, lambda sheet: sheet.unknown_formats):
        yield f"Cells in a format that is not supported: {found}. source.md has the plain value."
    if found := _examples(sheets, lambda sheet: sheet.saved_as_error):
        yield (
            "Cells that the file saves as an error, but that can show something else in Excel, "
            f"such as a picture: {found}"
        )
    if links := [address for sheet in sheets for address in sheet.lost_links]:
        yield (
            f"Links of text boxes, pictures and empty cells: {len(links)}, for example "
            f"{inline_code(links[0])}. source.md does not have them."
        )
    if comments := sum(sheet.comments for sheet in sheets):
        yield f"Comments: {comments}. They are not copied."
    if found := _examples(sheets, _Sheet.coloured_cells):
        yield f"Cells with a colour but without a value: {found}. The colour can have a meaning."


def _examples(sheets: list[_Sheet], cells: Callable[[_Sheet], list[str]]) -> str:
    """How many cells there are, and the first one. Empty when there is none."""
    places = [(sheet.name, found) for sheet in sheets if (found := cells(sheet))]
    if not places:
        return ""
    name, found = places[0]
    count = sum(len(found) for _, found in places)
    return f"{count}, for example {inline_code(f'{name}!{found[0]}')}"


def _changes(sheets: list[_Sheet]) -> Iterator[str]:
    if merged := sum(sheet.merged for sheet in sheets):
        yield (
            f"Merged cells: {merged}. The value is repeated down merged rows. Cells merged across "
            "columns are followed by empty cells."
        )
    if boxes := sum(len(sheet.boxes) for sheet in sheets):
        yield f"Text boxes: {boxes}. Their text is below the table of the sheet."
    if formulas := sum(sheet.formulas for sheet in sheets):
        yield f"Formulas: {formulas}. source.md has their saved results."


def _linked_part(archive: zipfile.ZipFile, name: str | None) -> etree._Element | None:
    """Read a part that something links to. No name means that nothing links to such a part."""
    if name is None:
        return None
    if (root := read_part(archive, name)) is None:
        raise ExportError(f"The part {inline_code(name)} is missing in the file")
    return root


def _link_id(element: etree._Element) -> str:
    """The attribute `r:id`. Its namespace differs between the two Excel formats."""
    return next((str(v) for k, v in element.attrib.items() if str(k).endswith("}id")), "")


def _area(reference: str) -> _Area:
    """The cells of a reference such as `A2:B9`."""
    first, _, last = reference.partition(":")
    return (*_position(first), *_position(last or first))


def _position(reference: str) -> tuple[int, int]:
    found = _REFERENCE_RE.fullmatch(reference)
    if found is None:
        raise ExportError(f"The file has an unknown cell reference: {inline_code(reference)}")
    column = 0
    for letter in found[1]:
        column = column * 26 + ord(letter) - ord("A") + 1
    return int(found[2]), column


def _reference(row: int, column: int) -> str:
    letters = ""
    while column:
        column, letter = divmod(column - 1, 26)
        letters = chr(ord("A") + letter) + letters
    return f"{letters}{row}"


def _unescaped(text: str) -> str:
    """Excel saves a character that XML does not allow as `_x000D_`, for example."""
    text = _ESCAPED_CHARACTER_RE.sub(lambda found: chr(int(found[1], 16)), text)
    # Two such codes can be one character. Half of one cannot be saved.
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _plain_text(item: etree._Element) -> str:
    """The text of a cell or of a part of it, without the reading aid of Japanese text."""
    texts = item.iterfind("{*}t") if item.find("{*}r") is None else item.iterfind("{*}r/{*}t")
    return _unescaped("".join(text.text or "" for text in texts))


def _rich_text(item: etree._Element, *, is_struck: bool = False) -> str:
    """The Markdown of a text. `is_struck` is the font of the cell."""
    parts = []
    runs = [
        (_marks(run, is_cell_struck=is_struck), *split_hidden(_plain_text(run)))
        for run in item.findall("{*}r") or [item]
    ]
    # Between two runs, a run without text would hide that they form a link, for example.
    shown = (run for run in runs if run[1])
    for (start, end), group in groupby(shown, key=itemgetter(0)):
        text = _escaped("".join(text for _, text, _ in group))
        inner = text.strip()
        if inner and start:
            text = text.replace(inner, f"{start}{inner}{end}", 1)
        parts.append(text)
    return _one_line("".join(parts)) + "".join(hidden for *_, hidden in runs)


def _marks(run: etree._Element, *, is_cell_struck: bool) -> tuple[str, str]:
    font = run.find("{*}rPr")
    if font is None:  # it has the font of the cell
        return _STRUCK if is_cell_struck else _NO_MARKS
    if is_struck(font):
        return _STRUCK
    position = font.find("{*}vertAlign")
    raised = "" if position is None else position.get("val", "")
    return {
        "superscript": ("<sup>", "</sup>"),
        "subscript": ("<sub>", "</sub>"),
    }.get(raised, _NO_MARKS)


def _paragraphs(shape: etree._Element) -> Iterator[str]:
    for paragraph in shape.iter("{*}p"):
        yield "".join(part.text or " " for part in paragraph.iter("{*}t", "{*}br"))


def _escaped(text: str) -> str:
    """Escape what would end the cell, or what Markdown would not show as text.

    One pass sees only the text of the file, so it never takes an escape for a backslash. Inline
    code ends in its line, because `<br>` is text in it.
    """
    visible, hidden = split_hidden(text)
    chunks = (
        chunk.replace("|", r"\|") if is_code else _MARK_RE.sub(r"\\\g<0>", chunk)
        for line in visible.splitlines(keepends=True)
        for is_code, chunk in split_inline_code(line)
    )
    return "".join(chunks) + hidden


def _one_line(text: str) -> str:
    lines = (line.strip() for line in text.splitlines())
    return _CONTROL_RE.sub(" ", "<br>".join(filter(None, lines)))


@lru_cache
def _link_formula(source: str) -> tuple[str, str, bool]:
    """The address and the text of a link, and if only Excel can find its address.

    Many cells can share one long formula.
    """
    if link := _LINK_FORMULA_RE.fullmatch(source):
        address, name = ((part or "").replace('""', '"') for part in link.groups())
        return address, name, False
    return "", "", "HYPERLINK(" in source.upper()


def _link(text: str, address: str) -> str:
    if address.startswith("#"):
        return text  # a place in the file
    address = _ADDRESS_MARK_RE.sub(lambda found: quote(found[0]), address.strip())
    address = address.replace("\\", "/")
    if text == address:
        return text
    label = "".join(
        chunk if is_code else _BRACKET_RE.sub(r"\\\g<0>", chunk)
        for is_code, chunk in split_inline_code(text)
    )
    return f"[{label}]({address})"


def _struck(text: str) -> str:
    return f"~~{text}~~" if split_hidden(text)[0] else text


def _formula(source: str) -> str:
    """The formula as inline code. The code ends at a row of as many backticks as it starts with."""
    source, hidden = split_hidden(source)
    text = _CONTROL_RE.sub(" ", source).replace("|", r"\|")
    longest = max(map(len, re.findall("`+", text)), default=0)
    fence = "`" * (longest + 1)
    space = " " if longest else ""
    return f"{fence}{space}={text}{space}{fence}{hidden}"


def _paragraph(text: str) -> str:
    # Inline code has a backslash before each bar, but only a table removes it.
    text = "".join(
        chunk.replace(r"\|", "|") if is_code else chunk
        for is_code, chunk in split_inline_code(text)
    )
    return _BLOCK_MARK_RE.sub(r"\\", text)


def _table_row(cells: Iterable[str]) -> str:
    return f"| {' | '.join(cells)} |"
