"""Finds what a Confluence page loses in the conversion, for the report of `docvendor fetch`."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from docvendor.adapters.http import url_origin
from docvendor.adapters.markdown_utils import frontmatter_end_index, iter_link_targets
from docvendor.adapters.sources.confluence.api_client import PageAttachment
from docvendor.domain.models import Finding, FindingKind

# cme has its own conversion for each of these. Every other macro is reported: a false alarm
# costs a minute, and a silent loss costs content.
_SAFE_MACROS = frozenset(
    {"code", "expand", "info", "note", "panel", "status", "tip", "toc", "warning"}
)
_CDATA_RE = re.compile(r"<!\[CDATA\[.*?(?:\]\]>|\Z)", re.DOTALL)
_ATTRIBUTES = r"""((?:[^<>"']|"[^"]*"|'[^']*')*)"""  # a quoted value can contain ">"
_MACRO_RE = re.compile(rf"<ac:(?:structured-)?macro\b{_ATTRIBUTES}>")
_MACRO_NAME_RE = re.compile(r"""\sac:name\s*=\s*["']([^"']*)["']""")
_CELL_RE = re.compile(rf"<t[dh]\b{_ATTRIBUTES}>")
_MERGED_RE = re.compile(r"""\s(?:col|row)span\s*=\s*["']0*(?:[2-9]|1\d)""")


def storage_findings(storage: str) -> tuple[Finding, ...]:
    """Report macros and merged cells in the stored page (Confluence storage format)."""
    markup = _CDATA_RE.sub("", storage)  # the text of a code block, not markup
    names = [
        name[1]
        for attributes in _MACRO_RE.findall(markup)
        if (name := _MACRO_NAME_RE.search(attributes))
    ]
    names += re.findall(r"<ac:(adf-extension)\b", markup)
    macros = Counter(name for name in names if name not in _SAFE_MACROS)
    findings = [
        Finding(FindingKind.CHECK, f"Macro `{name}`: {count}")
        for name, count in sorted(macros.items())
    ]
    merged = sum(
        _MERGED_RE.search(attributes) is not None for attributes in _CELL_RE.findall(markup)
    )
    if merged:
        findings.append(
            Finding(
                FindingKind.CHANGED,
                f"Merged table cells: {merged}. The value is repeated in each cell that it covers.",
            )
        )
    return tuple(findings)


def attachment_findings(
    attachments: Iterable[PageAttachment],
    markdown: str,
    staging_dir: Path,
    assets_prefix: PurePosixPath,
) -> tuple[Finding, ...]:
    """Report attachments that were not saved, and those that `markdown` does not link.

    CmeExporter names each file after its file id, or after its attachment id without one.
    """
    folder = staging_dir / assets_prefix
    saved = {path.name.partition(".")[0]: path.name for path in _files(folder)}
    linked = {
        path.name.partition(".")[0]
        for path in (PurePosixPath(unquote(target)) for _, target in _targets(markdown))
        if path.parent == assets_prefix
    }
    texts: list[str] = []
    for attachment in attachments:
        ids = {attachment.attachment_id, attachment.file_id}
        file_name = next((name for key, name in saved.items() if key in ids), None)
        if ids & linked:
            if file_name is None:
                texts.append(f"Attachment is not saved: `{attachment.title}`")
        elif file_name is None:
            texts.append(
                f"Attachment is not linked in source.md and not saved: `{attachment.title}`"
            )
        else:
            texts.append(
                f"Attachment is not linked in source.md: `{attachment.title}`, "
                f"saved as `{assets_prefix / file_name}`"
            )
    return tuple(Finding(FindingKind.CHECK, text) for text in texts)


def confluence_link_findings(markdown: str, wiki_url: str) -> tuple[Finding, ...]:
    """Report links to `wiki_url`. They stop working when Confluence is retired."""
    links = dict.fromkeys(
        target
        for is_image, target in _targets(markdown)
        if not is_image and _is_below(target, wiki_url)
    )
    return tuple(
        Finding(FindingKind.CHECK, f"Link still points to Confluence: `{link}`") for link in links
    )


def _files(folder: Path) -> list[Path]:
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _targets(markdown: str) -> Iterator[tuple[bool, str]]:
    lines = markdown.splitlines()
    return iter_link_targets(lines[frontmatter_end_index(lines) :])


def _is_below(target: str, wiki_url: str) -> bool:
    wiki = urlsplit(wiki_url)
    try:
        parts = urlsplit(target)
        same_origin = url_origin(parts) == url_origin(wiki)
    except ValueError:  # for example a broken IPv6 address or port
        return False
    return same_origin and parts.path.startswith(f"{wiki.path.rstrip('/')}/")
