"""Changes a Word file, so that its conversion keeps the meaning, and reports what is lost."""

import io
import re
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import quote

from lxml import etree
from lxml.builder import ElementMaker

from docvendor.adapters.markdown_utils import inline_code
from docvendor.adapters.sources.local.office_archive import (
    count_objects,
    linked_parts,
    links_name,
    main_part,
    open_archive,
    parse_xml,
    read_part,
    sensitivity_labels,
    unconverted_objects,
)
from docvendor.adapters.sources.local.unseen_text import EXAMPLE_LENGTH
from docvendor.adapters.sources.local.word_colours import WordColours
from docvendor.adapters.sources.local.word_styles import WordStyles, property_value
from docvendor.adapters.typed_marks import (
    mark_typed,
    mark_typed_formula,
    mark_typed_picture_text,
    restore_typed_marks,
)
from docvendor.domain.errors import ExportError
from docvendor.domain.models import Finding, FindingKind

_MAX_COLUMNS = 63  # the limit of Word
_MAX_HEADING_LEVEL = 6  # the limit of Markdown
_CELL_SEPARATOR = " / "
_ADDRESS_TABLE = str.maketrans({mark: quote(mark) for mark in "()<>`|$\r\n\u2028\u2029"})
_SYMBOL_MARKS = frozenset("!#%&()*+,./:;<=>?[]_{|}~")  # the same in the font Symbol and in ASCII
_HEADING_ID_RE = re.compile(r"Heading[1-6]")  # the converter makes a heading of these
_HEADING_MARK_RE = re.compile(r"\A(\s*)(?=#{1,6}(?:\s|\Z))")
_WORD_NAMESPACES = frozenset(
    {
        "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "http://purl.oclc.org/ooxml/wordprocessingml/main",
    }
)
_LINK_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NOTE_TYPES = frozenset({"comments", "endnotes", "footnotes"})
_PART_TYPES = _NOTE_TYPES | {"numbering", "styles"}
_CONTENT_TYPES = "[Content_Types].xml"
_CONTENT_TYPE_RE = re.compile(r"[\w.+-]+/[\w.+-]+")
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
    typed_text: str  # before the repair
    formulas: int
    images: int
    elements: Counter[str]  # source.md should have as many headings and tables
    links: tuple[str, ...]  # the addresses that source.md should have


class _Part:
    """One XML part of a Word file. The namespace differs between the two Word formats."""

    def __init__(self, root: etree._Element, styles: WordStyles) -> None:
        self.root = root
        self._styles = styles
        namespace = etree.QName(root).namespace
        self._w = f"{{{namespace}}}"
        self._new = ElementMaker(namespace=namespace)
        for text in root.iter("{*}t", "{*}instrText"):
            if len(text):  # the converter reads the text of these elements too
                text.text = "".join(map(str, text.itertext()))
                del text[:]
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

    def count_elements(self) -> Counter[str]:
        """After `name_headings`."""
        return Counter(
            Headings=sum(
                _has_text(paragraph)
                and _HEADING_ID_RE.fullmatch(property_value(paragraph, "pPr/pStyle") or "")
                is not None
                for paragraph in self._all("p")
            ),
            Tables=sum(1 for table in self._all("tbl") if self._own(table, "tr")),
        )

    def addresses(self, links: etree._Element | None) -> list[str]:
        """Without those that the text shows: a mail address is normal text then."""
        targets = {link.get("Id"): link.get("Target", "") for link in self.encoded_links(links)}
        found = []
        for link in self._all("hyperlink"):
            target = targets.get(next(_link_ids(link), ""), "")
            text = restore_typed_marks(self._text_in(link))
            shows_mail = target.startswith("mailto:") and target.removeprefix("mailto:") in text
            if text and target and not shows_mail:
                found.append(target)
        return found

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

    def remove_empty_formulas(self) -> None:
        """The converter writes `$$` for them, and two of these look like one long formula."""
        for formula in list(self.root.iter("{*}oMath")):
            if not _has_text(formula) and next(formula.iter("{*}chr"), None) is None:
                _replace(formula, [])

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
                changed.append(example[:EXAMPLE_LENGTH])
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

    def write_symbols_as_text(self) -> None:
        """The converter does this too, but then nobody knows that the author typed them."""
        for symbol in self._all("sym"):
            code = symbol.get(f"{self._w}char", "").removeprefix("F0") or "0"
            mark = chr(int(code, 16))
            if symbol.get(f"{self._w}font") == "Symbol" and mark in _SYMBOL_MARKS:
                _replace(symbol, [self._new("t", mark)])

    def mark_typed_texts(self) -> None:
        """Write a stand-in for each typed mark, see `typed_marks.py`."""
        for text in self._all("t"):
            text.text = mark_typed(text.text or "")
        for picture in self.root.iter("{*}docPr", "{*}imagedata"):
            for name, value in picture.attrib.items():
                if etree.QName(name).localname in {"descr", "title"}:
                    picture.set(name, mark_typed_picture_text(str(value)))
        for formula in self.root.iter("{*}oMath"):
            for text in formula.iter("{*}t"):
                text.text = mark_typed_formula(text.text or "")
            for sign in formula.iter("{*}begChr", "{*}endChr", "{*}chr"):
                for name, value in sign.attrib.items():
                    sign.set(name, mark_typed_formula(str(value)))
        for paragraph in self._all("p"):
            texts = paragraph.iter(f"{self._w}t")
            first = next((text for text in texts if (text.text or "").strip()), None)
            if first is not None:
                first.text = _HEADING_MARK_RE.sub(r"\1\\", first.text or "")

    def refuse_second_format(self) -> None:
        """The converter reads both Word formats as one, but the repair sees only the first."""
        for other in _WORD_NAMESPACES - {etree.QName(self.root).namespace}:
            if self.root.xpath("//*[namespace-uri()=$n] | //@*[namespace-uri()=$n]", n=other):
                raise ExportError("The file mixes two Word formats")

    def encoded_links(self, links: etree._Element | None) -> list[etree._Element]:
        """The links of this part, with an encoded address for each hyperlink."""
        # The converter does not look at the type of a link, and the type can be wrong.
        hyperlinks = self.root.iter("{*}hyperlink", "{*}hlinkClick")  # the second one of a picture
        used = {key for link in hyperlinks for key in _link_ids(link)}
        found = [] if links is None else list(links.iter("{*}Relationship"))
        for link in found:
            if link.get("Id") in used:
                link.set("Target", _encode_address(link.get("Target", "")))
        return found

    def encode_addresses(self) -> None:
        """The converter writes these parts of an address as they are in the file."""
        for field in self._all("instrText"):
            field.text = _encode_address(re.sub(r"\s", " ", field.text or ""))
        links = {"footnoteReference", "endnoteReference", "footnote", "endnote"}
        for name, elements in (("anchor", ["hyperlink"]), ("id", links)):
            key = f"{self._w}{name}"
            for element in self._all(*elements):
                if key in element.attrib:
                    element.set(key, _encode_address(element.get(key, "")))

    def keep_all_text(self) -> None:
        """Keep what the converter drops: the text in some elements, and a space in bold."""
        fields = (f"{self._w}{name}" for name in ("fldSimple", "bdo", "dir"))
        etree.strip_tags(self.root, *fields, "{*}oval")
        texts = {f"{self._w}t", f"{self._w}tab"}
        for run in self._all("r"):
            content = [child for child in run if child.tag != f"{self._w}rPr"]
            if all(child.tag in texts and not (child.text or "").strip() for child in content):
                run[:] = content  # without its format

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


def _encode_address(address: str) -> str:
    """Encode what would end the address in Markdown, or start a formula."""
    return address.translate(_ADDRESS_TABLE)


def _span(value: str | None, *, default: int) -> int:
    return default if value is None else min(int(value), _MAX_COLUMNS)


def _file_for_converter(
    archive: zipfile.ZipFile, document: str, names: Mapping[str, str], parts: Mapping[str, _Part]
) -> bytes:
    """A Word file with the repaired `parts`, the other parts in `names`, and the images.

    The converter finds its parts in another way, and a file can also have rules for it. So it gets
    nothing else with text: no second document or list of notes, and no `mammoth/style-map`.
    """
    existing = set(archive.namelist())
    # The converter also looks for these names, when the document has no link to such a part.
    contents = {f"word/{kind}.xml": etree.Element(kind) for kind in _NOTE_TYPES}
    contents |= {name: part.root for name, part in parts.items()}
    contents["_rels/.rels"] = _link_list({"officeDocument": document}, [])
    for name, part in parts.items():
        kinds = {kind: other for kind, other in names.items() if other in existing}
        links = part.encoded_links(read_part(archive, links_name(name)))
        contents[links_name(name)] = _link_list(kinds if name == document else {}, links)
    if (types := read_part(archive, _CONTENT_TYPES)) is not None:
        for item in list(types):  # the converter writes the type of an image into the Markdown
            if not _CONTENT_TYPE_RE.fullmatch(item.get("ContentType", "")):
                types.remove(item)
        contents[_CONTENT_TYPES] = types

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for name, root in contents.items():
            output.writestr(name, etree.tostring(root, encoding="UTF-8"))
        for name in sorted(existing - contents.keys()):
            is_other = name.lower().endswith((".xml", ".rels")) or name.startswith("mammoth/")
            if name in names.values() or not is_other:
                output.writestr(name, archive.read(name))
    return buffer.getvalue()


def _link_list(names: Mapping[str, str], links: Iterable[etree._Element]) -> etree._Element:
    """A list with links to the parts `{type: name}`, and with the `links` of other types."""
    new = ElementMaker(namespace="http://schemas.openxmlformats.org/package/2006/relationships")
    others = [link for link in links if link.get("Type", "").rpartition("/")[2] not in _PART_TYPES]
    return new(
        "Relationships",
        *others,
        *(
            new("Relationship", Id=f"part-{kind}", Type=f"{_LINK_TYPE}/{kind}", Target=f"/{name}")
            for kind, name in names.items()
        ),
    )


def _link_ids(link: etree._Element) -> Iterator[str]:
    """The id of the address. The namespace differs between the two Word formats."""
    return (str(key) for name, key in link.attrib.items() if etree.QName(name).localname == "id")


def _repair_parts(parts: Iterable[_Part], styles: WordStyles) -> list[Finding]:
    """Repair the parts in place. The order matters: later steps see the repaired text."""
    inserted = deleted = hidden = nested = merged = 0
    numbers: list[str] = []
    colours = WordColours(styles)
    for part in parts:
        part.refuse_second_format()
        new, old = part.accept_changes()
        inserted += new
        deleted += old
        hidden += part.remove_hidden_text()
        part.remove_empty_formulas()
        colours.add(part.root)
        numbers += part.changed_numbers()
        part.name_headings()
        part.keep_all_text()
        part.write_symbols_as_text()
        part.mark_typed_texts()
        part.encode_addresses()
        part.unify_note_marks()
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
            f"example at {inline_code(numbers[0])}. Check references such as `section 2`."
        )
        findings.append(Finding(FindingKind.CHECK, text))
    return findings + [Finding(FindingKind.CHECK, text) for text in colours.checks()]


def _findings_beside_the_document(
    archive: zipfile.ZipFile, folder: str, document: _Part, styles: WordStyles
) -> list[Finding]:
    texts = sensitivity_labels(archive)
    margins = re.compile(rf"{re.escape(folder)}/(?:header|footer)\d*\.xml")
    for name in filter(margins.fullmatch, sorted(archive.namelist(), reverse=True)):
        text = _Part(parse_xml(archive.read(name)), styles).text()
        if any(character.isalpha() for character in text):  # not only a page number
            texts.append(f"Page header or footer text is not in source.md: {inline_code(text)}")
    comments = f"{folder}/comments.xml"
    if comments in archive.namelist():
        count = sum(1 for _ in parse_xml(archive.read(comments)).iter("{*}comment"))
        if count:
            texts.append(f"Comments: {count}. They are not copied.")
    objects = count_objects(archive)
    if imported := document.count_imported_documents():
        objects["imported documents"] = imported
    texts += unconverted_objects(objects)
    return [Finding(FindingKind.CHECK, text) for text in dict.fromkeys(texts)]


def repair_word(data: bytes) -> RepairedWord:
    """Raise ExportError when the file has no Word document."""
    with open_archive(data) as archive:
        name, root = main_part(archive, "Word", "document")
        linked = dict(linked_parts(archive, name).values())
        names = {
            kind: linked.get(kind, str(PurePosixPath(name).with_name(f"{kind}.xml")))
            for kind in ("styles", "numbering", "footnotes", "endnotes")
        }
        styles = WordStyles(
            read_part(archive, names["styles"]), read_part(archive, names["numbering"])
        )
        document = _Part(root, styles)
        parts = {name: document}
        for notes in (names["footnotes"], names["endnotes"]):
            if (notes_root := read_part(archive, notes)) is not None:
                parts[notes] = _Part(notes_root, styles)
        typed_text = " ".join(part.text() for part in parts.values())
        findings = _repair_parts(parts.values(), styles)
        for part in parts.values():
            part.remove_unused_notes(document)
        findings += _findings_beside_the_document(
            archive, str(PurePosixPath(name).parent), document, styles
        )
        return RepairedWord(
            data=_file_for_converter(archive, name, names, parts),
            findings=tuple(findings),
            text=restore_typed_marks(" ".join(part.text() for part in parts.values())),
            typed_text=typed_text,
            formulas=sum(part.count_formulas() for part in parts.values()),
            images=sum(part.count_images() for part in parts.values()),
            elements=sum((part.count_elements() for part in parts.values()), Counter()),
            links=tuple(
                address
                for name, part in parts.items()
                for address in part.addresses(read_part(archive, links_name(name)))
            ),
        )
