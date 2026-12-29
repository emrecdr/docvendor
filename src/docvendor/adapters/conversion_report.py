"""Builds conversion-report.md: what a person must check after `docvendor fetch`."""

import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from docvendor.adapters.filesystem import is_file, read_utf8
from docvendor.adapters.markdown_utils import (
    LineKind,
    frontmatter_end_index,
    inline_code,
    is_table_delimiter,
    iter_link_targets,
    iter_markdown_lines,
    without_invisible_characters,
)
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    RemoteDocument,
    StagedDocument,
    is_safe_relative_id,
)

_NOTHING_FOUND = "No loss was found automatically. Compare source.md with the original."

# A number keeps its sign and its decimals: without them, `1.5` and `15` would look the same.
_WORD_RE = re.compile(r"(?:(?<!\w)[-\u2212](?=\d))?\w*\d\w*(?:[.,]\d\w*)*%?|\w{2,}")
# The star of an escaped "\*" is text.
_MARKUP_RE = re.compile(r"\\(?=[*_|])|(?<!\\)\*|~~|</?(?:s|sub|sup|u)>")
_WORDS_SHOWN = 10


def _words(text: str) -> Counter[str]:
    # A soft hyphen, for example, splits a word on the page only.
    return Counter(_WORD_RE.findall(without_invisible_characters(text).casefold()))


def missing_words(text: str, markdown: str, *, has_markup: bool = True) -> tuple[Finding, ...]:
    """Report words and numbers of `text` that `markdown` does not have, whatever the reason.

    Without markup, a mark such as `*` is a part of the text.
    """
    missing = _words(text) - _words(_MARKUP_RE.sub("", markdown) if has_markup else markdown)
    if not missing:
        return ()
    words = sorted(missing, key=lambda word: (any(map(str.isdigit, word)), word))
    examples = ", ".join(f"`{word}`" for word in words[:_WORDS_SHOWN])
    found = (
        f"Words or numbers that are not in the Markdown file: {missing.total()}, for example "
        f"{examples}"
    )
    return (Finding(FindingKind.CHECK, found),)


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
        return f"Image is not saved: {inline_code(target)}"
    return (
        None
        if _is_external(target)
        else f"The target of this link was not fetched: {inline_code(target)}"
    )


def _section(title: str, bullet: str, findings: Sequence[Finding], kind: FindingKind) -> str:
    items = [f"{bullet} {' '.join(item.text.split())}" for item in findings if item.kind is kind]
    return "\n".join([f"## {title}", "", *items]) if items else ""


class ConversionReportProcessor:
    """Last processor of a fetch. It changes nothing and keeps the report of one document."""

    def __init__(self) -> None:
        self.findings: tuple[Finding, ...] = ()
        self.text = ""

    def add_check(self, text: str) -> None:
        """Take a point that a person must check from an earlier processor."""
        self.findings += (Finding(FindingKind.CHECK, text),)

    def process(
        self,
        staged: StagedDocument,
        entry: DocumentEntry,
        remote: RemoteDocument,  # noqa: ARG002
    ) -> None:
        markdown = read_utf8(staged.markdown_file)
        lines = markdown.splitlines()
        body = lines[frontmatter_end_index(lines) :]
        targets = list(iter_link_targets(markdown))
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
            *self.findings,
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
