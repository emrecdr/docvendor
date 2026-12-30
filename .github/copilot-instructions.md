# docvendor

Syncs documentation from **Confluence** (Cloud & Data Center), **Azure DevOps Git repositories**, and **local Markdown files** (`LOCAL_DOCS_ROOT`, manifest-relative `path:`, or `collections:` with `source: local`) into repository-local, AI-agent-friendly Markdown (`sources.yaml` -> `docs/*.md`, `metadata.yaml`, optional `llms.txt`, and optional `llms-full.txt`).

The CLI command is `docvendor` (`docvendor.cli:app`).

This repository ships only `sources.example.yaml` (no `sources.yaml`); the CLI defaults to `./sources.yaml`, so pass `--sources <file>` when running it here. `docs/` holds the project's own design docs, not synced output.

## Toolchain & Rules

- **Python:** 3.14 only. Use `type X = ...`, `StrEnum`, `Self`, and `match`/`case` where they improve clarity.
- **Dependencies:** `uv` only (never call `pip`). Preserve `[tool.uv] exclude-newer = "P10D"` in `pyproject.toml`.
- **Quality gate (run after code edits):**
  - `uv run ruff format --check .`
  - `uv run ruff check .`
  - `uv run pyrefly check` (0 errors, 0 `# type: ignore`, avoid `Any`)
  - `uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90`
  - `uv lock --check`
- **Common user commands:**
  - `uv run docvendor --doctor` (validate manifest, collections, metadata, credentials, `cme`/`az` tooling, and local source files)
  - `uv run docvendor --dry-run` (preview planned sync actions)
  - `uv run docvendor` (sync changed documents cleanly)
  - `uv run docvendor --check --format markdown` (CI drift/freshness gate; exits `3` on drift or updates)
  - `uv run docvendor --check --offline` (local drift only, without network and credentials)
  - `uv run docvendor --prune-files` (also delete the files of documents that left the manifest or moved)
  - `uv run docvendor init` (write a manifest to start from)
  - `uv run docvendor ping` (try the sign-in of Confluence and Azure DevOps, without a manifest)
  - `uv run docvendor fetch <url> --out <dir>` (save one document with its origin and a conversion report)
  - `uv run docvendor fetch <file.docx|.pptx|.xlsx|.pdf> --source-url <url> --out <dir>` (the same for a downloaded file)
  - `uv run docvendor fetch <SharePoint URL> --out <dir>` (download it with Edge, in a profile of its own; `uv run docvendor sign-out` deletes that profile)
  - `uv run docvendor status <file-or-dir>...` (check if the originals of fetched documents changed; exits `3`; `--files <folder>` compares downloaded files with new copies)

## Architecture (Inward Dependencies Only)

`tests/test_architecture.py` enforces layer boundaries via AST inspection:

1. `src/docvendor/domain/` — frozen dataclasses (`slots=True`; `SyncState` is the one mutable aggregate), pure rules (`decide()`), and `SyncError` hierarchy (`ConfigurationError`, `RemoteDocumentError`, `ExportError`). **Stdlib only (no `subprocess`); never imports `application/`.**
2. `src/docvendor/application/` — `typing.Protocol` ports (`DocumentSource`, `DocumentProcessor`, `DocumentWriter`, `StateRepository`), `SyncService`, `manifest_ops`. **Imports `domain/` and stdlib only (no `subprocess`).**
3. `src/docvendor/adapters/` — YAML manifest/state loaders, atomic filesystem & root-containment helpers, shared HTTP retries/TLS/origin helpers, Markdown hygiene/provenance/cross-link processors, `llms.txt` / `llms-full.txt` writer, and source adapters (`sources/confluence/`, `sources/azure_devops/`, `sources/local/`).
4. `src/docvendor/bootstrap.py` — composition root (`SOURCE_FACTORIES`, `CONNECTION_CHECKS`, `ExitStack`, `run_doctor`, `run_sync`, `run_fetch`, `run_status`, `run_ping`), the input and overwrite rules of `fetch`, and the checks of `status`.
5. `src/docvendor/cli.py` — Typer CLI, logging, Table/JSON/Markdown output, SIGTERM handling, exit codes (`0` ok, `1` any `FAILED` document or connection — takes precedence over `3`, `2` `ConfigurationError`, failed `--doctor`, or `llms.txt` / `llms-full.txt` write failure after a sync (summary still printed), `3` `--check` found changes or drift, or `status` found a changed or missing original, `130` SIGINT/SIGTERM).

## Sync Pipeline

1. `load_manifest` -> expand local `collections` (only when `--source` is unset or `local`) -> `filter_manifest` (`--source`, `--only`) -> build only the sources the filtered manifest uses -> `validate_entries` (each source's `validate` plus a `canonical_key` duplicate check).
2. Per entry (`SyncService._sync_entry`): `fetch_remote` (metadata only) -> `is_safe_relative_id` -> `decide()` -> `export` into a writer staging dir -> processors in fixed order `AgentMarkdownProcessor` -> `CrossLinkProcessor` -> `ProvenanceProcessor` (only if `provenance_frontmatter`) -> SHA-256 of the processed bytes -> `install`.
   An unexpected error in one document becomes `FAILED`, and the others go on. Only `ConfigurationError` stops the run.
3. After the run (never on `--dry-run`/`--check`), state is reloaded and `llms.txt` / `llms-full.txt` are regenerated (written only when their content changed); skipped when `--source` excluded the manifest's `collections`.

- Confluence checks metadata over the REST API (httpx) but exports through the `cme` CLI subprocess, which has its own connection. `run_cme.py` starts it with the certificates of the computer (on by default) and with limited retries, and writes each HTTP error on stderr, because `cme` hides them. `check_page_version` refuses a page that `cme` read in an older version than expected. Azure DevOps uses the Git REST API for both. Local hashes source bytes plus referenced assets as its `revision`.
- `fetch_metadata` in `application/sync_service.py` is the only way to call `fetch_remote`: it shows that a slow source still runs.
- `application/progress.py` (`show`, `step`) gives the messages that a user sees while docvendor works. Put a step around each slow part. The CLI hides them with `--quiet` and `--format json`.
- With `--concurrency > 1`, step 2 runs on a `ThreadPoolExecutor` sharing one source instance per kind; only the main thread commits state. Keep `fetch_remote`, `export`, and `process` free of shared mutable state.
- `cme` copies an address without a host from the page, such as `/confluence/spaces/...`; `ConfluenceSource.export` adds the origin. `CONFLUENCE_BASE_URL` can contain a password: use `ConfluenceSource._public_origin`, never `netloc`, in messages and documents.
- `AzureDevOpsSource.export` saves the images that a file shows (`azure_devops/images.py`), and `CrossLinkProcessor` must not change their links. An image that cannot be read fails the document, except HTTP 404. `RepoFileRef.document_id` names the folder of the images: it is short for Windows and contains the version.
- `CrossLinkProcessor` resolves links against the full (unfiltered) manifest and the state loaded *before* the run, so `--only` runs still rewrite links to other synced docs.
- `content_sha256` hashes post-processor output and records carry no processor version: changing processor output does not re-export unchanged docs; regenerate with `--force`.
- `SyncRecord.assets_sha256` and `settings` are `None` in records of older versions, and `decide()` then does not compare them. Local edits come before a moved document, a missing file or attachment, and a changed setting (RULE-003).
- `--offline` replaces every source by `RecordedSource`, which answers with the record itself.
- `SyncService._delete_old_files` (`--prune-files`) deletes a file only when its hash and the hash of its attachments equal the record, and never a path that a synced document uses. It deletes no file of a removed document when a new document failed (it can be the same one with a new URL), and the run stops when a collection matches no file.
- A source may set `StagedDocument.title`, the title that the document gives itself, for the record.
- A source may add `StagedDocument.findings` for content that the conversion lost. The sync logs those of the kind `CHECK`; `fetch` writes them to its report.

- `docvendor fetch` (`run_fetch`) runs the same `SyncService` for one entry, with `ProvenanceRepository` as its state and `AgentMarkdownProcessor` -> `ConversionReportProcessor`. It never replaces a result without `--force`. Without `--out`, the CLI suggests `default_fetch_folder` and asks, but only in a terminal. It asks about hidden Excel sheets in the same way, just before the conversion (`ask_to_include`); without an answer, they are included and marked, and `--skip-hidden-sheets` leaves them out. `swap_outputs` removes `provenance.json` first and moves it in last, because it marks a complete result. `confluence/page_checks.py` reports what a Confluence page loses; a check whose request fails becomes a finding. The warnings of `AgentMarkdownProcessor` reach the report through `ConversionReportProcessor.add_check`.
- `docvendor status` (`run_status`) compares `provenance.json` files with their sources through `fetch_remote` and `source_change()`, and writes nothing. The recorded URL is not trusted: it passes `_url_entry` and `validate` before a request. A problem with one document is a `FAILED` result. HTTP 404 raises `DocumentNotFoundError`, a `RemoteDocumentError`. With `--files`, the recorded `input_file` is compared with the names in the folder and never opened as a path.
- `docvendor ping` (`run_ping`) runs the checks in `CONNECTION_CHECKS` with the HTTP client of each source, not its factory, so it does not start `cme`. A server with public pages answers a wrong token with HTTP 200: the Confluence check refuses the user `anonymous`, and the Azure DevOps check lists the repositories.
- `docvendor fetch <SharePoint URL>`: `local/browser.py` downloads the file with Edge or Chrome, in a profile that only docvendor uses, and `OfficeFileSource` converts it. docvendor never reads the sign-in. Never open the given address itself: `parse_sharepoint_url` builds the address of the download. A company setting can select another download folder: find the file with `_recorded_downloads`, never with a search, copy it, and never delete it. Never let two downloads share the profile, and open a window only in a terminal. `local/run_browser.py` closes the browser when docvendor ends, also when something kills docvendor. It waits for `CLOSE_SECONDS`, or Edge can forget a new sign-in. Tests use `fake_browser.py`.
- `docvendor fetch <file.docx|.pptx|.xlsx|.pdf> --source-url <url>` uses `OfficeFileSource` (`local/office.py`). MarkItDown is the optional extra `docvendor[office]`: only `local/office_converter.py` and the modules that it imports may import `markitdown`, `pptx`, `pdfplumber`, `pypdfium2` or `lxml`. `office_converter.py` sets `ORT_DISABLE_TELEMETRY` before it imports `markitdown`; keep that order. `word_repair.py` changes the Word XML before the conversion, `word_styles.py` reads what a paragraph gets from its style, `excel_sheets.py` and `excel_formats.py` read `.xlsx` files with `lxml` instead of MarkItDown, and `conversion_report.missing_words` reports words and numbers that the result does not have. `pdf_checks.py`, `powerpoint_unseen.py` and `word_colours.py` report text that a reader does not see, such as white text.

## Engineering & Security Guardrails

- Prioritize clarity over cleverness. Avoid single-use wrappers, speculative abstractions, or extra frameworks.
- Never log, print, or commit secrets (`.env`, API tokens, PATs, temporary `cme` `app_data.json`). Format Pydantic errors with `include_input=False`.
- Keep all tests offline and deterministic (fakes, `respx`, `fake_cme`, `fake_az`, `fake_browser`; `test_real_cme.py` runs the installed `cme`, and the tests with the fixture `installed_browser` the installed browser, against `127.0.0.1`). Create symlinks with the `make_symlink` fixture.
- Support Windows, macOS and Linux: run `cme` only through `_run_cme` (forces UTF-8 output), write staged files with `write_utf8`, and pass `newline="\n"` to every other `write_text` call.
- Do **not** modify `docs/gemini-code-1796981350689.md` (original immutable spec).
- When CLI options, exit codes, or env vars change, update `README.md`, `.env.example`, and `sources.example.yaml` to match `src/docvendor/cli.py`, the source `settings.py` modules, and `adapters/http.py` (`SSL_CERT_FILE`, `DOCVENDOR_USE_SYSTEM_CA`).
- `uv tool install` reads neither `uv.lock` nor `[tool.uv]` of this project. Every install command in `README.md` and `examples/ci/` therefore names the current release tag, `--python 3.14` and `--exclude-newer "10 days"` (enforced by `tests/test_release.py`). The steps are in `README.md`, section "Publish a Release".
- Before asking the user a question or requesting a decision, research, analyze, and validate the codebase first; present meaningful options with trade-offs and a clear, reasoned recommendation.

## Project records

`AGENTS.md` says when to read and write the records in `docs/project-records/`. When you review a pull request, report these two problems:

- A change that breaks a hard rule, or goes against an accepted decision, in `docs/project-records/`.
- A choice between real alternatives that has no decision record and no `Decision:` line.
