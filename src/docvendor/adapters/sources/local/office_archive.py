"""Opens the ZIP archive inside a Word or PowerPoint file, and names the objects in it."""

import io
import re
import zipfile
from collections import Counter
from pathlib import PurePosixPath

from lxml import etree

from docvendor.domain.errors import ExportError

MAX_UNPACKED_BYTES = 200 * 1024 * 1024

_CHART_RE = re.compile(r"/charts/chart[^/]*\.xml$")
_CHART_LINKS_RE = re.compile(r"/charts/_rels/[^/]+\.rels$")
_OTHER_OBJECTS = (
    ("diagrams", re.compile(r"/diagrams/data[^/]*\.xml$")),
    ("embedded files", re.compile(r"/embeddings/[^/]+$")),
    ("audio or video files", re.compile(r"/media/[^/]+\.(?:avi|m4[av]|mov|mp[34]|wav|wm[av])$")),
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


def count_objects(archive: zipfile.ZipFile) -> Counter[str]:
    """Count the charts, diagrams and files that have no text in the document itself."""
    names = archive.namelist()
    chart_data = {
        PurePosixPath(link.get("Target", "")).name
        for name in names
        if _CHART_LINKS_RE.search(name)
        for link in parse_xml(archive.read(name))
    }
    counts = Counter(charts=sum(_CHART_RE.search(name) is not None for name in names))
    for label, pattern in _OTHER_OBJECTS:
        counts[label] = sum(
            pattern.search(name) is not None and PurePosixPath(name).name not in chart_data
            for name in names
        )
    return +counts  # without the zeros


def objects_text(counts: Counter[str]) -> str:
    return ", ".join(f"{label} ({count})" for label, count in counts.items())
