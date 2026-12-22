"""Changes a Word file, so that its conversion keeps the meaning, and reports what is lost."""

import io
import posixpath
import re
import zipfile
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath

from lxml import etree
from lxml.builder import ElementMaker

from docvendor.adapters.markdown_utils import escape_literal_text
from docvendor.adapters.sources.local.office_archive import (
    count_objects,
    objects_text,
    open_archive,
    parse_xml,
)
from docvendor.adapters.sources.local.word_styles import WordStyles, property_value
from docvendor.domain.errors import ExportError
from docvendor.domain.models import Finding, FindingKind

_MAX_COLUMNS = 63  # the limit of Word
_MAX_HEADING_LEVEL = 6  # the limit of Markdown
_CELL_SEPARATOR = " / "
_EXAMPLE_LENGTH = 40
_HEADING_MARK_RE = re.compile(r"\A(\s*)(?=#{1,6}(?:\s|\Z))")
_OBJECTS = ("{*}drawing", "{*}oMath", "{*}object", "{*}pict")
# A merged cell repeats its text only. Copies of these would repeat pictures and notes.
_NOT_REPEATED = (
    "{*}AlternateContent",
    "{*}bookmarkStart",
    "{*}drawing",
    "{*}endnoteReference",
    "{*}footnoteReference",
    "{*}object",
    "{*}pict",
)


@dataclass(frozen=True, slots=True)
class RepairedWord:
    data: bytes
    findings: tuple[Finding, ...]
    text: str  # source.md should contain each word of it
    formulas: int
    images: int


class _Part:
    """One XML part of a Word file. The namespace differs between the two Word formats."""

    def __init__(self, root: etree._Element, styles: WordStyles) -> None:
        self.root = root
        self._styles = styles
        namespace = etree.QName(root).namespace
        self._w = f"{{{namespace}}}"
        self._new = ElementMaker(namespace=namespace)
        # Word saves some objects twice. The converter reads the fallback only.
        for choice in list(root.iter("{*}Choice")):
            fallback = choice.find("../{*}Fallback")
            if fallback is not None:
                if _has_text(choice) and not _has_text(fallback):
                    fallback.append(self._new("pict", *choice.iter("{*}txbxContent")))
                _replace(choice, [])

    def _all(self, *names: str) -> list[etree._Element]:
        return list(self.root.iter(*(self._w + name for name in names)))

    def _own(self, container: etree._Element, name: str) -> list[etree._Element]:
        """Elements of `container`, also in content controls, but not those of a nested one."""
        tag = self._w + name
        return [
            element
            for element in container.iter(tag)
            if next(element.iterancestors(container.tag, tag), None) is container
        ]

    def _text_run(self, text: str) -> etree._Element:
        return self._new("r", self._new("t", text))

    def text(self) -> str:
        parts: list[str] = []
        for element in self._all("t", "p", "br", "cr", "tab", "noBreakHyphen"):
            parts.append(element.text or "" if element.tag == f"{self._w}t" else " ")
        parts += [f" {mark.get('string', '')}" for mark in self.root.iter("{*}textpath")]
        return " ".join("".join(parts).split())

    def count_formulas(self) -> int:
        return sum(1 for _ in self.root.iter("{*}oMath"))

    def count_images(self) -> int:
        return sum(1 for _ in self.root.iter("{*}blip", "{*}imagedata"))

    def count_imported_documents(self) -> int:
        return len(self._all("altChunk"))

    def accept_changes(self) -> tuple[int, int]:
        """Return the number of insertions and deletions. The converter ignores the rest."""
        formats = {f"{self._w}{name}" for name in ("numPr", "rPr", "trPr")}
        inserted, deleted = (
            [
                change
                for change in self._all(*names)
                if (parent := change.getparent()) is not None and parent.tag not in formats
            ]
            for names in (("ins", "moveTo"), ("del", "moveFrom"))
        )
        deleted += [row for row in self._all("tr") if property_value(row, "trPr/del") is not None]
        for element in deleted:
            _replace(element, [])
        return len(inserted), len(deleted)

    def remove_hidden_text(self) -> int:
        """Return the number of paragraphs with hidden text."""
        paragraphs = set()
        for run in self._all("r"):
            if not self._styles.is_hidden(run):
                continue
            if run.find(f"{self._w}t") is not None:
                paragraphs.add(next(run.iterancestors(f"{self._w}p"), run))
            _replace(run, [])
        return len(paragraphs)

    def remove_unused_notes(self, document: "_Part") -> None:
        """The converter writes only notes with a reference. Hidden text can take it away."""
        key = f"{self._w}id"
        used = {
            (link.tag.removesuffix("Reference"), link.get(key))
            for link in document._all("footnoteReference", "endnoteReference")
        }
        for note in self._all("footnote", "endnote"):
            if (note.tag, note.get(key)) not in used:
                _replace(note, [])

    def unify_note_marks(self) -> None:
        """The converter raises the mark of a note itself, also when the run is raised already."""
        for mark in self._all("footnoteReference", "endnoteReference"):
            run = mark.getparent()
            raised = None if run is None else run.find(f"{self._w}rPr/{self._w}vertAlign")
            if run is not None and raised is not None and not _has_text(run):
                _replace(raised, [])

    def changed_numbers(self) -> list[str]:
        """The start of each paragraph whose automatic number is not the same in Markdown.

        Word counts on after other text, and Markdown starts again. So this counts in both ways.
        """
        changed = []
        in_word: dict[etree._Element, dict[int, int]] = {}
        in_markdown: dict[int, int] = {}
        last_cell = None
        for paragraph in self._all("p"):
            text = self._text_in(paragraph)
            is_heading = bool(text) and self._styles.heading_level(paragraph) is not None
            is_empty = self._is_dropped(paragraph)
            item = self._styles.list_item(paragraph)
            cell = next(paragraph.iterancestors(f"{self._w}tc"), None)
            if cell is not last_cell or is_heading or (item is None and not is_empty):
                in_markdown.clear()
            last_cell = cell
            if item is None:
                continue
            number = _count_on(in_word.setdefault(item.source, {}), item.level, item.start)
            if is_heading or is_empty:  # Markdown has no number here
                is_changed = item.has_label and (is_heading or cell is not None)
            elif item.is_ordered:
                shown = _count_on(in_markdown, item.level, 1)
                is_changed = not item.is_plain or shown != number
            else:
                _count_on(in_markdown, item.level, 1)
                del in_markdown[item.level]
                is_changed = False
            row = next(paragraph.iterancestors(f"{self._w}tr"), None)
            example = text or ("" if row is None else self._text_in(row))
            if is_changed and example:
                changed.append(example[:_EXAMPLE_LENGTH])
        return changed

    def _is_dropped(self, paragraph: etree._Element) -> bool:
        """The converter drops an empty paragraph, but it keeps one with a tab or a space."""
        if next(paragraph.iter(*_OBJECTS), None) is not None:
            return False
        kept = {f"{self._w}tab", f"{self._w}br"}
        return not any(
            part.tag in kept or (part.tag == f"{self._w}t" and part.text)
            for run in paragraph.iter(f"{self._w}r")
            for part in run
        )

    def _text_in(self, element: etree._Element) -> str:
        return "".join(part.text or "" for part in element.iter(f"{self._w}t")).strip()

    def name_headings(self) -> None:
        """The converter knows only the built-in headings, not `Title` or a company style."""
        for paragraph in self._all("p"):
            style = paragraph.find(f"{self._w}pPr/{self._w}pStyle")
            level = self._styles.heading_level(paragraph)
            if style is None or level is None:
                continue
            in_table = next(paragraph.iterancestors(f"{self._w}tc"), None) is not None
            is_heading = _has_text(paragraph) and not in_table
            name = f"Heading{min(level, _MAX_HEADING_LEVEL)}" if is_heading else ""
            style.set(f"{self._w}val", name)

    def escape_markup(self) -> None:
        """Text that looks like a tag, an image or a heading must stay text."""
        for text in self._all("t"):
            text.text = escape_literal_text(text.text or "")
        for paragraph in self._all("p"):
            first = next(paragraph.iter(f"{self._w}t"), None)
            if first is not None:
                first.text = _HEADING_MARK_RE.sub(r"\1\\", first.text or "")

    def keep_all_text(self) -> None:
        """Keep what the converter drops: the text in some elements, and a space in bold."""
        fields = (f"{self._w}{name}" for name in ("fldSimple", "bdo", "dir"))
        etree.strip_tags(self.root, *fields, "{*}oval")
        texts = {f"{self._w}t", f"{self._w}tab"}
        for run in self._all("r"):
            content = [child for child in run if child.tag != f"{self._w}rPr"]
            if all(child.tag in texts and not (child.text or "").strip() for child in content):
                run[:] = content  # without its format

    def clean_alternative_texts(self) -> None:
        """A square bracket in the text would end the Markdown image, and a bar the table cell."""
        replacements = str.maketrans({"[": "(", "]": ")", "|": "\\|"})
        for element in self.root.iter("{*}docPr", "{*}imagedata"):
            for name, value in element.attrib.items():
                if etree.QName(name).localname in {"descr", "title"}:
                    element.set(name, str(value).translate(replacements))

    def flatten_nested_tables(self) -> int:
        """Markdown has no table inside a cell, so each row becomes one line of text."""
        nested = [
            table
            for table in self._all("tbl")
            if next(table.iterancestors(f"{self._w}tbl"), None) is not None
        ]
        for table in reversed(nested):  # the innermost table first
            _replace(table, [self._row_as_line(row) for row in self._own(table, "tr")])
        return len(nested)

    def _row_as_line(self, row: etree._Element) -> etree._Element:
        line = self._new("p")
        for index, cell in enumerate(self._own(row, "tc")):
            if index:
                line.append(self._text_run(_CELL_SEPARATOR))
            for position, paragraph in enumerate(self._own(cell, "p")):
                if position:
                    line.append(self._text_run(" "))
                line.extend(child for child in paragraph if child.tag != f"{self._w}pPr")
        return line

    def repair_tables(self) -> int:
        """Give each row the same columns. Return the number of merged cells."""
        merged: set[etree._Element] = set()
        for table in self._all("tbl"):
            rows = self._own(table, "tr")
            if not rows:
                continue
            rows[0].insert(0, self._new("trPr", self._new("tblHeader")))
            starts: dict[int, etree._Element] = {}
            for row in rows:
                merged |= self._split_merged_cells(row, starts)
            # Markdown ignores a cell beyond the last column of the first row.
            columns = [len(self._own(row, "tc")) for row in rows]
            rows[0].extend(self._new("tc") for _ in range(max(columns) - columns[0]))
            for text in table.iter(f"{self._w}t"):
                text.text = (text.text or "").replace("|", "\\|")
            for formula in table.iter("{*}oMath"):
                _replace_bars(formula)
        # The rows are complete now. With these, the converter would merge the cells again.
        etree.strip_elements(self.root, f"{self._w}tcPr", with_tail=False)
        return len(merged)

    def remove_layout(self) -> None:
        """The converter ignores these elements, but reads a large file much faster without them."""
        names = (f"{self._w}{name}" for name in ("rFonts", "sz", "szCs"))
        etree.strip_elements(self.root, *names, with_tail=False)

    def _split_merged_cells(
        self, row: etree._Element, starts: dict[int, etree._Element]
    ) -> set[etree._Element]:
        """`starts` holds the cell that starts a merge down, for each column."""
        merged = set()
        column = _span(property_value(row, "trPr/gridBefore"), default=0)
        cells = self._own(row, "tc")
        if cells:
            _replace(cells[0], [*(self._new("tc") for _ in range(column)), cells[0]])
        for cell in cells:
            down = property_value(cell, "tcPr/vMerge")
            across = _span(property_value(cell, "tcPr/gridSpan"), default=1)
            start = starts.get(column)
            if down in {None, "restart"} or start is None:
                for covered in range(column, column + across):
                    starts.pop(covered, None)
                if down is not None:
                    starts[column] = cell
            else:
                merged.add(start)
                cell[:] = [deepcopy(paragraph) for paragraph in self._own(start, "p")]
                etree.strip_elements(cell, *_NOT_REPEATED, with_tail=False)
            if across > 1 and down in {None, "restart"}:
                merged.add(cell)
            _replace(cell, [cell, *(self._new("tc") for _ in range(across - 1))])
            column += across
        return merged


def _replace(element: etree._Element, replacement: list[etree._Element]) -> None:
    parent = element.getparent()
    if parent is not None:
        index = parent.index(element)
        parent[index : index + 1] = replacement


def _count_on(numbers: dict[int, int], level: int, start: int) -> int:
    """Count one list item. The levels below it start again."""
    for deeper in [key for key in numbers if key > level]:
        del numbers[deeper]
    numbers[level] = numbers.get(level, start - 1) + 1
    return numbers[level]


def _has_text(element: etree._Element) -> bool:
    return any((text.text or "").strip() for text in element.iter("{*}t"))


def _replace_bars(formula: etree._Element) -> None:
    """A bar would end the table cell. This LaTeX command gives the same sign."""
    for text in formula.iter("{*}t"):
        text.text = (text.text or "").replace("|", r"\vert ")
    for bracket in formula.iter("{*}begChr", "{*}endChr"):
        for name, value in bracket.attrib.items():
            bracket.set(name, str(value).replace("|", r"\vert "))


def _span(value: str | None, *, default: int) -> int:
    return default if value is None else min(int(value), _MAX_COLUMNS)


def _linked_parts(archive: zipfile.ZipFile, name: str) -> dict[str, str]:
    """The parts that `name` links to, by type, such as `styles`. No name means the file itself."""
    folder, _, base = name.rpartition("/")
    links = f"{folder}/_rels/{base}.rels".lstrip("/")
    if links not in archive.namelist():
        return {}
    return {
        link.get("Type", "").rpartition("/")[2]: posixpath.join(
            "/", folder, link.get("Target", "")
        ).lstrip("/")
        for link in parse_xml(archive.read(links))
    }


def _read_part(archive: zipfile.ZipFile, name: str) -> etree._Element | None:
    return parse_xml(archive.read(name)) if name in archive.namelist() else None


def _with_parts(archive: zipfile.ZipFile, parts: Mapping[str, _Part]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for item in archive.infolist():
            # The converter does not need customXml. Some programs write its name in two
            # spellings, and zipfile cannot read such a part.
            if not item.filename.lower().startswith("customxml/"):
                part = parts.get(item.filename)
                output.writestr(
                    item.filename,
                    archive.read(item)
                    if part is None
                    else etree.tostring(part.root, encoding="UTF-8"),
                )
    return buffer.getvalue()


def _repair_parts(parts: Iterable[_Part]) -> list[Finding]:
    """Repair the parts in place. The order matters: later steps see the repaired text."""
    inserted = deleted = hidden = nested = merged = 0
    numbers: list[str] = []
    for part in parts:
        new, old = part.accept_changes()
        inserted += new
        deleted += old
        hidden += part.remove_hidden_text()
        numbers += part.changed_numbers()
        part.name_headings()
        part.keep_all_text()
        part.escape_markup()
        part.unify_note_marks()
        part.clean_alternative_texts()
        nested += part.flatten_nested_tables()
        merged += part.repair_tables()
        part.remove_layout()

    findings = []
    if inserted or deleted:
        text = (
            f"Tracked changes: {inserted} insertion(s), {deleted} deletion(s). source.md has the "
            "text with all changes accepted."
        )
        findings.append(Finding(FindingKind.CHECK, text))
    if hidden:
        text = f"Hidden text is removed, passages: {hidden}"
        findings.append(Finding(FindingKind.CHANGED, text))
    if nested:
        text = (
            f"Tables inside a table cell: {nested}. Each one is a line of text, with "
            f"`{_CELL_SEPARATOR}` between its cells."
        )
        findings.append(Finding(FindingKind.CHECK, text))
    if merged:
        text = (
            f"Merged table cells: {merged}. The value is repeated down merged rows. Cells merged "
            "across columns are followed by empty cells."
        )
        findings.append(Finding(FindingKind.CHANGED, text))
    if numbers:
        text = (
            f"Automatic numbers that are missing or different in source.md: {len(numbers)}, for "
            f"example at `{numbers[0]}`. Check references such as `section 2`."
        )
        findings.append(Finding(FindingKind.CHECK, text))
    return findings


def _findings_beside_the_document(
    archive: zipfile.ZipFile, folder: str, document: _Part, styles: WordStyles
) -> list[Finding]:
    texts = []
    margins = re.compile(rf"{re.escape(folder)}/(?:header|footer)\d*\.xml")
    for name in filter(margins.fullmatch, sorted(archive.namelist(), reverse=True)):
        text = _Part(parse_xml(archive.read(name)), styles).text()
        if any(character.isalpha() for character in text):  # not only a page number
            texts.append(f"Page header or footer text is not in source.md: `{text}`")
    comments = f"{folder}/comments.xml"
    if comments in archive.namelist():
        count = sum(1 for _ in parse_xml(archive.read(comments)).iter("{*}comment"))
        if count:
            texts.append(f"Comments: {count}. They are not copied.")
    objects = count_objects(archive)
    if imported := document.count_imported_documents():
        objects["imported documents"] = imported
    if objects:
        texts.append(f"Not converted: {objects_text(objects)}")
    return [Finding(FindingKind.CHECK, text) for text in dict.fromkeys(texts)]


def repair_word(data: bytes) -> RepairedWord:
    """Raise ExportError when the file has no Word document."""
    with open_archive(data) as archive:
        name = _linked_parts(archive, "").get("officeDocument", "")
        root = _read_part(archive, name)
        if root is None or etree.QName(root).localname != "document":
            raise ExportError("The file contains no Word document")
        linked = _linked_parts(archive, name)
        names = {
            kind: linked.get(kind, str(PurePosixPath(name).with_name(f"{kind}.xml")))
            for kind in ("styles", "numbering", "footnotes", "endnotes")
        }
        styles = WordStyles(
            _read_part(archive, names["styles"]), _read_part(archive, names["numbering"])
        )
        document = _Part(root, styles)
        parts = {name: document}
        for notes in (names["footnotes"], names["endnotes"]):
            if (notes_root := _read_part(archive, notes)) is not None:
                parts[notes] = _Part(notes_root, styles)
        findings = _repair_parts(parts.values())
        for part in parts.values():
            part.remove_unused_notes(document)
        findings += _findings_beside_the_document(
            archive, str(PurePosixPath(name).parent), document, styles
        )
        return RepairedWord(
            data=_with_parts(archive, parts),
            findings=tuple(findings),
            text=" ".join(part.text() for part in parts.values()),
            formulas=sum(part.count_formulas() for part in parts.values()),
            images=sum(part.count_images() for part in parts.values()),
        )
