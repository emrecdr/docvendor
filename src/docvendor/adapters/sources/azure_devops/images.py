"""Saves the images of an Azure DevOps Markdown file, and links to the saved files."""

import html
import re
from collections.abc import Callable
from itertools import groupby
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from docvendor.adapters.filesystem import flat_name
from docvendor.adapters.markdown_utils import (
    HTML_TARGET_RE,
    IMAGE_SUFFIXES,
    MARKDOWN_LINK_OR_IMAGE_RE,
    LineKind,
    frontmatter_end_index,
    iter_markdown_lines,
    mark_indented_code,
    match_link_definition,
    split_destination,
    sub_links,
)
from docvendor.adapters.processors import normalize_ado_mermaid_fences
from docvendor.adapters.sources.azure_devops.url_parser import RepoFileRef
from docvendor.domain.errors import ExportError


def _is_text(marked: tuple[LineKind, str]) -> bool:
    kind, line = marked
    return kind is LineKind.TEXT and bool(line.strip())


class ImageSaver:
    """Saves each image of one document once. `download` returns None for a missing image."""

    def __init__(
        self,
        document: RepoFileRef,
        download: Callable[[RepoFileRef], bytes | None],
        assets_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> None:
        self._document = document
        self._download = download
        self._assets_dir = assets_dir
        self._assets_prefix = assets_prefix
        self._links: dict[str, str | None] = {}  # by the path in the repository

    def save_images(self, markdown: str) -> str:
        """Return `markdown` with links to the saved images. Other links stay the same."""
        lines = markdown.splitlines(keepends=True)
        body_start = frontmatter_end_index(lines)
        out = lines[:body_start]
        # The processor does this later too. Here it marks a diagram as code.
        text = "\n".join(normalize_ado_mermaid_fences("".join(lines[body_start:]).split("\n")))
        body = mark_indented_code(iter_markdown_lines(text.splitlines(keepends=True)))
        for is_text, group in groupby(body, _is_text):
            part = "".join(line for _, line in group)
            out.append(self._rewrite_paragraph(part) if is_text else part)
        return "".join(out)

    def _rewrite_paragraph(self, text: str) -> str:
        text = sub_links(HTML_TARGET_RE, self._rewrite_tag, text)  # a tag can span lines
        return "".join(map(self._rewrite_line, text.splitlines(keepends=True)))

    def _rewrite_line(self, line: str) -> str:
        definition = match_link_definition(line)
        if definition and (link := self._saved_link(definition["target"])) is not None:
            start, end = definition.span("target")
            return f"{line[:start]}{link}{line[end:]}"
        return sub_links(MARKDOWN_LINK_OR_IMAGE_RE, self._rewrite_image, line)

    def _rewrite_tag(self, match: re.Match[str]) -> str:
        if match["tag"].lower() != "img":
            return match[0]
        link = self._saved_link(html.unescape(match["target"]))
        return match[0] if link is None else match[0].removesuffix(match["target"]) + link

    def _rewrite_image(self, match: re.Match[str]) -> str:
        bang, label, inner = match.groups()
        parts = split_destination(inner) if bang else None
        if parts is None or (link := self._saved_link(parts[0])) is None:
            return match[0]
        return f"![{label}]({link}{parts[1]})"

    def _saved_link(self, target: str) -> str | None:
        """Return the link to the saved image, or None when `target` is no image to save."""
        path, has_hash, fragment = target.partition("#")
        image = self._document.relative(path)
        if image is None or PurePosixPath(image.file_path).suffix.lower() not in IMAGE_SUFFIXES:
            return None
        if image.file_path not in self._links:
            self._links[image.file_path] = self._save(image)
        link = self._links[image.file_path]
        return None if link is None else f"{link}{has_hash}{quote(fragment, safe='=&,%')}"

    def _save(self, image: RepoFileRef) -> str | None:
        content = self._download(image)
        if content is None:
            return None
        path = PurePosixPath(image.file_path)
        name = f"{flat_name(path.stem, image.file_path)}{path.suffix.lower()}"
        try:
            self._assets_dir.mkdir(parents=True, exist_ok=True)
            (self._assets_dir / name).write_bytes(content)
        except OSError as exc:
            raise ExportError(f"cannot save the image {image.file_path}: {exc}") from exc
        return quote(str(self._assets_prefix / name))
