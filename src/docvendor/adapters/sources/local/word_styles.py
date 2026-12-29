"""Reads what a Word paragraph gets from its style: a heading level, a number, or hidden text."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache

from lxml import etree

_OFF = frozenset({"0", "false", "off"})
_HEADING_NAME_RE = re.compile(r"heading (\d)")
_OUTLINE_LEVEL_RE = re.compile(r"[0-8]")  # the next level means normal text


@dataclass(frozen=True, slots=True)
class ListItem:
    source: etree._Element  # items with the same source count on
    level: int
    start: int
    is_ordered: bool  # the converter gives it a number, also when Word shows none
    has_label: bool  # Word shows a number or a letter
    is_plain: bool  # such as `3.`, not `1.2` or `c)`


def property_value(element: etree._Element, path: str) -> str | None:
    """The value of a property such as `tcPr/gridSpan`. None when it is absent."""
    found = element.find(_search_path(path))
    return None if found is None else attribute(found, "val")


@cache
def _search_path(path: str) -> str:
    return "/".join(f"{{*}}{name}" for name in path.split("/"))


def attribute(element: etree._Element, name: str) -> str:
    return str(element.get(f"{{{etree.QName(element).namespace}}}{name}", ""))


def _number(value: str | None, default: int) -> int:
    return int(value) if value is not None and value.isdecimal() else default


def _by_id(root: etree._Element | None, name: str, key: str) -> dict[str | None, etree._Element]:
    items = () if root is None else root.iter(f"{{*}}{name}")
    return {attribute(item, key): item for item in items}


class WordStyles:
    """The parts `styles` and `numbering` of a Word file. Both are optional."""

    def __init__(self, styles: etree._Element | None, numbering: etree._Element | None) -> None:
        self._styles = _by_id(styles, "style", "styleId")
        self._lists = _by_id(numbering, "num", "numId")
        self._list_formats = _by_id(numbering, "abstractNum", "abstractNumId")
        self._values: dict[tuple[str | None, str], str | None] = {}
        self._heading_levels: dict[str | None, int | None] = {}
        self._last_paragraph: etree._Element | None = None
        self._last_style: str | None = None

    def definitions(self, style_id: str | None) -> Iterator[etree._Element]:
        """The style and those that it is based on, the nearest first."""
        seen = set()
        while style_id not in seen and (style := self._styles.get(style_id)) is not None:
            seen.add(style_id)
            yield style
            style_id = property_value(style, "basedOn")

    def _find(self, style_id: str | None, path: str) -> str | None:
        if (style_id, path) not in self._values:
            values = (property_value(style, path) for style in self.definitions(style_id))
            self._values[style_id, path] = next((v for v in values if v is not None), None)
        return self._values[style_id, path]

    def run_value(self, run: etree._Element, name: str) -> str | None:
        """The value of a property such as `color`, from the text itself or from its style."""
        path = f"rPr/{name}"
        value = property_value(run, path)
        if value is None:
            value = self._find(property_value(run, "rPr/rStyle"), path)
        if value is None:
            value = self._find(self._paragraph_style(run), path)
        return value

    def _paragraph_style(self, run: etree._Element) -> str | None:
        """The runs of a paragraph come one after the other, and there can be thousands."""
        paragraph = next(run.iterancestors("{*}p"), None)
        if paragraph is not self._last_paragraph:
            self._last_paragraph = paragraph
            self._last_style = (
                None if paragraph is None else property_value(paragraph, "pPr/pStyle")
            )
        return self._last_style

    def is_hidden(self, run: etree._Element) -> bool:
        hidden = self.run_value(run, "vanish")
        return hidden is not None and hidden not in _OFF

    def heading_level(self, paragraph: etree._Element) -> int | None:
        style_id = property_value(paragraph, "pPr/pStyle")
        if style_id not in self._heading_levels:
            self._heading_levels[style_id] = self._find_heading_level(style_id)
        return self._heading_levels[style_id]

    def _find_heading_level(self, style_id: str | None) -> int | None:
        for style in self.definitions(style_id):
            name = (property_value(style, "name") or "").lower()
            if name == "title":
                return 1
            if heading := _HEADING_NAME_RE.fullmatch(name):
                return int(heading[1])
            if (level := property_value(style, "pPr/outlineLvl")) is not None:
                return int(level) + 1 if _OUTLINE_LEVEL_RE.fullmatch(level) else None
        return None

    def list_item(self, paragraph: etree._Element) -> ListItem | None:
        """None when the paragraph has no automatic number and no bullet."""
        style = property_value(paragraph, "pPr/pStyle")
        own = property_value(paragraph, "pPr/numPr/numId")
        found = self._lists.get(own or self._find(style, "pPr/numPr/numId"))
        list_format = self._list_format(found)
        if found is None or list_format is None:
            return None
        path = "pPr/numPr/ilvl"
        level = property_value(paragraph, path) or self._find(style, path) or "0"
        for item in list_format.iter("{*}lvl"):
            if attribute(item, "ilvl") != level:
                continue
            kind = property_value(item, "numFmt") or "decimal"
            label = property_value(item, "lvlText") or ""
            restarts = {
                attribute(override, "ilvl"): property_value(override, "startOverride")
                for override in found.iter("{*}lvlOverride")
                if override.find("{*}startOverride") is not None
            }
            # The converter needs a number of the paragraph itself, or a link from the list.
            is_converted = own is not None or property_value(item, "pStyle") == style
            return ListItem(
                source=found if restarts else list_format,
                level=_number(level, 0),
                start=_number(restarts.get(level) or property_value(item, "start"), 1),
                is_ordered=kind != "bullet",
                has_label=kind not in {"bullet", "none"} and bool(label),
                is_plain=kind == "decimal" and label.count("%") == 1 and is_converted,
            )
        return None

    def _list_format(self, found: etree._Element | None) -> etree._Element | None:
        """The levels of a list. A list style has them in another list."""
        if found is None:
            return None
        list_format = self._list_formats.get(property_value(found, "abstractNumId"))
        if list_format is None or (style := property_value(list_format, "numStyleLink")) is None:
            return list_format
        linked = self._lists.get(self._find(style, "pPr/numPr/numId"))
        if linked is None:
            return None
        return self._list_formats.get(property_value(linked, "abstractNumId"))
