---
name: "Domain and Application Layers"
description: "Enforce Clean/Hexagonal boundaries, frozen domain invariants, and Protocol ports across domain/ and application/."
applyTo: "src/docvendor/domain/**/*.py,src/docvendor/application/**/*.py"
---

# Domain & Application Guidelines

- **Strict import boundary:** `domain/` must not import `docvendor.application`; neither layer may import `docvendor.adapters`, `docvendor.bootstrap`, `docvendor.cli`, or the `INFRASTRUCTURE` modules (`httpx`, `yaml`, `pydantic`, `pydantic_settings`, `typer`, `subprocess`, `truststore`, `confluence_markdown_exporter`). This is verified by `tests/test_architecture.py`.
- **Immutable value objects:** Model domain values with `@dataclass(frozen=True, slots=True)` (`SyncState` is the one mutable aggregate). Expose immutable collections (`frozenset`, `tuple`) rather than mutable `set` or `list` attributes/properties.
- **Invariants at construction:** Validate non-negative byte sizes (`>= 0`) and timezone-aware `datetime` values in `__post_init__`. Note: keep `RemoteDocument.document_id` traversal validation inside `SyncService._sync_entry` via `is_safe_relative_id` so unsafe remote payloads surface as `RemoteDocumentError` -> `SyncStatus.FAILED`.
- **Protocols over inheritance:** Define external capabilities as small `typing.Protocol` interfaces in `application/ports.py` rather than base classes.
- **Deterministic state & concurrency:** Keep `SyncService` UI-agnostic (report progress via `on_document_done` callbacks) and, only when a document exported, commit `state_repository.save(state)` on the main thread right after it completes (pruning also saves), so interrupted runs keep progress without worker lock contention. Skipped, drifted, failed, and dry-run documents never rewrite `metadata.yaml`, so no-op runs produce no CI diff.
