"""Opens the ZIP archive inside an Office file, and names the parts and objects in it."""

import io
import posixpath
import re
import zipfile
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath

from lxml import etree

from docvendor.adapters.markdown_utils import inline_code
from docvendor.domain.errors import ExportError

MAX_UNPACKED_BYTES = 200 * 1024 * 1024
XML_TRUE = ("1", "true")

_CHART_LINKS_RE = re.compile(r"/charts/_rels/[^/]+\.rels$")
_LABEL_INFO = "docMetadata/LabelInfo.xml"
_CUSTOM_PROPERTIES = "docProps/custom.xml"
_LABEL_PROPERTY_RE = re.compile(r"MSIP_Label_([0-9a-f-]+)_(Enabled|Name)", re.IGNORECASE)
_OBJECTS = (
    ("charts", re.compile(r"/charts/chart[^/]*\.xml$")),
    ("diagrams", re.compile(r"/diagrams/data[^/]*\.xml$")),
    ("embedded files", re.compile(r"/embeddings/[^/]+$")),
    (
        "audio or video files",
        re.compile(
            r"/media/[^/]+\.(?:aac|avi|flac|m4[av]|mkv|mov|mp[34]|mpe?g|og[agv]|wav|webm|wm[av])$",
            re.IGNORECASE,
        ),
    ),
)


def open_archive(data: bytes) -> zipfile.ZipFile:
    """Raise ExportError when `data` is no archive or unpacks to too much."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ExportError(
            "The file is damaged, protected with a password, or not in the current Office format"
        ) from exc
    if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
        raise ExportError(f"The file unpacks to more than {MAX_UNPACKED_BYTES // 1024**2} MiB")
    return archive


def parse_xml(data: bytes) -> etree._Element:
    """Without comments: `text` of an element ends at a comment, but a converter reads on."""
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True
    )
    return etree.fromstring(data, parser)


def read_part(archive: zipfile.ZipFile, name: str) -> etree._Element | None:
    try:
        data = archive.read(name)
    except KeyError:
        return None
    return parse_xml(data)


def links_name(name: str) -> str:
    folder, _, base = name.rpartition("/")
    return f"{folder}/_rels/{base}.rels".lstrip("/")


def part_size(archive: zipfile.ZipFile, name: str) -> int:
    """The unpacked bytes of a part and of the list of its links."""
    names = (name, links_name(name))
    return sum(item.file_size for item in archive.infolist() if item.filename in names)


def linked_parts(archive: zipfile.ZipFile, name: str) -> dict[str, tuple[str, str]]:
    """What `name` links to: `{id: (type, part or address)}`. No name means the file itself."""
    links = read_part(archive, links_name(name))
    if links is None:
        return {}
    folder = posixpath.dirname(name)
    names = set(archive.namelist())
    same_names = {part.lower(): part for part in names}  # a link can differ in case
    parts = {}
    for link in links:
        target = link.get("Target", "")
        # A target such as `#Data!A1` is a place in the file, not a part.
        if link.get("TargetMode") != "External" and not target.startswith("#"):
            target = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
            if target not in names:
                target = same_names.get(target.lower(), target)
        parts[link.get("Id", "")] = (link.get("Type", "").rpartition("/")[2], target)
    return parts


def main_part(archive: zipfile.ZipFile, program: str, root_name: str) -> tuple[str, etree._Element]:
    """The name and the content of the part that holds the document, such as `word/document.xml`."""
    name = dict(linked_parts(archive, "").values()).get("officeDocument", "")
    root = read_part(archive, name)
    if root is None or etree.QName(root).localname != root_name:
        raise ExportError(f"The file contains no {program} {root_name}")
    return name, root


def sensitivity_labels(archive: zipfile.ZipFile) -> list[str]:
    """Return a report text for each active label of Microsoft Purview, such as `Confidential`."""
    try:
        custom = read_part(archive, _CUSTOM_PROPERTIES)
        items = () if custom is None else custom.iter("{*}property")
        properties = {
            item.get("name", ""): "".join(str(text) for text in item.itertext()) for item in items
        }
        # This part is newer than the properties, but it has no names.
        label_info = read_part(archive, _LABEL_INFO)
        if label_info is None:
            return label_checks(properties)
        active = [
            label.get("id", "").strip("{}").lower()
            for label in label_info.iter("{*}label")
            if label.get("enabled") in XML_TRUE and label.get("removed") not in XML_TRUE
        ]
        return label_checks(properties, active)
    except etree.XMLSyntaxError:
        return ["The sensitivity label cannot be read, because its part of the file is damaged"]


def label_checks(properties: Mapping[str, str], active: Iterable[str] | None = None) -> list[str]:
    """Return a report text for each `active` label, or for each that `properties` enable."""
    values = {
        (found[1].lower(), found[2].lower()): value.strip()
        for name, value in properties.items()
        if (found := _LABEL_PROPERTY_RE.fullmatch(name))
    }
    if active is None:
        active = [
            label
            for (label, key), value in values.items()
            if key == "enabled" and value.lower() == "true"
        ]
    names = {label: values.get((label, "name")) for label in active}
    labels = (
        inline_code(name) if name else f"`{label}` (the file has no name for it)"
        for label, name in names.items()
    )
    return [
        f"Sensitivity label of the file: {text}. source.md does not have it." for text in labels
    ]


def count_objects(archive: zipfile.ZipFile) -> Counter[str]:
    """Count the charts, diagrams and files that have no text in the document itself."""
    names = archive.namelist()
    chart_data = {
        PurePosixPath(link.get("Target", "")).name
        for name in names
        if _CHART_LINKS_RE.search(name)
        for link in parse_xml(archive.read(name))
    }
    return Counter(
        label
        for label, pattern in _OBJECTS
        for name in names
        if pattern.search(name) and PurePosixPath(name).name not in chart_data
    )


def unconverted_objects(counts: Counter[str]) -> list[str]:
    """Return the report text for `counts`, or nothing."""
    objects = ", ".join(f"{label} ({count})" for label, count in counts.items())
    return [f"Not converted: {objects}"] if objects else []
