"""Opens the ZIP archive inside a Word or PowerPoint file, and names the objects in it."""

import io
import re
import zipfile
from collections import Counter
from pathlib import PurePosixPath

from lxml import etree

from docvendor.domain.errors import ExportError

MAX_UNPACKED_BYTES = 200 * 1024 * 1024

_CHART_LINKS_RE = re.compile(r"/charts/_rels/[^/]+\.rels$")
_LABEL_INFO = "docMetadata/LabelInfo.xml"
_CUSTOM_PROPERTIES = "docProps/custom.xml"
_XML_TRUE = ("1", "true")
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
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def read_part(archive: zipfile.ZipFile, name: str) -> etree._Element | None:
    return parse_xml(archive.read(name)) if name in archive.namelist() else None


def sensitivity_labels(archive: zipfile.ZipFile) -> list[str]:
    """Return a report text for each active label of Microsoft Purview, such as `Confidential`."""
    try:
        return [
            f"Sensitivity label of the file: {label}. source.md does not have it."
            for label in _active_labels(archive)
        ]
    except etree.XMLSyntaxError:
        return ["The sensitivity label cannot be read, because its part of the file is damaged"]


def _active_labels(archive: zipfile.ZipFile) -> list[str]:
    properties: dict[tuple[str, str], str] = {}
    if (custom := read_part(archive, _CUSTOM_PROPERTIES)) is not None:
        for item in custom.iter("{*}property"):
            if found := _LABEL_PROPERTY_RE.fullmatch(item.get("name", "")):
                value = "".join(str(text) for text in item.itertext()).strip()
                properties[found[1].lower(), found[2].lower()] = value
    # This part is newer than the properties, but it has no names.
    if (label_info := read_part(archive, _LABEL_INFO)) is not None:
        active = [
            label.get("id", "").strip("{}").lower()
            for label in label_info.iter("{*}label")
            if label.get("enabled") in _XML_TRUE and label.get("removed") not in _XML_TRUE
        ]
    else:
        active = [
            label
            for (label, key), value in properties.items()
            if key == "enabled" and value.lower() == "true"
        ]
    names = {label: properties.get((label, "name")) for label in active}
    return [
        f"`{name}`" if name else f"`{label}` (the file has no name for it)"
        for label, name in names.items()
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


def objects_text(counts: Counter[str]) -> str:
    return ", ".join(f"{label} ({count})" for label, count in counts.items())
