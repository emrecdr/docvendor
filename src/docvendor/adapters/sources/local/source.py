"""DocumentSource implementation for locally stored Markdown files."""

import hashlib
import logging
import os
import re
import shutil
from collections.abc import Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from docvendor.adapters.filesystem import ensure_within_root, is_file
from docvendor.adapters.markdown_utils import (
    LINK_TARGET_TITLE_RE,
    MARKDOWN_LINK_OR_IMAGE_RE,
    REF_DEF_RE,
    LineKind,
    frontmatter_end_index,
    iter_markdown_lines,
    split_inline_code,
)
from docvendor.adapters.sources.local.settings import load_local_settings
from docvendor.domain.errors import (
    ConfigurationError,
    ExportError,
    RemoteDocumentError,
    SyncError,
)
from docvendor.domain.models import (
    AttachmentsExportMode,
    DocumentEntry,
    LocalCollection,
    Manifest,
    RemoteDocument,
    SourceKind,
    StagedDocument,
)

logger = logging.getLogger(__name__)

LOCAL_URI_PREFIX = "local:"
_ATTACHMENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".bmp",
        ".ico",
        ".avif",
        ".pdf",
        ".csv",
        ".tsv",
        ".xlsx",
        ".xls",
        ".docx",
        ".pptx",
        ".drawio",
        ".zip",
    }
)


def parse_local_uri(url: str) -> PurePosixPath:
    """Parse and validate a canonical ``local:<relpath>.md`` document identifier."""
    if not url.startswith(LOCAL_URI_PREFIX):
        raise ConfigurationError(f"Unsupported local document identifier: {url!r}")
    raw = url.removeprefix(LOCAL_URI_PREFIX)
    if not raw or "\\" in raw or "\x00" in raw:
        raise ConfigurationError(f"Invalid local document path: {url!r}")
    rel_path = PurePosixPath(raw)
    if rel_path.is_absolute() or ".." in rel_path.parts or rel_path.as_posix() in {"", "."}:
        raise ConfigurationError(f"Local source path must stay within source root: {url!r}")
    if rel_path.suffix.lower() != ".md":
        raise ConfigurationError(f"Local source path must end with .md: {url!r}")
    return rel_path


def _local_document_id(rel_path: PurePosixPath) -> str:
    """Return a flat, safe, deterministic ID for asset staging without folder collisions."""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", rel_path.stem).strip("-") or "doc"
    digest = hashlib.sha256(rel_path.as_posix().encode("utf-8")).hexdigest()[:10]
    return f"{slug[:40]}-{digest}"


class LocalSource:
    """Tracks local Markdown files via content SHA-256 and copies referenced local assets."""

    def __init__(
        self,
        source_root: Path,
        dest_root: Path,
        *,
        attachments_export: AttachmentsExportMode = AttachmentsExportMode.REFERENCED,
    ) -> None:
        self._source_root = source_root.resolve()
        self._dest_root = dest_root.resolve()
        self._attachments_export = attachments_export

    @property
    def source_root(self) -> Path:
        return self._source_root

    def _source_path(
        self, entry: DocumentEntry, *, error_cls: type[SyncError]
    ) -> tuple[PurePosixPath, Path]:
        try:
            rel_path = parse_local_uri(entry.url)
        except ConfigurationError as exc:
            if error_cls is ConfigurationError:
                raise
            raise error_cls(str(exc)) from exc
        candidate = self._source_root / rel_path
        ensure_within_root(
            self._source_root, candidate, "Local source path", allow_root=False, error_cls=error_cls
        )
        return rel_path, candidate

    def _resolve_local_asset(
        self,
        raw_target: str,
        source_file: Path,
        *,
        is_image: bool,
        error_cls: type[SyncError],
        check_root: bool = True,
    ) -> Path | None:
        base_target, _, _ = raw_target.partition("#")
        if not base_target:
            return None
        parts = urlsplit(base_target)
        if parts.scheme or parts.netloc or base_target.startswith("//") or parts.query:
            return None
        decoded = unquote(parts.path)
        if not decoded:
            return None
        candidate = (
            self._source_root / decoded.lstrip("/")
            if decoded.startswith("/")
            else source_file.parent / decoded
        )
        if not is_image and candidate.suffix.lower() not in _ATTACHMENT_EXTENSIONS:
            return None
        if "\x00" in decoded:  # resolve() would raise a bare ValueError
            raise error_cls(
                f"Referenced local asset cannot be resolved: NUL byte in {raw_target!r}"
            )
        if check_root:
            ensure_within_root(
                self._source_root,
                candidate,
                "Referenced local asset",
                allow_root=False,
                error_cls=error_cls,
            )
        return candidate.resolve()

    def validate(self, entry: DocumentEntry) -> None:
        _, source_file = self._source_path(entry, error_cls=ConfigurationError)
        if source_file.resolve() == (self._dest_root / entry.destination).resolve():
            raise ConfigurationError(
                f"Local source path cannot equal destination: {entry.destination}"
            )

    def check_files_exist(self, entries: Sequence[DocumentEntry]) -> list[str]:
        """Return messages for any local manifest entries whose source file is missing."""
        missing: list[str] = []
        for entry in entries:
            if entry.source is not SourceKind.LOCAL:
                continue
            try:
                _, source_file = self._source_path(entry, error_cls=ConfigurationError)
            except ConfigurationError as exc:
                missing.append(f"{entry.destination} ({entry.url}): {exc}")
                continue
            if not source_file.is_file():
                missing.append(
                    f"{entry.destination} ({entry.url}): file not found at {source_file}"
                )
        return missing

    def expand_collections(
        self, collections: Sequence[LocalCollection]
    ) -> tuple[DocumentEntry, ...]:
        """Expand local folder/glob rules into deterministic ``DocumentEntry`` items."""
        expanded: list[DocumentEntry] = []
        for col in collections:
            base_dir = (
                self._source_root
                if col.source_dir == PurePosixPath(".")
                else self._source_root / col.source_dir
            )
            ensure_within_root(
                self._source_root,
                base_dir,
                "Local collection source_dir",
                allow_root=True,
                error_cls=ConfigurationError,
            )
            if not base_dir.is_dir():
                raise ConfigurationError(f"Local collection directory not found: {base_dir}")

            dest_dir = self._dest_root / col.destination_dir
            ensure_within_root(
                self._dest_root,
                dest_dir,
                "Local collection destination_dir",
                allow_root=False,
                error_cls=ConfigurationError,
            )
            base_resolved = base_dir.resolve()
            dest_resolved = dest_dir.resolve()
            if dest_resolved.is_relative_to(base_resolved) or base_resolved.is_relative_to(
                dest_resolved
            ):
                raise ConfigurationError(
                    f"Local collection source_dir ({col.source_dir}) and destination_dir "
                    f"({col.destination_dir}) must not overlap"
                )

            matched: list[Path] = []
            for candidate in base_dir.glob(col.glob):
                if not candidate.is_file() or candidate.suffix.lower() != ".md":
                    continue
                ensure_within_root(
                    self._source_root,
                    candidate,
                    "Local collection file",
                    allow_root=False,
                    error_cls=ConfigurationError,
                )
                matched.append(candidate)

            matched.sort(key=lambda p: p.relative_to(base_dir).as_posix())
            if not matched:
                logger.warning(
                    "Local collection %s matched 0 Markdown files (glob=%r)",
                    col.source_dir,
                    col.glob,
                )

            for match in matched:
                rel_from_root = PurePosixPath(match.relative_to(self._source_root).as_posix())
                rel_from_base = PurePosixPath(match.relative_to(base_dir).as_posix())
                expanded.append(
                    DocumentEntry(
                        source=SourceKind.LOCAL,
                        url=f"{LOCAL_URI_PREFIX}{rel_from_root.as_posix()}",
                        destination=col.destination_dir / rel_from_base,
                    )
                )
        return tuple(expanded)

    def canonical_key(self, entry: DocumentEntry) -> str:
        _, source_file = self._source_path(entry, error_cls=ConfigurationError)
        return f"local:{os.path.normcase(source_file.resolve().as_posix())}"

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        rel_path, source_file = self._source_path(entry, error_cls=RemoteDocumentError)
        if not source_file.is_file():
            raise RemoteDocumentError(f"Local Markdown file not found: {source_file}")
        try:
            stat_result = source_file.stat()
            raw_bytes = source_file.read_bytes()
        except OSError as exc:
            raise RemoteDocumentError(
                f"Cannot read local Markdown file {source_file}: {exc}"
            ) from exc

        last_modified = datetime.fromtimestamp(stat_result.st_mtime, tz=UTC).replace(microsecond=0)
        hasher = hashlib.sha256(raw_bytes)

        if self._attachments_export is AttachmentsExportMode.REFERENCED:
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RemoteDocumentError(
                    f"Local Markdown file is not valid UTF-8 ({source_file}): {exc}"
                ) from exc
            assets = self._collect_referenced_assets(text, source_file)
            for asset_path in sorted(
                assets, key=lambda p: p.relative_to(self._source_root).as_posix()
            ):
                rel_asset = asset_path.relative_to(self._source_root).as_posix()
                try:
                    asset_bytes = asset_path.read_bytes()
                except OSError as exc:
                    raise RemoteDocumentError(
                        f"Cannot read referenced local asset {asset_path}: {exc}"
                    ) from exc
                hasher.update(b"\0asset\0" + rel_asset.encode("utf-8") + b"\0" + asset_bytes)

        return RemoteDocument(
            document_id=_local_document_id(rel_path),
            title=rel_path.name,
            revision=hasher.hexdigest(),
            last_modified=last_modified,
            content_addressed=True,
        )

    def _collect_referenced_assets(self, text: str, source_file: Path) -> set[Path]:
        lines = text.splitlines(keepends=True)
        body_start = frontmatter_end_index(lines)
        found: set[Path] = set()
        for kind, line in iter_markdown_lines(lines[body_start:]):
            if kind is not LineKind.TEXT:
                continue
            if ref_match := REF_DEF_RE.match(line.rstrip("\r\n")):
                candidate = self._resolve_local_asset(
                    ref_match.group("target"),
                    source_file,
                    is_image=False,
                    error_cls=RemoteDocumentError,
                )
                if candidate is not None and is_file(candidate):
                    found.add(candidate)
                continue
            if "](" not in line:
                continue
            for is_code, chunk in split_inline_code(line):
                if is_code:
                    continue
                for match in MARKDOWN_LINK_OR_IMAGE_RE.finditer(chunk):
                    bang, _, raw_inner = match.groups()
                    target_match = LINK_TARGET_TITLE_RE.match(raw_inner.strip())
                    if target_match is None:
                        continue
                    candidate = self._resolve_local_asset(
                        target_match.group("target"),
                        source_file,
                        is_image=(bang == "!"),
                        error_cls=RemoteDocumentError,
                    )
                    if candidate is not None and is_file(candidate):
                        found.add(candidate)
        return found

    def _stage_asset(
        self,
        candidate: Path,
        assets_dir: Path,
        copied_names: dict[Path, str],
        used_names: dict[str, Path],
    ) -> str:
        if (existing := copied_names.get(candidate)) is not None:
            return existing
        base_name = candidate.name
        if base_name.lower() in used_names:
            rel_posix = candidate.relative_to(self._source_root).as_posix()
            digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:8]
            staged_name = f"{candidate.stem}-{digest}{candidate.suffix}"
        else:
            staged_name = base_name
        used_names[staged_name.lower()] = candidate
        copied_names[candidate] = staged_name
        assets_dir.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(candidate, assets_dir / staged_name)
        except OSError as exc:
            raise ExportError(f"Cannot stage local asset {candidate}: {exc}") from exc
        return staged_name

    @staticmethod
    def _staged_target(raw_target: str, staged_name: str, assets_prefix: PurePosixPath) -> str:
        # A "<...>" destination's fragment may contain spaces too; encode them with the path.
        _, has_hash, fragment = raw_target.partition("#")
        return f"{assets_prefix.as_posix()}/{staged_name}{has_hash}{fragment}".replace(" ", "%20")

    def _rewrite_asset_link(
        self,
        match: re.Match[str],
        *,
        source_file: Path,
        entry_url: str,
        assets_dir: Path,
        assets_prefix: PurePosixPath,
        copied_names: dict[Path, str],
        used_names: dict[str, Path],
    ) -> str:
        bang, label, raw_inner = match.groups()
        target_match = LINK_TARGET_TITLE_RE.match(raw_inner.strip())
        if target_match is None:
            return match.group(0)
        raw_target = target_match.group("target")
        title_suffix = target_match.group("title") or ""
        is_image = bang == "!"

        if self._attachments_export is AttachmentsExportMode.DISABLED:
            candidate = self._resolve_local_asset(
                raw_target,
                source_file,
                is_image=is_image,
                error_cls=ExportError,
                check_root=not is_image,
            )
            if candidate is None or (not is_image and not is_file(candidate)):
                return match.group(0)
            kind = "Image" if is_image else "Attachment"
            label_clean = label.strip()
            return f"[{kind} omitted: {label_clean}]" if label_clean else f"[{kind} omitted]"

        candidate = self._resolve_local_asset(
            raw_target, source_file, is_image=is_image, error_cls=ExportError
        )
        if candidate is None:
            return match.group(0)
        if not is_file(candidate):
            if is_image:
                logger.warning(
                    "Referenced local asset not found: %s (in %s)", raw_target, entry_url
                )
            return match.group(0)

        staged_name = self._stage_asset(candidate, assets_dir, copied_names, used_names)
        new_target = self._staged_target(raw_target, staged_name, assets_prefix)
        return f"{bang}[{label}]({new_target}{title_suffix})"

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,  # noqa: ARG002
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        _, source_file = self._source_path(entry, error_cls=ExportError)
        if not source_file.is_file():
            raise ExportError(f"Local Markdown file not found: {source_file}")
        try:
            text = source_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ExportError(f"Cannot read local Markdown file {source_file}: {exc}") from exc

        lines = text.splitlines(keepends=True)
        body_start = frontmatter_end_index(lines)
        out: list[str] = list(lines[:body_start])
        assets_dir = staging_dir / assets_prefix
        copied_names: dict[Path, str] = {}
        used_names: dict[str, Path] = {}

        for kind, line in iter_markdown_lines(lines[body_start:]):
            if kind is not LineKind.TEXT:
                out.append(line)
                continue
            stripped_line = line.rstrip("\r\n")
            if self._attachments_export is AttachmentsExportMode.REFERENCED and (
                ref_match := REF_DEF_RE.match(stripped_line)
            ):
                prefix, open_angle, raw_target, close_angle, suffix = ref_match.groups("")
                candidate = self._resolve_local_asset(
                    raw_target, source_file, is_image=False, error_cls=ExportError
                )
                if candidate is not None and is_file(candidate):
                    staged_name = self._stage_asset(candidate, assets_dir, copied_names, used_names)
                    new_target = self._staged_target(raw_target, staged_name, assets_prefix)
                    line_ending = line[len(stripped_line) :]
                    out.append(
                        f"{prefix}{open_angle}{new_target}{close_angle}{suffix}{line_ending}"
                    )
                    continue
            if "](" not in line:
                out.append(line)
                continue
            out.append(
                "".join(
                    chunk
                    if is_code
                    else MARKDOWN_LINK_OR_IMAGE_RE.sub(
                        lambda m: self._rewrite_asset_link(
                            m,
                            source_file=source_file,
                            entry_url=entry.url,
                            assets_dir=assets_dir,
                            assets_prefix=assets_prefix,
                            copied_names=copied_names,
                            used_names=used_names,
                        ),
                        chunk,
                    )
                    for is_code, chunk in split_inline_code(line)
                )
            )

        markdown_file = staging_dir / "document.md"
        try:
            markdown_file.write_text("".join(out), encoding="utf-8", newline="\n")
        except OSError as exc:
            raise ExportError(f"Cannot stage {entry.url}: {exc}") from exc
        return StagedDocument(
            markdown_file=markdown_file,
            assets_dir=assets_dir if copied_names else None,
        )


def create_local_source(
    stack: ExitStack,
    manifest: Manifest,
    *,
    sources_root: Path | None = None,
    use_system_ca: bool = False,
) -> LocalSource:
    """Factory used by the composition root."""
    del stack, use_system_ca
    settings = load_local_settings()
    dest_root = (sources_root or Path.cwd()).resolve()
    source_root = settings.root if settings.root is not None else dest_root
    return LocalSource(source_root, dest_root, attachments_export=manifest.attachments_export)
