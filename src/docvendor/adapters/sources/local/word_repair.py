"""Changes a Word file, so that its conversion keeps the meaning, and reports what is lost."""

import io
import re
import zipfile
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath

from lxml import etree

from docvendor.adapters.sources.local.office_archive import (
    count_objects,
    objects_text,
    open_archive,
    parse_xml,
)
from docvendor.domain.errors import ExportError
from docvendor.domain.models import Finding, FindingKind

_MAX_COLUMNS = 63  # the limit of Word
_CELL_SEPARATOR = " / "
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

    def __init__(self, root: etree._Element) -> None:
        self.root = root
        self._w = f"{{{etree.QName(root).namespace}}}"
        # Word saves some objects twice. The converter reads the fallback only.
        for choice in list(root.iter("{*}Choice")):
            parent = choice.getparent()
            if parent is not None and parent.find("{*}Fallback") is not None:
                parent.remove(choice)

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

    def _property(self, element: etree._Element, path: str) -> str | None:
        """The value of a property such as `tcPr/gridSpan`. None when it is absent."""
        found = element.find("/".join(self._w + name for name in path.split("/")))
        return None if found is None else str(found.get(f"{self._w}val", ""))

    def _new(self, name: str, *children: etree._Element) -> etree._Element:
        element = etree.Element(self._w + name)
        element.extend(children)
        return element

    def _text_run(self, text: str) -> etree._Element:
        element = self._new("t")
        element.text = text
        return self._new("r", element)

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
        deleted += [row for row in self._all("tr") if self._property(row, "trPr/del") is not None]
        for element in deleted:
            _replace(element, [])
        return len(inserted), len(deleted)

    def remove_hidden_text(self) -> int:
        """Return the number of paragraphs with hidden text."""
        paragraphs = set()
        for run in self._all("r"):
            hidden = self._property(run, "rPr/vanish")
            parent = run.getparent()
            if hidden is None or hidden in {"0", "false", "off"} or parent is None:
                continue
            if run.find(f"{self._w}t") is not None:
                paragraphs.add(next(run.iterancestors(f"{self._w}p"), run))
            parent.remove(run)
        return len(paragraphs)

    def keep_all_text(self) -> None:
        """Keep what the converter drops: the text in some elements, and a space in bold."""
        fields = (f"{self._w}{name}" for name in ("fldSimple", "bdo", "dir"))
        for element in list(self.root.iter(*fields, "{*}oval")):
            _replace(element, list(element))
        texts = {f"{self._w}t", f"{self._w}tab"}
        for run in self._all("r"):
            content = [child for child in run if child.tag != f"{self._w}rPr"]
            if all(child.tag in texts and not (child.text or "").strip() for child in content):
                run[:] = content  # without its format

    def clean_alternative_texts(self) -> None:
        """A square bracket in the text would end the Markdown image."""
        brackets = str.maketrans("[]", "()")
        for element in self.root.iter("{*}docPr", "{*}imagedata"):
            for name, value in element.attrib.items():
                if etree.QName(name).localname in {"descr", "title"}:
                    element.set(name, str(value).translate(brackets))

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
            if rows:
                rows[0].insert(0, self._new("trPr", self._new("tblHeader")))
            starts: dict[int, etree._Element] = {}
            for row in rows:
                merged |= self._split_merged_cells(row, starts)
            if rows:  # Markdown ignores a cell beyond the last column of the first row
                columns = [len(self._own(row, "tc")) for row in rows]
                rows[0].extend(self._new("tc") for _ in range(max(columns) - columns[0]))
            for text in table.iter(f"{self._w}t"):
                text.text = (text.text or "").replace("|", "\\|")
        return len(merged)

    def _split_merged_cells(
        self, row: etree._Element, starts: dict[int, etree._Element]
    ) -> set[etree._Element]:
        """`starts` holds the cell that starts a merge down, for each column."""
        merged = set()
        column = _span(self._property(row, "trPr/gridBefore"), default=0)
        cells = self._own(row, "tc")
        if cells:
            _replace(cells[0], [*(self._new("tc") for _ in range(column)), cells[0]])
        for cell in cells:
            down = self._property(cell, "tcPr/vMerge")
            across = _span(self._property(cell, "tcPr/gridSpan"), default=1)
            start = starts.get(column)
            if down is None:
                starts.pop(column, None)
            elif down == "restart" or start is None:
                starts[column] = cell
            else:
                merged.add(start)
                self._repeat_text(start, cell)
            if across > 1 and down in {None, "restart"}:
                merged.add(cell)
            _replace(cell, [cell, *(self._new("tc") for _ in range(across - 1))])
            for name in ("vMerge", "gridSpan"):
                for element in cell.findall(f"{self._w}tcPr/{self._w}{name}"):
                    _replace(element, [])
            column += across
        return merged

    def _repeat_text(self, start: etree._Element, cell: etree._Element) -> None:
        for child in list(cell):
            if child.tag != f"{self._w}tcPr":
                cell.remove(child)
        for paragraph in self._own(start, "p"):
            copy = deepcopy(paragraph)
            for extra in list(copy.iter(*_NOT_REPEATED)):
                _replace(extra, [])
            cell.append(copy)


def _replace(element: etree._Element, replacement: list[etree._Element]) -> None:
    parent = element.getparent()
    if parent is not None:
        index = parent.index(element)
        parent[index : index + 1] = replacement


def _span(value: str | None, *, default: int) -> int:
    return default if value is None else min(int(value), _MAX_COLUMNS)


def _main_part(archive: zipfile.ZipFile) -> str:
    for link in parse_xml(archive.read("_rels/.rels")):
        if link.get("Type", "").endswith("/officeDocument"):
            return str(link.get("Target", "")).lstrip("/")
    return ""


def _with_part(archive: zipfile.ZipFile, name: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for item in archive.infolist():
            # The converter does not need customXml. Some programs write its name in two
            # spellings, and zipfile cannot read such a part.
            if not item.filename.lower().startswith("customxml/"):
                part = content if item.filename == name else archive.read(item)
                output.writestr(item.filename, part)
    return buffer.getvalue()


def _repair_document(document: _Part) -> list[Finding]:
    """Repair the document in place. The order matters: later steps see the repaired text."""
    inserted, deleted = document.accept_changes()
    hidden = document.remove_hidden_text()
    document.keep_all_text()
    document.clean_alternative_texts()
    nested = document.flatten_nested_tables()
    merged = document.repair_tables()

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
    return findings


def _findings_beside_the_document(archive: zipfile.ZipFile, folder: str) -> list[Finding]:
    texts = []
    margins = re.compile(rf"{re.escape(folder)}/(?:header|footer)\d*\.xml")
    for name in filter(margins.fullmatch, sorted(archive.namelist(), reverse=True)):
        text = _Part(parse_xml(archive.read(name))).text()
        if any(character.isalpha() for character in text):  # not only a page number
            texts.append(f"Page header or footer text is not in source.md: `{text}`")
    comments = f"{folder}/comments.xml"
    if comments in archive.namelist():
        count = sum(1 for _ in parse_xml(archive.read(comments)).iter("{*}comment"))
        if count:
            texts.append(f"Comments: {count}. They are not copied.")
    if objects := count_objects(archive):
        texts.append(f"Not converted: {objects_text(objects)}")
    return [Finding(FindingKind.CHECK, text) for text in dict.fromkeys(texts)]


def repair_word(data: bytes) -> RepairedWord:
    """Raise ExportError when the file has no Word document."""
    with open_archive(data) as archive:
        name = _main_part(archive) if "_rels/.rels" in archive.namelist() else ""
        root = parse_xml(archive.read(name)) if name in archive.namelist() else None
        if root is None or etree.QName(root).localname != "document":
            raise ExportError("The file contains no Word document")
        document = _Part(root)
        findings = _repair_document(document)
        findings += _findings_beside_the_document(archive, str(PurePosixPath(name).parent))
        return RepairedWord(
            data=_with_part(archive, name, etree.tostring(root, encoding="UTF-8")),
            findings=tuple(findings),
            text=document.text(),
            formulas=document.count_formulas(),
            images=document.count_images(),
        )
