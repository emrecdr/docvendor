"""Finds what a Confluence page loses in the conversion, for the report of `docvendor fetch`."""

import html
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from docvendor.adapters.conversion_report import missing_words
from docvendor.adapters.http import url_origin
from docvendor.adapters.markdown_utils import inline_code, iter_link_targets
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

_LINK_TEXT_RE = re.compile(
    r"<ac:plain-text-link-body>\s*<!\[CDATA\[(.*?)\]\]>\s*</ac:plain-text-link-body>", re.DOTALL
)
# Settings and copies, not text of the page.
_NO_TEXT_RE = re.compile(
    r"<ac:(adf-attribute|adf-fallback|parameter|placeholder|task-id|task-status|task-uuid)\b"
    rf"{_ATTRIBUTES}(?<!/)>.*?</ac:\1>",
    re.DOTALL,
)
# These can be inside a word. Every other tag ends a word, as code and links do in Markdown.
_INLINE_TAG_RE = re.compile(
    r"</?(?:b|del|em|i|ins|s|small|span|strong|sub|sup|u|ac:inline-comment-marker)\b"
    rf"{_ATTRIBUTES}>"
)
_TAG_RE = re.compile(rf"</?[A-Za-z]{_ATTRIBUTES}>")


def lost_text_findings(storage: str, markdown: str) -> tuple[Finding, ...]:
    """Report words of the stored page that `markdown` does not have. cme converts code safely."""
    text = _LINK_TEXT_RE.sub(lambda link: html.escape(link[1]), storage)
    for pattern, replacement in (
        (_CDATA_RE, " "),
        (_NO_TEXT_RE, " "),
        (_INLINE_TAG_RE, ""),
        (_TAG_RE, " "),
    ):
        text = pattern.sub(replacement, text)
    return missing_words(html.unescape(text), markdown)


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
        Finding(FindingKind.CHECK, f"Macro {inline_code(name)}: {count}")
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
    saved = {path.name.partition(".")[0]: path.name for path in sorted(folder.glob("*"))}
    linked = {
        path.name.partition(".")[0]
        for path in (PurePosixPath(unquote(target)) for _, target in iter_link_targets(markdown))
        if path.parent == assets_prefix
    }
    texts: list[str] = []
    for attachment in attachments:
        ids = {attachment.attachment_id, attachment.file_id}
        file_name = next((name for key, name in saved.items() if key in ids), None)
        if file_name is None:
            unlinked = "" if ids & linked else "not linked in source.md and "
            texts.append(f"Attachment is {unlinked}not saved: {inline_code(attachment.title)}")
        elif not ids & linked:
            texts.append(
                f"Attachment is not linked in source.md: {inline_code(attachment.title)}, "
                f"saved as `{assets_prefix / file_name}`"
            )
    return tuple(Finding(FindingKind.CHECK, text) for text in texts)


def confluence_link_findings(markdown: str, wiki_url: str) -> tuple[Finding, ...]:
    """Report links to `wiki_url`. They stop working when Confluence is retired."""
    links = dict.fromkeys(
        target
        for is_image, target in iter_link_targets(markdown)
        if not is_image and _is_below(target, wiki_url)
    )
    return tuple(
        Finding(FindingKind.CHECK, f"Link still points to Confluence: {inline_code(link)}")
        for link in links
    )


def unsaved_images(markdown: str, wiki_url: str) -> tuple[Finding, ...]:
    """Report images that cme did not save, because it found no attachment for them."""
    images = dict.fromkeys(
        target.partition("?")[0]  # the rest can contain a token, and the text goes into a log
        for is_image, target in iter_link_targets(markdown)
        if is_image and _is_below(target, wiki_url)
    )
    if not images:
        return ()
    text = (
        f"Images that are not saved and still point to Confluence: {len(images)}, "
        f"for example {inline_code(next(iter(images)))}"
    )
    return (Finding(FindingKind.CHECK, text),)


def _is_below(target: str, wiki_url: str) -> bool:
    wiki = urlsplit(wiki_url)
    try:
        parts = urlsplit(target)
        same_origin = url_origin(parts) == url_origin(wiki)
    except ValueError:  # for example a broken IPv6 address or port
        return False
    return same_origin and parts.path.startswith(f"{wiki.path.rstrip('/')}/")
