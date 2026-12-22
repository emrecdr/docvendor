"""Document processors for AI-agent-friendly Markdown hygiene and provenance metadata."""

import logging
import posixpath
import re
from pathlib import Path, PurePosixPath
from urllib.parse import SplitResult, unquote, urlsplit, urlunsplit

import yaml

from docvendor.adapters.http import url_origin
from docvendor.adapters.markdown_utils import (
    GENERATED_BANNER_PREFIX,
    LINK_DESTINATION_PART,
    LINK_LABEL_PART,
    LINK_TARGET_TITLE_RE,
    REF_DEF_RE,
    THEMATIC_BREAK_RE,
    LineKind,
    extract_first_h1,
    frontmatter_end_index,
    iter_markdown_lines,
    parse_frontmatter,
    split_inline_code,
    strip_html_comment_line,
)
from docvendor.adapters.sources.azure_devops.url_parser import (
    RepoFileRef,
    parse_repo_file_url,
)
from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    SpaceTitleRef,
    parse_page_url,
)
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import (
    DocumentEntry,
    Manifest,
    RemoteDocument,
    SourceKind,
    StagedDocument,
    SyncState,
)

logger = logging.getLogger(__name__)

_INVISIBLE_CHAR_TABLE = str.maketrans("", "", "\ufeff\u200b\u200c\u2060\u00ad")
_UNICODE_SPACES = (
    "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
)
_UNICODE_SPACE_TABLE = str.maketrans(_UNICODE_SPACES, " " * len(_UNICODE_SPACES))
_BACKTICK_RUN_RE = re.compile(r"`+")
_ADO_MERMAID_OPEN_RE = re.compile(r"^(\s{0,3}):::\s*mermaid\s*$", re.IGNORECASE)
_ADO_FENCE_CLOSE_RE = re.compile(r"^\s{0,3}:::\s*$")
_EMPTY_ANCHOR_RE = re.compile(
    r"<(?P<tag>a|span)\s+(?P<attrs>[^<>]+?)(?:/>|>\s*</(?P=tag)>)",
    re.IGNORECASE,
)
_ATTR_NAME_RE = re.compile(r"(?:^|\s)([a-zA-Z_:][a-zA-Z0-9_.:-]*)\s*=")
_DATA_IMAGE_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+")
_LINK_RE = re.compile(rf"(?<!!)\[({LINK_LABEL_PART}+)\]\(({LINK_DESTINATION_PART})\)")
_ATX_HEADING_RE = re.compile(r"^(\s{0,3})(#{1,6})\s+(.+?)\s*$")
_TOP_LEVEL_ATX_RE = re.compile(r"^#{1,6}\s+\S")
_SETEXT_UNDERLINE_RE = re.compile(r"^\s{0,3}(={3,}|-{3,})\s*$")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+[.)]\s")
_UNORDERED_LIST_RE = re.compile(r"^(\s*)[*+](\s+\S.*)$")
_TABLE_DELIM_MULTI_RE = re.compile(r"^\s{0,3}\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_TABLE_DELIM_SINGLE_RE = re.compile(r"^\s{0,3}\|\s*:?-{3,}:?\s*\|\s*$")


def _read_utf8(path: Path, *, newline: str | None = None) -> str:
    try:
        return path.read_text(encoding="utf-8", newline=newline)
    except (UnicodeDecodeError, OSError) as exc:
        raise ExportError(f"cannot process {path.name}: {exc}") from exc


def _write_utf8(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ExportError(f"cannot write {path.name}: {exc}") from exc


def _is_empty_anchor(attrs: str) -> bool:
    names = {name.lower() for name in _ATTR_NAME_RE.findall(attrs)}
    return ("id" in names or "name" in names) and "href" not in names


def _strip_empty_anchors_from_chunk(chunk: str) -> str:
    if "<" not in chunk:
        return chunk
    pieces: list[str] = []
    pos = 0
    for match in _EMPTY_ANCHOR_RE.finditer(chunk):
        if match.start() > pos:
            pieces.append(chunk[pos : match.start()])
        if not _is_empty_anchor(match.group("attrs")):
            pieces.append(match.group(0))
            pos = match.end()
            continue
        pos = match.end()
        had_space_before = bool(pieces and pieces[-1].endswith(" "))
        if had_space_before and pos < len(chunk) and chunk[pos] == " ":
            pos += 1
    if pos < len(chunk):
        pieces.append(chunk[pos:])
    return "".join(pieces)


def _strip_empty_anchors(line: str) -> str:
    if "<" not in line:
        return line
    out: list[str] = []
    for is_code, chunk in split_inline_code(line):
        if is_code:
            out.append(chunk)
        else:
            cleaned = _strip_empty_anchors_from_chunk(chunk)
            if cleaned.startswith(" ") and out and out[-1].endswith(" ") and cleaned != chunk:
                cleaned = cleaned[1:]
            out.append(cleaned)
    return "".join(out)


def _normalize_ado_mermaid_fences(lines: list[str]) -> list[str]:
    """Convert paired ``::: mermaid`` ... ``:::`` blocks to `` ```mermaid `` fences."""
    classified = list(iter_markdown_lines(lines))
    out: list[str] = []
    idx = 0
    total = len(classified)
    while idx < total:
        kind, raw_line = classified[idx]
        open_match = _ADO_MERMAID_OPEN_RE.match(raw_line) if kind is LineKind.TEXT else None
        if open_match is None:
            out.append(raw_line)
            idx += 1
            continue

        close_idx: int | None = None
        scan = idx + 1
        while scan < total:
            next_kind, next_line = classified[scan]
            if next_kind is not LineKind.TEXT or _ADO_MERMAID_OPEN_RE.match(next_line):
                break
            if _ADO_FENCE_CLOSE_RE.match(next_line):
                close_idx = scan
                break
            scan += 1

        if close_idx is None:
            out.append(raw_line)
            idx += 1
            continue

        indent = open_match.group(1)
        body = [classified[pos][1] for pos in range(idx + 1, close_idx)]
        max_ticks = max(
            (len(t) for line in body for t in _BACKTICK_RUN_RE.findall(line)), default=0
        )
        fence = "`" * max(3, max_ticks + 1)
        out.append(f"{indent}{fence}mermaid")
        out.extend(body)
        out.append(f"{indent}{fence}")
        idx = close_idx + 1
    return out


def _is_setext_heading_candidate(
    classified: list[tuple[LineKind, str]], idx: int
) -> tuple[bool, str]:
    """Return ``(True, atx_heading)`` if ``classified[idx:idx+2]`` is a Setext heading."""
    if (
        idx > 0
        and classified[idx - 1][0] is not LineKind.FENCE_CLOSE
        and classified[idx - 1][1].strip() != ""
    ):
        return False, ""
    raw_line = classified[idx][1]
    stripped = raw_line.strip()
    indent = raw_line[: len(raw_line) - len(raw_line.lstrip(" "))]
    if (
        not stripped
        or len(indent) >= 4  # may be an indented code block: leave untouched
        or stripped.startswith(("#", ">", "|", "<", "-", "*", "+", "!["))
        or _ORDERED_LIST_RE.match(stripped) is not None
        or REF_DEF_RE.match(stripped) is not None
        or THEMATIC_BREAK_RE.fullmatch(stripped) is not None
    ):
        return False, ""
    underline_match = _SETEXT_UNDERLINE_RE.match(classified[idx + 1][1])
    if underline_match is None:
        return False, ""
    prefix = "#" if underline_match.group(1)[0] == "=" else "##"
    # Keep the indent so a Setext heading inside a list item stays in that item.
    return True, f"{indent}{prefix} {stripped}"


def _is_table_delimiter(line: str) -> bool:
    return (
        _TABLE_DELIM_MULTI_RE.fullmatch(line) is not None
        or _TABLE_DELIM_SINGLE_RE.fullmatch(line) is not None
    )


def _split_table_row(line: str) -> tuple[str, list[str]]:
    """Split a GFM pipe-table row on unescaped ``|`` outside inline code spans."""
    stripped = line.lstrip(" ")
    indent = line[: len(line) - len(stripped)]
    content = stripped.strip()
    cells: list[str] = []
    buf: list[str] = []

    for is_code, chunk in split_inline_code(content):
        if is_code:
            buf.append(chunk)
            continue
        escaped = False
        for ch in chunk:
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\":
                buf.append(ch)
                escaped = True
            elif ch == "|":
                cells.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
    cells.append("".join(buf))

    if content.startswith("|") and cells and cells[0] == "":
        cells = cells[1:]
    if len(cells) > 1 and cells[-1] == "":
        # A raw "" last cell means the row ends with a closing pipe (with or without a
        # leading pipe); real empty cells keep their padding and are not dropped here.
        cells = cells[:-1]
    return indent, [cell.strip() for cell in cells]


def _compact_table_delimiter_cell(cell: str) -> str:
    left = ":" if cell.startswith(":") else ""
    right = ":" if cell.endswith(":") else ""
    return f"{left}---{right}"


def _format_table_block(rows: list[str]) -> list[str]:
    """Compact space-padded GFM pipe tables into dense ``| a | b |`` rows."""
    indent_hdr, hdr_cells = _split_table_row(rows[0])
    indent_delim, delim_cells = _split_table_row(rows[1])
    if not hdr_cells or len(hdr_cells) != len(delim_cells):
        return rows
    out = [
        f"{indent_hdr}| {' | '.join(hdr_cells)} |",
        f"{indent_delim}| {' | '.join(_compact_table_delimiter_cell(c) for c in delim_cells)} |",
    ]
    for row in rows[2:]:
        indent_row, row_cells = _split_table_row(row)
        if len(row_cells) > len(hdr_cells):
            out.append(row)
        else:
            # GFM pads short rows with empty cells; make that explicit.
            row_cells += [""] * (len(hdr_cells) - len(row_cells))
            out.append(f"{indent_row}| {' | '.join(row_cells)} |")
    return out


def _format_text_blocks(body_lines: list[str]) -> list[tuple[LineKind, str]]:
    """Normalize Setext headings, HRs, list markers, ATX trailing hashes, and pipe tables."""
    classified = list(iter_markdown_lines(body_lines))
    out: list[tuple[LineKind, str]] = []
    idx = 0
    total = len(classified)

    while idx < total:
        kind, line = classified[idx]
        if kind is not LineKind.TEXT:
            out.append((kind, line))
            idx += 1
            continue

        # 1. Setext -> ATX headings when paired with a standalone plain-text line
        if idx + 1 < total and classified[idx + 1][0] is LineKind.TEXT:
            is_setext, atx = _is_setext_heading_candidate(classified, idx)
            if is_setext:
                out.append((LineKind.TEXT, atx))
                idx += 2
                continue

        # 2. Compact GFM pipe tables
        if (
            not line.lstrip().startswith(">")
            and "|" in line
            and idx + 1 < total
            and classified[idx + 1][0] is LineKind.TEXT
            and _is_table_delimiter(classified[idx + 1][1])
        ):
            scan = idx + 2
            while scan < total:
                next_kind, next_line = classified[scan]
                if (
                    next_kind is not LineKind.TEXT
                    or not next_line.strip()
                    or next_line.lstrip().startswith(">")
                    or "|" not in next_line
                ):
                    break
                scan += 1
            table_rows = [classified[pos][1] for pos in range(idx, scan)]
            out.extend((LineKind.TEXT, row) for row in _format_table_block(table_rows))
            idx = scan
            continue

        # 3. Horizontal rules (checked BEFORE list markers so '* * *' -> '---')
        if THEMATIC_BREAK_RE.fullmatch(line) is not None:
            prev_kind, prev_line = out[-1] if out else (LineKind.TEXT, "")
            if (
                _SETEXT_UNDERLINE_RE.match(line) is None
                and prev_kind is LineKind.TEXT
                and prev_line.strip()
                and THEMATIC_BREAK_RE.fullmatch(prev_line) is None
                and _ATX_HEADING_RE.match(prev_line) is None
            ):
                # '***' / '___' / '- - -' right after text is a break; a bare '---'
                # there would turn the paragraph into a Setext heading.
                out.append((LineKind.TEXT, ""))
            hr_indent = line[: len(line) - len(line.lstrip(" "))]
            out.append((LineKind.TEXT, f"{hr_indent}---"))
            idx += 1
            continue

        # 4. Strip optional trailing closing hashes on ATX headings
        if atx_match := _ATX_HEADING_RE.match(line):
            indent, hashes, title_part = atx_match.groups()
            cleaned_title = re.sub(r"\s+#+$", "", title_part).strip()
            out.append(
                (LineKind.TEXT, f"{indent}{hashes} {cleaned_title}" if cleaned_title else line)
            )
            idx += 1
            continue

        # 5. Normalize unordered list bullets (* / + -> -)
        out.append((LineKind.TEXT, _UNORDERED_LIST_RE.sub(r"\1-\2", line)))
        idx += 1

    return out


def _assemble_spaced_body(formatted_lines: list[tuple[LineKind, str]]) -> list[str]:
    """Ensure single blank lines around top-level ATX headings/fences and collapse blank runs."""
    body_out: list[str] = []
    blank_run = 0
    in_top_level_fence = False
    just_closed_top_level_fence = False
    prev_was_top_level_heading = False

    for kind, line in formatted_lines:
        match kind:
            case LineKind.FENCE_OPEN:
                is_top = bool(line) and not line[0].isspace()
                if (
                    body_out
                    and body_out[-1] != ""
                    and (is_top or prev_was_top_level_heading or just_closed_top_level_fence)
                ):
                    body_out.append("")
                body_out.append(line)
                blank_run = 0
                prev_was_top_level_heading = False
                just_closed_top_level_fence = False
                in_top_level_fence = is_top
            case LineKind.FENCE_BODY:
                body_out.append(line)
            case LineKind.FENCE_CLOSE:
                body_out.append(line)
                just_closed_top_level_fence = in_top_level_fence
                in_top_level_fence = False
                blank_run = 0
                prev_was_top_level_heading = False
            case LineKind.TEXT:
                if line == "":
                    blank_run += 1
                    if blank_run == 1 and body_out:
                        body_out.append("")
                    prev_was_top_level_heading = False
                    just_closed_top_level_fence = False
                    continue
                is_top_heading = _TOP_LEVEL_ATX_RE.match(line) is not None
                if (
                    body_out
                    and body_out[-1] != ""
                    and (
                        is_top_heading or prev_was_top_level_heading or just_closed_top_level_fence
                    )
                ):
                    body_out.append("")
                body_out.append(line)
                blank_run = 0
                prev_was_top_level_heading = is_top_heading
                just_closed_top_level_fence = False

    while body_out and body_out[-1] == "":
        body_out.pop()
    return body_out


def lint_markdown_headings(text: str) -> list[str]:
    """Return non-destructive heading hierarchy notes outside frontmatter, comments, and fences."""
    lines = text.splitlines()
    body_start = frontmatter_end_index(lines)
    in_html_comment = False
    has_content = False
    has_h1 = False
    prev_level: int | None = None
    notes: list[str] = []

    for kind, raw_line in iter_markdown_lines(lines[body_start:]):
        if kind is not LineKind.TEXT:
            if kind is LineKind.FENCE_OPEN:
                has_content = True
            continue
        stripped, in_html_comment = strip_html_comment_line(raw_line.strip(), in_html_comment)
        if not stripped:
            continue
        has_content = True
        if len(raw_line) - len(raw_line.lstrip(" ")) > 3:
            continue
        if heading_match := _ATX_HEADING_RE.match(stripped):
            _, hashes, heading_text = heading_match.groups()
            level = len(hashes)
            clean_text = re.sub(r"\s+#+$", "", heading_text).strip()
            if level == 1:
                has_h1 = True
            if prev_level is not None and level > prev_level + 1:
                notes.append(f"heading level skipped (H{prev_level} -> H{level}: {clean_text})")
            prev_level = level

    if has_content and not has_h1:
        notes.insert(0, "missing top-level H1 heading (# Title)")
    return notes


def normalize_agent_markdown(text: str) -> tuple[str, int]:
    """Normalize line endings, whitespace, anchors, ADO macros, tables, headings, and fences.

    Leading YAML frontmatter and fenced code block bodies are preserved verbatim.
    Returns ``(normalized_text, base64_image_count)``.
    """
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\u2028", "\n").replace("\u2029", "\n")
    cleaned = cleaned.removeprefix("\ufeff")

    all_lines = cleaned.split("\n")
    body_start = frontmatter_end_index(all_lines)
    frontmatter_lines = [line.rstrip(" \t") for line in all_lines[:body_start]]
    mermaid_normalized = _normalize_ado_mermaid_fences(all_lines[body_start:])

    char_cleaned_lines: list[str] = []
    for kind, raw_line in iter_markdown_lines(mermaid_normalized):
        match kind:
            case LineKind.FENCE_OPEN:
                line = raw_line.translate(_INVISIBLE_CHAR_TABLE).translate(_UNICODE_SPACE_TABLE)
                char_cleaned_lines.append(line.rstrip(" \t"))
            case LineKind.FENCE_BODY | LineKind.FENCE_CLOSE:
                char_cleaned_lines.append(raw_line)
            case LineKind.TEXT:
                line = raw_line.translate(_INVISIBLE_CHAR_TABLE).translate(_UNICODE_SPACE_TABLE)
                if line.strip().lower() in {"[[_toc_]]", "[[_tosp_]]"}:
                    continue
                had_content = bool(line.strip())
                line = _strip_empty_anchors(line).rstrip(" \t")
                if line == "" and had_content:
                    continue
                char_cleaned_lines.append(line)

    body_out = _assemble_spaced_body(_format_text_blocks(char_cleaned_lines))
    if frontmatter_lines and body_out:
        output_lines = [*frontmatter_lines, "", *body_out]
    else:
        output_lines = frontmatter_lines or body_out

    normalized = ("\n".join(output_lines) + "\n") if output_lines else ""
    data_uri_count = len(_DATA_IMAGE_RE.findall(normalized))
    return normalized, data_uri_count


class AgentMarkdownProcessor:
    """Deterministic cross-source Markdown normalization for token-efficient AI consumption."""

    def process(
        self,
        staged: StagedDocument,
        entry: DocumentEntry,
        remote: RemoteDocument,  # noqa: ARG002
    ) -> None:
        # Keep CRLF visible here, so that a file with CRLF counts as changed and is rewritten.
        raw = _read_utf8(staged.markdown_file, newline="")
        normalized, data_uri_count = normalize_agent_markdown(raw)
        if data_uri_count:
            logger.warning(
                "Found %d inline base64 image URI(s) in %s (%s); consider removing embedded images",
                data_uri_count,
                entry.destination,
                entry.url,
            )
        for note in lint_markdown_headings(normalized):
            logger.warning("Markdown structure note in %s: %s", entry.destination, note)
        if normalized != raw:
            _write_utf8(staged.markdown_file, normalized)


def _split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Extract leading YAML frontmatter mapping and body when valid string-keyed YAML exists."""
    lines = text.splitlines(keepends=True)
    meta, body_start = parse_frontmatter(lines)
    return (meta, "".join(lines[body_start:])) if body_start else ({}, text)


class ProvenanceProcessor:
    """Injects lean YAML provenance frontmatter and an upstream edit banner."""

    def process(
        self,
        staged: StagedDocument,
        entry: DocumentEntry,
        remote: RemoteDocument,
    ) -> None:
        raw = _read_utf8(staged.markdown_file)
        meta, body = _split_frontmatter(raw)
        if not meta.get("title"):
            h1_title = (
                extract_first_h1(body.splitlines())
                if entry.source in {SourceKind.AZURE_DEVOPS, SourceKind.LOCAL}
                else None
            )
            meta["title"] = h1_title or remote.title or entry.destination.stem
        meta["source"] = entry.source.value
        meta["source_url"] = entry.url
        meta["revision"] = remote.revision
        if remote.last_modified is not None:
            meta["last_modified"] = remote.last_modified.isoformat()
        else:
            meta.pop("last_modified", None)

        frontmatter = yaml.safe_dump(
            meta,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ).strip()

        safe_url = entry.url.replace("-->", "-- >")
        banner = f"{GENERATED_BANNER_PREFIX} edit upstream at {safe_url} -->"

        stripped_body = body.lstrip("\n")
        if stripped_body.startswith(GENERATED_BANNER_PREFIX):
            _, _, remainder = stripped_body.partition("\n")
            stripped_body = remainder.lstrip("\n")

        parts = [f"---\n{frontmatter}\n---", banner]
        if stripped_body:
            parts.append(stripped_body.rstrip("\n"))
        result = "\n\n".join(parts) + "\n"
        _write_utf8(staged.markdown_file, result)


def _normalize_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, "")
    )


def _origin_key(parts: SplitResult) -> str:
    scheme, host, port = url_origin(parts)
    return f"{scheme}://{host}:{port if port is not None else ''}"


def _confluence_key(target: str, origin: str) -> tuple[str, ...] | None:
    try:
        ref = parse_page_url(target)
    except ConfigurationError:
        return None
    match ref:
        case PageIdRef():
            return ("confluence_id", origin, ref.page_id)
        case SpaceTitleRef():
            return ("confluence_title", origin, ref.space_key.lower(), ref.title.lower())


def _ado_ref(target: str, *, allowed_org_url: str | None = None) -> RepoFileRef | None:
    if not target.startswith(("http://", "https://")):
        return None
    try:
        return parse_repo_file_url(target, allowed_org_url=allowed_org_url)
    except ConfigurationError:
        return None


def _ado_base_key(ref: RepoFileRef) -> tuple[str, str, str, str]:
    return (ref.org_url.lower(), ref.project.lower(), ref.repository.lower(), ref.file_path)


class CrossLinkProcessor:
    """Rewrites links targeting other synced manifest docs into local relative Markdown links."""

    def __init__(
        self,
        manifest: Manifest,
        state: SyncState | None = None,
        *,
        allowed_ado_org_url: str | None = None,
    ) -> None:
        self._targets: dict[tuple[str, ...], PurePosixPath] = {}
        self._allowed_ado_org_url = allowed_ado_org_url

        for entry in manifest.entries:
            self._targets[("url", _normalize_url(entry.url))] = entry.destination
            if entry.source is SourceKind.CONFLUENCE:
                origin = _origin_key(urlsplit(entry.url))
                if (key := _confluence_key(entry.url, origin)) is not None:
                    self._targets.setdefault(key, entry.destination)
                if (
                    state is not None
                    and (record := state.get(entry.url)) is not None
                    and record.document_id.isdigit()
                ):
                    self._targets.setdefault(
                        ("confluence_id", origin, record.document_id), entry.destination
                    )
            elif (
                entry.source is SourceKind.AZURE_DEVOPS
                and (ref := _ado_ref(entry.url, allowed_org_url=self._allowed_ado_org_url))
                is not None
            ):
                base = _ado_base_key(ref)
                self._targets.setdefault(
                    ("ado", *base, ref.version_type or "", ref.version or ""),
                    entry.destination,
                )
                self._targets.setdefault(("ado_any", *base), entry.destination)
            elif entry.source is SourceKind.LOCAL and entry.url.startswith("local:"):
                local_rel = posixpath.normpath(entry.url.removeprefix("local:"))
                self._targets.setdefault(("local", local_rel), entry.destination)

    def _resolve_ado_ref(self, ref: RepoFileRef, *, relative: bool = False) -> PurePosixPath | None:
        base = _ado_base_key(ref)
        versioned_dest = self._targets.get(
            ("ado", *base, ref.version_type or "", ref.version or "")
        )
        if versioned_dest is not None:
            return versioned_dest
        # Match unversioned URLs against the synced target regardless of branch/tag,
        # but keep explicit links to a different version unchanged.
        if ref.version is None:
            return self._targets.get(("ado_any", *base))
        # A relative link only inherits its source's pinned version, so it may also resolve
        # to the same file configured without a version (the default branch).
        if relative:
            return self._targets.get(("ado", *base, "", ""))
        return None

    def _resolve_destination(
        self,
        base_target: str,
        *,
        source_origin: str | None,
        source_ado: RepoFileRef | None = None,
        source_local: str | None = None,
    ) -> PurePosixPath | None:
        if (dest := self._targets.get(("url", _normalize_url(base_target)))) is not None:
            return dest
        parts = urlsplit(base_target)
        confluence_origin = _origin_key(parts) if parts.netloc else source_origin
        if (
            confluence_origin is not None
            and (key := _confluence_key(base_target, confluence_origin)) is not None
            and (dest := self._targets.get(key)) is not None
        ):
            return dest
        if (ref := _ado_ref(base_target, allowed_org_url=self._allowed_ado_org_url)) is not None:
            return self._resolve_ado_ref(ref)
        if (
            not parts.scheme
            and not parts.netloc
            and not base_target.startswith("//")
            and not parts.query
            and parts.path
        ):
            raw_path = unquote(parts.path)
            if source_ado is not None:
                candidate = (
                    posixpath.normpath(raw_path)
                    if raw_path.startswith("/")
                    else posixpath.normpath(
                        posixpath.join(posixpath.dirname(source_ado.file_path), raw_path)
                    )
                )
                if (
                    candidate.startswith("/")
                    and candidate != "/.."
                    and not candidate.startswith("/../")
                ):
                    return self._resolve_ado_ref(
                        RepoFileRef(
                            org_url=source_ado.org_url,
                            project=source_ado.project,
                            repository=source_ado.repository,
                            file_path=candidate,
                            version_type=source_ado.version_type,
                            version=source_ado.version,
                        ),
                        relative=True,
                    )
            if source_local is not None:
                candidate = (
                    posixpath.normpath(raw_path.lstrip("/"))
                    if raw_path.startswith("/")
                    else posixpath.normpath(
                        posixpath.join(posixpath.dirname(source_local), raw_path)
                    )
                )
                if (
                    candidate not in {"", "."}
                    and candidate != ".."
                    and not candidate.startswith("../")
                ):
                    return self._targets.get(("local", candidate))
        return None

    def _rewrite_target(
        self,
        raw_target: str,
        source_dest: PurePosixPath,
        *,
        source_origin: str | None,
        source_ado: RepoFileRef | None = None,
        source_local: str | None = None,
    ) -> str | None:
        base_target, has_hash, fragment = raw_target.partition("#")
        if not base_target:
            return None
        # A "<...>" destination may contain spaces; the rewritten bare destination cannot.
        fragment = fragment.replace(" ", "%20")
        target_dest = self._resolve_destination(
            base_target,
            source_origin=source_origin,
            source_ado=source_ado,
            source_local=source_local,
        )
        if target_dest is None:
            return None
        if target_dest == source_dest:
            return f"#{fragment}" if has_hash else None
        rel_path = posixpath.relpath(
            target_dest.as_posix(), start=source_dest.parent.as_posix()
        ).replace(" ", "%20")
        return f"{rel_path}#{fragment}" if has_hash else rel_path

    def _rewrite_segment(
        self,
        segment: str,
        source_dest: PurePosixPath,
        *,
        source_origin: str | None,
        source_ado: RepoFileRef | None = None,
        source_local: str | None = None,
    ) -> str:
        if "](" not in segment:
            return segment

        def _replace(match: re.Match[str]) -> str:
            label = match.group(1)
            inner = match.group(2).strip()
            target_match = LINK_TARGET_TITLE_RE.match(inner)
            if not target_match:
                return match.group(0)
            raw_target = target_match.group("target")
            title_suffix = target_match.group("title") or ""
            rewritten = self._rewrite_target(
                raw_target,
                source_dest,
                source_origin=source_origin,
                source_ado=source_ado,
                source_local=source_local,
            )
            if rewritten is None:
                return match.group(0)
            return f"[{label}]({rewritten}{title_suffix})"

        return _LINK_RE.sub(_replace, segment)

    def _rewrite_line(
        self,
        line: str,
        source_dest: PurePosixPath,
        *,
        source_origin: str | None,
        source_ado: RepoFileRef | None = None,
        source_local: str | None = None,
    ) -> str:
        stripped_line = line.rstrip("\r\n")
        if ref_match := REF_DEF_RE.match(stripped_line):
            prefix, open_angle, raw_target, close_angle, suffix = ref_match.groups("")
            if (
                rewritten := self._rewrite_target(
                    raw_target,
                    source_dest,
                    source_origin=source_origin,
                    source_ado=source_ado,
                    source_local=source_local,
                )
            ) is not None:
                line_ending = line[len(stripped_line) :]
                return f"{prefix}{open_angle}{rewritten}{close_angle}{suffix}{line_ending}"
        parts = [
            chunk
            if is_code
            else self._rewrite_segment(
                chunk,
                source_dest,
                source_origin=source_origin,
                source_ado=source_ado,
                source_local=source_local,
            )
            for is_code, chunk in split_inline_code(line)
        ]
        return "".join(parts)

    def process(
        self,
        staged: StagedDocument,
        entry: DocumentEntry,
        remote: RemoteDocument,  # noqa: ARG002
    ) -> None:
        text = _read_utf8(staged.markdown_file)
        lines = text.splitlines(keepends=True)
        body_start = frontmatter_end_index(lines)
        out: list[str] = list(lines[:body_start])
        source_origin = (
            _origin_key(urlsplit(entry.url)) if entry.source is SourceKind.CONFLUENCE else None
        )
        source_ado = (
            _ado_ref(entry.url, allowed_org_url=self._allowed_ado_org_url)
            if entry.source is SourceKind.AZURE_DEVOPS
            else None
        )
        source_local = (
            entry.url.removeprefix("local:")
            if entry.source is SourceKind.LOCAL and entry.url.startswith("local:")
            else None
        )

        for kind, line in iter_markdown_lines(lines[body_start:]):
            if kind is LineKind.TEXT:
                out.append(
                    self._rewrite_line(
                        line,
                        entry.destination,
                        source_origin=source_origin,
                        source_ado=source_ado,
                        source_local=source_local,
                    )
                )
            else:
                out.append(line)

        rewritten = "".join(out)
        if rewritten != text:
            _write_utf8(staged.markdown_file, rewritten)
