"""Pure application helpers for filtering manifests and validating entries via ports."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from docvendor.application.ports import DocumentSource
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, Manifest, SourceKind


def filter_manifest(
    manifest: Manifest,
    *,
    source_filter: SourceKind | None = None,
    only_patterns: tuple[str, ...] = (),
) -> tuple[Manifest, bool]:
    """Filter manifest entries by source kind and/or destination globs.

    Returns ``(filtered_manifest, was_filtered)``.
    """
    if source_filter is None and not only_patterns:
        return manifest, False
    filtered_entries = tuple(
        entry
        for entry in manifest.entries
        if (source_filter is None or entry.source is source_filter)
        and (
            not only_patterns
            or any(entry.destination.full_match(pattern) for pattern in only_patterns)
        )
    )
    if not filtered_entries:
        raise ConfigurationError("No manifest entries matched the provided --source/--only filters")
    return replace(manifest, entries=filtered_entries, collections=()), True


def validate_entries(manifest: Manifest, sources: Mapping[SourceKind, DocumentSource]) -> None:
    """Validate every entry with its configured source and reject duplicate logical targets."""
    errors: list[str] = []
    seen_keys: dict[str, DocumentEntry] = {}
    for entry in manifest.entries:
        source = sources[entry.source]
        try:
            source.validate(entry)
            key = source.canonical_key(entry)
        except ConfigurationError as exc:
            errors.append(f"- {entry.destination} ({entry.url}): {exc}")
            continue
        if (first := seen_keys.get(key)) is not None:
            errors.append(
                f"- {entry.destination} ({entry.url}): duplicates logical document "
                f"already configured at {first.destination} ({first.url})"
            )
        else:
            seen_keys[key] = entry
    if errors:
        raise ConfigurationError("Invalid manifest entries:\n" + "\n".join(errors))


def merge_manifest_entries(manifest: Manifest, extra_entries: Sequence[DocumentEntry]) -> Manifest:
    """Combine static manifest entries with expanded entries and verify uniqueness."""
    combined = manifest.entries + tuple(extra_entries)
    if not combined:
        raise ConfigurationError("Manifest expanded to 0 documents")

    seen_urls: dict[str, DocumentEntry] = {}
    seen_dests: dict[str, DocumentEntry] = {}
    output_targets = {
        path.as_posix().lower(): name
        for name, path in (
            ("outputs.llms_txt", manifest.llms_txt),
            ("outputs.llms_full_txt", manifest.llms_full_txt),
        )
        if path is not None
    }
    errors: list[str] = []

    for entry in combined:
        if (first_url := seen_urls.get(entry.url)) is not None:
            errors.append(
                f"- {entry.destination} ({entry.url}): duplicate url already configured at "
                f"{first_url.destination}"
            )
        else:
            seen_urls[entry.url] = entry

        dest_key = entry.destination.as_posix().lower()
        if (first_dest := seen_dests.get(dest_key)) is not None:
            errors.append(
                f"- {entry.destination} ({entry.url}): duplicate destination already configured "
                f"for {first_dest.url}"
            )
        else:
            seen_dests[dest_key] = entry

        if (output_name := output_targets.get(dest_key)) is not None:
            errors.append(f"- {entry.destination} ({entry.url}): collides with {output_name}")

    if errors:
        raise ConfigurationError("Invalid manifest entries:\n" + "\n".join(errors))
    return replace(manifest, entries=combined, collections=())
