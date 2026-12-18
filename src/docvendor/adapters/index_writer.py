"""Deterministic AI-ready llms.txt index generator built from manifest + synced metadata."""

import posixpath
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

from docvendor.adapters.filesystem import atomic_write_bytes, ensure_within_root
from docvendor.adapters.markdown_utils import (
    GENERATED_BANNER_PREFIX,
    LINK_DESTINATION_PART,
    LINK_LABEL_PART,
    REF_DEF_RE,
    THEMATIC_BREAK_RE,
    LineKind,
    frontmatter_end_index,
    iter_markdown_lines,
    split_inline_code,
    strip_html_comment_line,
)
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, Manifest, SourceKind, SyncState

_H1_RE = re.compile(r"^#\s+(.+?)\s*$")
_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
# Images first, so a linked image like "[![Build](badge.svg)](ci.html)" reduces to its alt text.
_INLINE_IMAGE_RE = re.compile(rf"!\[({LINK_LABEL_PART}*)\]\({LINK_DESTINATION_PART}\)")
_INLINE_LINK_RE = re.compile(rf"\[({LINK_LABEL_PART}+)\]\({LINK_DESTINATION_PART}\)")
_REF_LINK_RE = re.compile(rf"\[({LINK_LABEL_PART}+)\]\[[^\]\n]*\]")
_BOLD_STAR_RE = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDER_RE = re.compile(r"__(.+?)__")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_MAX_SECTIONS = 8
_MAX_SUMMARY_LEN = 160


def _clean_inline_markdown(text: str) -> str:
    """Strip inline link/image wrappers and emphasis delimiters while keeping inline code intact."""
    chunks = split_inline_code(text)
    if not chunks:
        return ""
    if any(is_code for is_code, _ in chunks):
        marker = "\x00"
        while marker in text:
            marker = f"{marker}x"
        code_spans: list[str] = []
        masked_parts: list[str] = []
        for is_code, chunk in chunks:
            if is_code:
                masked_parts.append(f"{marker}{len(code_spans)}{marker}")
                code_spans.append(chunk)
            else:
                masked_parts.append(chunk)
        cleaned = "".join(masked_parts)
    else:
        marker = ""
        code_spans = []
        cleaned = text

    cleaned = _INLINE_IMAGE_RE.sub(r"\1", cleaned)
    cleaned = _INLINE_LINK_RE.sub(r"\1", cleaned)
    cleaned = _REF_LINK_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_STAR_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_UNDER_RE.sub(r"\1", cleaned)
    cleaned = _STRIKE_RE.sub(r"\1", cleaned)

    if code_spans:
        escaped = re.escape(marker)
        cleaned = re.sub(
            rf"{escaped}(\d+){escaped}",
            lambda m: code_spans[int(m.group(1))],
            cleaned,
        )
    return " ".join(cleaned.split())


def extract_headings_and_summary(markdown_text: str) -> tuple[str | None, list[str], str | None]:
    """Extract ``(h1_title, h2_headings, first_summary_line)`` outside code fences."""
    lines = markdown_text.splitlines()
    body_lines = lines[frontmatter_end_index(lines) :]
    h1_title: str | None = None
    h2_headings: list[str] = []
    summary: str | None = None

    in_html_comment = False

    for kind, raw_line in iter_markdown_lines(body_lines):
        if kind is not LineKind.TEXT:
            continue

        stripped, in_html_comment = strip_html_comment_line(raw_line.strip(), in_html_comment)
        if not stripped:
            continue

        if h1_title is None:
            h1_match = _H1_RE.match(stripped)
            if h1_match:
                cleaned_h1 = _clean_inline_markdown(re.sub(r"\s+#+$", "", h1_match.group(1)))
                if cleaned_h1:
                    h1_title = cleaned_h1
                continue

        h2_match = _H2_RE.match(stripped)
        if h2_match:
            if len(h2_headings) < _MAX_SECTIONS:
                cleaned_h2 = _clean_inline_markdown(re.sub(r"\s+#+$", "", h2_match.group(1)))
                if cleaned_h2:
                    h2_headings.append(cleaned_h2)
            continue

        if (
            summary is None
            and not stripped.startswith(("#", "|", "---", "```", "~~~", ">", "![", "<"))
            and THEMATIC_BREAK_RE.fullmatch(stripped) is None
            and REF_DEF_RE.match(stripped) is None
            and stripped.lower() not in {"[[_toc_]]", "[[_tosp_]]"}
        ):
            clean_summary = _clean_inline_markdown(stripped)
            if not clean_summary:
                continue
            if len(clean_summary) > _MAX_SUMMARY_LEN:
                clean_summary = clean_summary[: _MAX_SUMMARY_LEN - 3].rstrip() + "..."
            summary = clean_summary

    return h1_title, h2_headings, summary


def _directory_parts(parent: PurePosixPath) -> tuple[str, ...]:
    return () if parent == PurePosixPath(".") else parent.parts


def _section_heading(rel_parts: tuple[str, ...]) -> str:
    if not rel_parts:
        return "General"
    return " / ".join(part.replace("-", " ").replace("_", " ").title() for part in rel_parts)


def _append_sections(lines: list[str], rendered_items: list[tuple[PurePosixPath, str]]) -> None:
    distinct_parents = {parent for parent, _ in rendered_items}
    if len(distinct_parents) <= 1:
        lines.extend(["", "## Documents", ""])
        lines.extend(bullet for _, bullet in rendered_items)
        return

    part_lists = [_directory_parts(parent) for parent in distinct_parents]
    prefix_len = 0
    for level in range(min(len(parts) for parts in part_lists)):
        first_segment = part_lists[0][level]
        if all(parts[level] == first_segment for parts in part_lists):
            prefix_len += 1
        else:
            break

    grouped: dict[str, list[str]] = defaultdict(list)
    for parent, bullet in rendered_items:
        heading = _section_heading(_directory_parts(parent)[prefix_len:])
        grouped[heading].append(bullet)

    for heading, bullets in grouped.items():
        lines.extend(["", f"## {heading}", ""])
        lines.extend(bullets)


def _read_manifest_doc(entry: DocumentEntry, root: Path) -> str | None:
    local_path = root / entry.destination
    ensure_within_root(
        root, local_path, "Document path", allow_root=False, error_cls=ConfigurationError
    )
    if not local_path.is_file():
        return None
    try:
        return local_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _strip_generated_banner(body: str) -> str:
    stripped = body.lstrip("\n")
    if stripped.startswith(GENERATED_BANNER_PREFIX):
        _, _, remainder = stripped.partition("\n")
        return remainder.strip("\n")
    return body.strip("\n")


def render_llms_txt(manifest: Manifest, state: SyncState, root: Path) -> str:
    """Render deterministic spec-compliant ``llms.txt`` for synced manifest documents."""
    if manifest.llms_txt is None:
        raise ConfigurationError("llms_txt path is not configured")
    index_parent = manifest.llms_txt.parent.as_posix()

    rendered_items: list[tuple[PurePosixPath, str]] = []

    for entry in manifest.entries:
        text = _read_manifest_doc(entry, root)
        if text is None:
            continue

        record = state.get(entry.url)
        h1_title, sections, summary = extract_headings_and_summary(text)
        record_title = record.title if record else None
        primary, fallback = (
            (h1_title, record_title)
            if entry.source in {SourceKind.AZURE_DEVOPS, SourceKind.LOCAL}
            else (record_title, h1_title)
        )
        title = primary or fallback or entry.destination.stem
        rel_dest = posixpath.relpath(entry.destination.as_posix(), start=index_parent)

        meta_parts = [entry.source.value]
        if record is not None and record.last_modified is not None:
            meta_parts.append(record.last_modified.date().isoformat())
        size_bytes = (
            record.size_bytes
            if record is not None and record.size_bytes is not None
            else len(text.encode("utf-8"))
        )
        meta_parts.append(_format_tokens(size_bytes))

        desc_parts = [f"({', '.join(meta_parts)})"]
        if summary:
            desc_parts.append(summary)
        if sections:
            desc_parts.append(f"Sections: {', '.join(sections)}")

        safe_title = title.replace("[", "\\[").replace("]", "\\]")
        safe_rel_dest = rel_dest.replace(" ", "%20")
        rendered_items.append(
            (entry.destination.parent, f"- [{safe_title}]({safe_rel_dest}): {' '.join(desc_parts)}")
        )

    lines = [
        f"# {manifest.llms_title or 'Documentation Index'}",
        "",
        "> "
        + (
            manifest.llms_description
            or "Synced technical documentation index generated by docvendor."
        ),
    ]
    _append_sections(lines, rendered_items)

    return "\n".join(lines) + "\n"


def render_llms_full_txt(manifest: Manifest, state: SyncState, root: Path) -> str:
    """Render deterministic ``llms-full.txt`` concatenating all synced Markdown docs."""
    if manifest.llms_full_txt is None:
        raise ConfigurationError("llms_full_txt path is not configured")

    lines = [
        f"# {manifest.llms_title or 'Documentation Bundle'}",
        "",
        "> "
        + (
            manifest.llms_description
            or "Full synced technical documentation bundle generated by docvendor."
        ),
    ]
    for entry in manifest.entries:
        text = _read_manifest_doc(entry, root)
        if text is None:
            continue
        raw_lines = text.splitlines()
        body = "\n".join(raw_lines[frontmatter_end_index(raw_lines) :])
        cleaned_body = _strip_generated_banner(body)
        record = state.get(entry.url)
        meta_fields = [
            f"Document: `{entry.destination.as_posix()}`",
            f"Source: `{entry.source.value}`",
            f"Upstream: `{entry.url}`",
        ]
        if record is not None and record.last_modified is not None:
            meta_fields.append(f"Updated: `{record.last_modified.date().isoformat()}`")
        lines.extend(["", "---", "", f"> {' · '.join(meta_fields)}"])
        if cleaned_body:
            lines.extend(["", cleaned_body])
    return "\n".join(lines).rstrip("\n") + "\n"


def _format_tokens(size_bytes: int) -> str:
    tokens = size_bytes // 4
    if tokens >= 1000:
        return f"~{tokens / 1000:.1f}k tokens"
    return f"~{tokens} tokens"


def _write_output_if_changed(
    rel_path: PurePosixPath, rendered: str, root: Path, label: str
) -> bool:
    target = root / rel_path
    ensure_within_root(
        root, target.parent, f"{label} directory", allow_root=True, error_cls=ConfigurationError
    )
    ensure_within_root(
        root, target, f"{label} path", allow_root=False, error_cls=ConfigurationError
    )
    try:
        existing = target.read_text(encoding="utf-8") if target.exists() else None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"Cannot read {label.lower()} file {target}: {exc}") from exc

    if existing == rendered:
        return False

    try:
        atomic_write_bytes(target, rendered.encode("utf-8"))
    except OSError as exc:
        raise ConfigurationError(f"Cannot write {label.lower()} file {target}: {exc}") from exc
    return True


def write_llms_txt(manifest: Manifest, state: SyncState, root: Path) -> bool:
    """Write ``manifest.llms_txt`` only when generated content differs. Return True if written."""
    if manifest.llms_txt is None:
        return False
    rendered = render_llms_txt(manifest, state, root)
    return _write_output_if_changed(manifest.llms_txt, rendered, root, "Index")


def write_llms_full_txt(manifest: Manifest, state: SyncState, root: Path) -> bool:
    """Write ``manifest.llms_full_txt`` only when generated content differs."""
    if manifest.llms_full_txt is None:
        return False
    rendered = render_llms_full_txt(manifest, state, root)
    return _write_output_if_changed(manifest.llms_full_txt, rendered, root, "Bundle")
