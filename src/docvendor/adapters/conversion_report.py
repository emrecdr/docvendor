"""Builds conversion-report.md: what a person must check after `docvendor fetch`."""

from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from docvendor.adapters.filesystem import is_file
from docvendor.adapters.markdown_utils import (
    LineKind,
    frontmatter_end_index,
    is_table_delimiter,
    iter_link_targets,
    iter_markdown_lines,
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

_NOTHING_FOUND = "No loss was found automatically. Compare source.md with the original."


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
        targets = list(iter_link_targets(body))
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
