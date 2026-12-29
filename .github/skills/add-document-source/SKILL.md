---
name: add-document-source
description: "Implement and register a new DocumentSource adapter (e.g. GitHub, GitLab, Azure DevOps Wiki) in docvendor following Hexagonal Architecture, security guards, and test coverage rules. Use when extending the tool to gather docs from a new remote platform."
argument-hint: "<source-name>"
user-invocable: true
---

# Add a New `DocumentSource` Adapter

Follow these steps in order to integrate a new remote source cleanly:

1. **Inspect the contract:** Read `src/docvendor/domain/models.py`, `src/docvendor/application/ports.py`, `src/docvendor/bootstrap.py`, and an existing adapter (`src/docvendor/adapters/sources/azure_devops/`).
2. **Declare the source kind:** Add a lowercase `StrEnum` member to `SourceKind` in `src/docvendor/domain/models.py`.
3. **Build the adapter package** under `src/docvendor/adapters/sources/<name>/`:
   - `settings.py`: `BaseSettings` with `format_validation_error` and `secret_value` from `docvendor.adapters.validation`. Add the settings' secret env prefix to `_SECRET_ENV_PREFIXES` in `docvendor/adapters/validation.py` so `scrubbed_child_env()` strips it from child processes.
   - `url_parser.py` *(for HTTP sources)*: strict URL validation, safe path segment checks (reject `.`, `..`, `\`, `\x00`), and host allowlisting/origin checks (`effective_port`, `url_origin` from `docvendor.adapters.http`); for filesystem adapters, enforce `ensure_within_root` from `docvendor.adapters.filesystem`.
   - `api_client.py` *(for HTTP sources)*: `httpx.Client` with `follow_redirects=False`, `build_ssl_context(use_system_ca=...)`, `get_with_retries`, and `ensure_ok_response`. Map `3xx`/errors/invalid responses to `RemoteDocumentError` or `ExportError`.
   - `source.py`: implement `DocumentSource` (`validate`, `canonical_key`, `fetch_remote`, `export`) and factory `create_<name>_source(stack: ExitStack, manifest: Manifest, *, sources_root: Path | None = None, use_system_ca: bool = False) -> ...`. `export` must place assets under `staging_dir / assets_prefix` and link them with relative paths starting with `assets_prefix`; set `RemoteDocument.content_addressed=True` when `revision` hashes exact content so `decide()` ignores `last_modified`.
4. **Register in composition root:** Add `SourceKind.<NAME>: create_<name>_source` to `SOURCE_FACTORIES`, and the connection check of a source with a sign-in to `CONNECTION_CHECKS`, in `src/docvendor/bootstrap.py` (enforced by `tests/test_architecture.py`). Update `INFRASTRUCTURE` in `tests/test_architecture.py` if adding a new third-party dependency (respecting `[tool.uv] exclude-newer = "P12D"`).
5. **Update docs and tests:**
   - Add offline unit tests under `tests/adapters/<name>/` (`respx`, no real network).
   - Update `.env.example`, `sources.example.yaml`, and `README.md`.
6. **Run the full quality gate:** `uv run ruff format --check .`, `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90`, and `uv lock --check`.
