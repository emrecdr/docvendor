"""Builds conversion-report.md: what a person must check after `docvendor fetch`."""

import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from docvendor.adapters.filesystem import is_file
from docvendor.adapters.markdown_utils import (
    LINK_TARGET_TITLE_RE,
    MARKDOWN_LINK_OR_IMAGE_RE,
    REF_DEF_RE,
    LineKind,
    frontmatter_end_index,
    is_table_delimiter,
    iter_markdown_lines,
    split_inline_code,
)
from docvendor.adapters.processors import read_utf8
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    RemoteDocument,
    StagedDocument,
    is_safe_relative_id,
)

_HTML_TARGET_RE = re.compile(
    r"""<(?P<tag>img|a)\b[^<>]*?\s(?:src|href)\s*=\s*"""
    r"""(?P<quote>["'])?(?P<target>(?(quote)[^"'<>]+|[^\s"'<>]+))""",
    re.IGNORECASE,
)
_IMAGE_REFERENCE_RE = re.compile(r"!\[([^\[\]\n]*)\](?:\[([^\[\]\n]*)\])?(?!\()")
_NOTHING_FOUND = "No loss was found automatically. Compare source.md with the original."


def _prose(lines: Sequence[str]) -> list[str]:
    """Return the lines outside fenced code blocks, without their inline code."""
    return [
        "".join(chunk for is_code, chunk in split_inline_code(line) if not is_code)
        for kind, line in iter_markdown_lines(lines)
        if kind is LineKind.TEXT
    ]


def _inline_targets(line: str) -> Iterator[tuple[bool, str]]:
    # An image can be inside a link: the first pass finds the image, the second pass the link.
    for text in (line, MARKDOWN_LINK_OR_IMAGE_RE.sub("image", line)):
        for match in MARKDOWN_LINK_OR_IMAGE_RE.finditer(text):
            destination = match[3].strip()
            if parsed := LINK_TARGET_TITLE_RE.match(destination):
                yield match[1] == "!", parsed["target"]
            elif destination:
                # Azure DevOps allows a size after the path, as in "(flow.png =300x200)".
                yield match[1] == "!", destination.split()[0]


def _targets(prose: Sequence[str]) -> Iterator[tuple[bool, str]]:
    """Yield ``(is_image, target)`` for each link and image."""
    text = "\n".join(prose)
    for match in _HTML_TARGET_RE.finditer(text):  # a tag can span lines
        yield match["tag"].lower() == "img", match["target"]
    image_labels = {(label or alt).casefold() for alt, label in _IMAGE_REFERENCE_RE.findall(text)}
    for line in prose:
        definition = REF_DEF_RE.match(line)
        # "[^1]: text" is a footnote. Its text can contain links.
        if definition and not definition["prefix"].lstrip().startswith("[^"):
            label = definition["prefix"].strip().removeprefix("[").partition("]")[0]
            yield label.casefold() in image_labels, definition["target"]
        else:
            yield from _inline_targets(line)


def _is_external(target: str) -> bool:
    try:
        parts = urlsplit(target)
    except ValueError:
        return False
    return bool(parts.scheme or parts.netloc)


def _is_saved(target: str, root: Path) -> bool:
    path = unquote(target.partition("#")[0].partition("?")[0]).removeprefix("./")
    return is_safe_relative_id(path) and is_file(root / path)


def _target_problem(is_image: bool, target: str, root: Path) -> str | None:
    if target.startswith(("#", "data:")) or _is_saved(target, root):
        return None
    if is_image:
        return f"Image is not saved: `{target}`"
    return None if _is_external(target) else f"The target of this link was not fetched: `{target}`"


def _section(title: str, bullet: str, findings: Sequence[Finding], kind: FindingKind) -> str:
    items = [f"{bullet} {' '.join(item.text.split())}" for item in findings if item.kind is kind]
    return "\n".join([f"## {title}", "", *items]) if items else ""


class ConversionReportProcessor:
    """Last processor of a fetch. It changes nothing and keeps the report of one document."""

    def __init__(self) -> None:
        self.findings: tuple[Finding, ...] = ()
        self.text = ""

    def process(
        self,
        staged: StagedDocument,
        entry: DocumentEntry,
        remote: RemoteDocument,  # noqa: ARG002
    ) -> None:
        lines = read_utf8(staged.markdown_file).splitlines()
        body = lines[frontmatter_end_index(lines) :]
        targets = list(_targets(_prose(body)))
        tables = sum(
            kind is LineKind.TEXT and is_table_delimiter(line)
            for kind, line in iter_markdown_lines(body)
        )
        problems = (
            _target_problem(is_image, target, staged.markdown_file.parent)
            for is_image, target in targets
        )
        self.findings = (
            *staged.findings,
            *(Finding(FindingKind.CHECK, text) for text in dict.fromkeys(problems) if text),
        )
        images = sum(is_image for is_image, _ in targets)
        parts = [
            "# Conversion report",
            f"Source: {entry.url}",
            "" if self.findings else _NOTHING_FOUND,
            _section("Check by hand", "- [ ]", self.findings, FindingKind.CHECK),
            _section("Changed during conversion", "-", self.findings, FindingKind.CHANGED),
            f"## Totals\n\nTables: {tables}. Images: {images}.",
        ]
        self.text = "\n\n".join(part for part in parts if part) + "\n"
