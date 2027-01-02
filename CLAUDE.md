# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

## Overview

`docvendor` (package and CLI command) syncs documentation from Confluence (Cloud & Data Center), Azure DevOps Git repositories, and local Markdown files (`LOCAL_DOCS_ROOT`, manifest-relative `path:`, or `collections:` with `source: local`) into repository-local Markdown files (`sources.yaml` -> `docs/*.md`, `metadata.yaml`, optional `llms.txt`, and optional `llms-full.txt`). Synced `.md` files target AI coding assistants and LLM agents, prioritizing clean semantic Markdown, token efficiency, provenance metadata, and deterministic paths. `docvendor fetch` saves one document, also a SharePoint document or a downloaded Word, PowerPoint, Excel or PDF file, with its origin and a conversion report.

This repository ships only `sources.example.yaml` (no `sources.yaml`); the CLI defaults to `./sources.yaml`, so pass `--sources <file>` when running it here. `docs/` in this repo holds the project's own design docs, not synced output.

## Commands

Use `uv` for all environment and package operations (never call `pip`; preserve `[tool.uv] exclude-newer = "P10D"` in `pyproject.toml`):

```bash
# Install / sync environment (Python 3.14)
uv sync

# Operate CLI
uv run docvendor --doctor                  # pre-flight check (manifest, collections, metadata, auth, cme/az, local files)
uv run docvendor --dry-run                 # preview planned exports/skips/drift
uv run docvendor                           # run sync
uv run docvendor --check --format markdown # CI gate (exits 3 on upstream changes or local drift)
uv run docvendor --check --offline         # local drift only, without network and credentials
uv run docvendor --prune-files             # also delete the files of documents that left or moved
uv run docvendor init                      # write a manifest to start from
uv run docvendor ping                      # try the sign-in of Confluence and Azure DevOps, without a manifest
uv run docvendor fetch <url> --out <dir>   # save one document with its origin and a conversion report
uv run docvendor fetch <file.docx|.pptx|.xlsx|.pdf> --source-url <url> --out <dir>
uv run docvendor fetch <SharePoint URL> --out <dir> # download it with Edge, in a profile of its own
uv run docvendor sign-out                  # delete that profile with the SharePoint sign-in
uv run docvendor status <file-or-dir>...   # check if the originals of fetched documents changed (exits 3)
uv run docvendor status <dir> --files <folder> # also compare downloaded files with new copies in this folder

# Full quality gate (run after code edits)
uv run ruff format --check .
uv run ruff check .
uv run pyrefly check
uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90
uv lock --check

# Targeted test file / single test
uv run pytest tests/path/to/test_file.py
uv run pytest tests/path/to/test_file.py::test_name   # or -k "pattern"
```

## Architecture & Shared Helpers

Inward-only dependencies are enforced by `tests/test_architecture.py` via AST inspection:

- `src/docvendor/domain/`: frozen dataclasses (`slots=True`; `SyncState` is the one mutable aggregate), `decide()` change detection, `SyncError` hierarchy (`ConfigurationError`, `RemoteDocumentError`, `ExportError`). Stdlib only (no `subprocess`); never imports `application/`.
- `src/docvendor/application/`: `typing.Protocol` ports (`DocumentSource`, `DocumentProcessor`, `DocumentWriter`, `StateRepository`), `SyncService`, `manifest_ops`. Imports `domain/` and stdlib only (no `subprocess`).
- `src/docvendor/adapters/`: YAML loaders, filesystem storage, HTTP helpers, Markdown processors/utilities, `llms.txt` / `llms-full.txt` writer, and source adapters (`sources/confluence/`, `sources/azure_devops/`, `sources/local/`).
- `src/docvendor/bootstrap.py`: composition root (`SOURCE_FACTORIES`, `CONNECTION_CHECKS`, `ExitStack`, `run_doctor`, `run_sync`, `run_fetch`, `run_status`, `run_ping`), the input and overwrite rules of `fetch`, and the checks of `status`.
- `src/docvendor/cli.py`: Typer CLI (the root command syncs, `init`, `ping`, `fetch`, `sign-out` and `status` are subcommands), logging, Table/JSON/Markdown output, SIGTERM unwind, exit codes (`0` ok, `1` any `FAILED` document or connection — takes precedence over `3`, `2` `ConfigurationError`, failed `--doctor`, or `llms.txt` / `llms-full.txt` write failure after a sync (summary still printed), `3` `--check` found changes or drift, or `status` found a changed or missing original, `130` SIGINT/SIGTERM).

### Sync pipeline (`bootstrap.run_sync` -> `SyncService`)

1. `load_manifest` -> expand local `collections` into entries (only when `--source` is unset or `local`) -> `filter_manifest` (`--source`, `--only`) -> build only the sources the filtered manifest uses -> `validate_entries` (each source's `validate` plus a `canonical_key` duplicate check).
2. Per entry in `SyncService._sync_entry`: `fetch_remote` (metadata only) -> `is_safe_relative_id` -> `decide()` -> `export` into a writer staging dir -> processors in fixed order `AgentMarkdownProcessor` -> `CrossLinkProcessor` -> `ProvenanceProcessor` (only if `provenance_frontmatter`) -> SHA-256 of the processed bytes -> `install`.
   A document that fails does not stop the others, also after an error that nobody expected: it becomes `FAILED`, and `--verbose` shows the traceback. Only `ConfigurationError`, such as a missing sign-in, stops the run.
3. After the run (never on `--dry-run`/`--check`), state is reloaded and `llms.txt` / `llms-full.txt` are regenerated (written only when their content changed); skipped when `--source` excluded the manifest's `collections`.

- Confluence checks metadata over the REST API (`confluence/api_client.py`, httpx, which also reads the details for `fetch`) but exports through the `cme` CLI subprocess (`cme_exporter.py`), which has its own connection. docvendor starts it through `run_cme.py`, which gives it the certificates of the computer (`trusts_system_ca`, on by default) and limits its retries: without the limit, `cme` tries again for ever when a certificate is not trusted. For each failed connection, `cme` says that the credentials are wrong: `_error_text` puts the real cause first. For a page that it cannot read, `cme` hides the HTTP error, so `run_cme.py` writes each one on stderr, and `_failure` turns HTTP 410 into advice. Azure DevOps uses the Git REST API for both (PAT or `az` CLI token). Local hashes source bytes plus referenced assets as its `revision`.
- With `--concurrency > 1`, step 2 runs on a `ThreadPoolExecutor` sharing one source instance per kind; only the main thread commits state. Keep `fetch_remote`, `export`, and `process` free of shared mutable state.
- `check_page_version` compares the version in the lockfile of `cme` with the expected revision. Just after an edit, Confluence can still give `cme` the old page, and docvendor would record it as the new one.
- `cme` copies an address without a host from the page, such as `/confluence/spaces/...`; `ConfluenceSource.export` adds the origin. `CONFLUENCE_BASE_URL` can contain a password: use `ConfluenceSource._public_origin`, never `netloc`, in messages and documents.
- `AzureDevOpsSource.export` saves the images that a file shows (`azure_devops/images.py`), and `CrossLinkProcessor` must not change their links (`_LinkingDocument.saved_files`). An image that cannot be read fails the document, except HTTP 404: the revision stays the same, so no later run would add the image. `RepoFileRef.document_id` names the folder of the images, so it is short for Windows and contains the version.
- `CrossLinkProcessor` resolves links against the full (unfiltered) manifest and the state loaded *before* the run, so `--only` runs still rewrite links to other synced docs.
- `content_sha256` hashes post-processor output and records carry no processor version: changing processor output does not re-export unchanged docs; regenerate with `--force`.
- `SyncRecord.assets_sha256` and `settings` (`Manifest.output_settings`) are `None` in records of older versions, and `decide()` then does not compare them. Local edits come before a moved document, a missing file or attachment, and a changed setting, because only a change at the source may replace an edit (RULE-003).
- `--offline` replaces every source by `RecordedSource`, which answers with the record itself, so only local changes are left. `collections` come from the records, because a pipeline may not have the folder.
- `SyncService._delete_old_files` (`--prune-files`) runs after all documents, on the main thread. It deletes a file only when its hash and the hash of its attachments equal the record, and never a path that a synced document uses. It compares paths without case and Unicode form, because they are one file on Windows and macOS. "Not in the manifest" does not always mean "removed": a URL can change, and a collection can match no file by mistake (`_refuse_empty_collections` then stops the run). In both cases it deletes no file of a removed document. An interrupted run names the old files of moved documents, because no record knows them any more.

### One document (`bootstrap.run_fetch`)

`docvendor fetch` runs the same `SyncService` with a manifest of one entry, `ProvenanceRepository` (`provenance.json`) as its state, and `AgentMarkdownProcessor` -> `ConversionReportProcessor` as processors. It builds the result in a temporary folder inside `--out`, then `swap_outputs` moves it in. `provenance.json` marks a complete result, so it is removed first and moved in last. After an error, `swap_outputs` puts the old files back. When that fails too, it keeps them in a folder in `--out` and names it in the error.

- Without `--out`, the CLI asks before it uses `default_fetch_folder`, and only in a terminal: an agent or a pipeline cannot answer, so it gets a `ConfigurationError` with the folder. The name comes from the address, without a request. Its last part stands for the document, so that a later fetch finds the earlier result, also with a new title. A `/display/<SPACE>/<Title>` address has no page id, so a new title gives a new folder there.
- Hidden sheets of an Excel file: `run_fetch` calls `ask_to_include` with their names just before the conversion, so a `SKIPPED` document gives no question. The CLI passes it only in a terminal. Without it, they are included and marked in `source.md`. For sheets that are left out, `_Workbook.text` also removes their words, or `missing_words` would show private words in the report.
- Without `--force`, `fetch` never replaces a result: unchanged is `SKIPPED`, everything else is a `ConfigurationError`. Another document in the folder stops it even with `--force`.
- A source may set `StagedDocument.title`, the title that the document gives itself. The record then has it instead of `RemoteDocument.title`. Do not use the title property of an Office or PDF file: it is mostly a default.
- A source may add `StagedDocument.findings`. The sync logs those of the kind `CHECK` and puts all of them in `DocumentResult.findings`; `fetch` writes them to its report. `confluence/page_checks.py` does this for Confluence: it reports every macro that is not in `_SAFE_MACROS`, and the words of the stored page that the result does not have. A check whose request fails becomes a finding, never an error.
- `AgentMarkdownProcessor` logs its warnings. `fetch` also gives it `ConversionReportProcessor.add_check`, so that they are in the report: hidden characters are already removed when the report is built. The sync shares its processors between threads, so it passes nothing.
- `Manifest.conversion_details` is true only for `fetch`. The Confluence source then also reports attachments, comments and links to Confluence.
- A downloaded file uses `OfficeFileSource` (`local/office.py`) with source `local`, not a `SOURCE_FACTORIES` entry. MarkItDown is the optional extra `docvendor[office]`: only `office_converter.py` and the modules that it imports may import `markitdown`, `pptx`, `pdfplumber`, `pypdfium2` or `lxml`, and `office.py` imports it inside `export` (`tests/test_architecture.py` checks that docvendor starts without them).
- A SharePoint document is a downloaded file that the browser downloads: `_fetch_from_sharepoint` calls `downloaded_file` (`local/browser.py`) and then takes the same way, with source `local`. The record, the report and `status --files` need nothing new.
- The browser is signed in, and the address can come from a pull request. So docvendor never opens the address itself: `parse_sharepoint_url` (`local/sharepoint.py`) builds the address of a download from it, and refuses everything that is not one document. It gives one address for all links to a document, except for a sharing link, which hides the path. Compare addresses with `address_key`. `is_sharepoint` accepts only known characters in the host: Python and a browser read an address with a backslash in different ways.
- docvendor never reads the sign-in, and does not use the normal profile of the browser. Two downloads must not share a profile (`_only_one_download`): the browser would open the second address in the first window, and the wrong document would get the address. docvendor starts the browser through `run_browser.py`, which closes it when docvendor ends, also when something kills docvendor. Otherwise the browser would keep the profile, and no later download would work. A company setting (`DownloadDirectory`) can select another download folder, and a sign-in can add a second profile. So `_prepare` writes its settings into each profile, and `_recorded_downloads` also reads where the browser saved the files of this run, from the `History` of the profile of docvendor. Never search the Downloads folder instead: docvendor would have to guess. The file there belongs to the user, so docvendor copies it and never deletes it. docvendor closes the browser as a person does, and waits for `CLOSE_SECONDS`: after an earlier hard stop, Edge on Windows forgot a new sign-in.
- Only a person can use the window, so the CLI sets `open_window` only in a terminal. No test may open a window: the fixture `no_browser` stops it, `fake_browser.py` stands in for the browser, and the tests with the fixture `installed_browser` run the real one without a window.
- `office_converter.py` registers one MarkItDown converter for the file type. The default setup returns garbage for a broken file. It sets `ORT_DISABLE_TELEMETRY` before the import of `markitdown`: keep that order, or ONNX Runtime sends usage data to Microsoft. `word_repair.py` changes the Word XML before the conversion, because MarkItDown drops or moves some content without an error. It also repairs the footnotes and endnotes, and counts headings and tables, which the result must have too. Links are compared by address (`_lost_links`), because the converter joins two links to one address and makes a link of a field. `word_styles.py` finds what a paragraph gets from its style: a heading level, an automatic number, or hidden text.
- `excel_sheets.py` reads `.xlsx` files with `lxml`, not with MarkItDown, and `excel_formats.py` finds the text that Excel shows for a number. A format that it does not know gives the plain value and a finding, never a guess. An area in the file, such as a merged one, can be a million rows long: loop over the rows that exist (`_Sheet._numbers`). `_Workbook.add_work` stops a small file that repeats a large text or area. `_escaped` works in one pass on the original text, because a second pass cannot know which backslash is an escape.
- Text of a Word, PowerPoint or PDF file must never become a link, an image, a note or an HTML tag. A typed mark that changes only the look, such as `> ` or `~~`, stays as it is. After the conversion, nobody can see who wrote a `<` or `](`. So `typed_marks.py` gives each typed mark a stand-in before the conversion, and `escape_typed_marks` replaces the stand-ins in the final text. Do not escape text before the conversion: Word saves one sentence in several runs, and the converter joins, moves and drops some of them. A new kind of text that a converter writes, such as a symbol, needs a stand-in too.
- The converter of Word files finds its parts in another way than docvendor, and a file can have rules for it. So `_file_for_converter` writes a new file with the repaired parts and the images only. Never give the converter a part with text that docvendor did not mark.
- `pdf_checks.py`, `powerpoint_unseen.py` and `word_colours.py` find text that a reader does not see, such as white text, and share the limits and the message in `unseen_text.py`. Text whose colour is not known counts as visible, because a false alarm for each file would hide the true ones. pdfplumber does not know a colour gradient (`sh`), and does not turn the CropBox with the page: `_read_with_second_program` and `_shown_area` do this. The text stays in the result.
- For a PDF, `pdf_findings` reads the words a second time with `pypdfium2`, which `pdfplumber` installs, for `missing_words`.
- `_write_notes` writes notes as `[^1]`, and `_LINK_TO_PLACE_RE` turns a link inside the document into text, because its target does not exist in Markdown. Before words are compared, `_ADDED_RE` removes what docvendor added.
- `AgentMarkdownProcessor` removes invisible characters after the escape. Between `<` and `b>`, that would undo it. Escape only the first result of `split_hidden`, and put the second one after it.
- `conversion_report.missing_words` compares the words of the original with the result, so an unknown loss is reported too. It cannot see a lost superscript or heading level: such a case needs its own rule.

### Later checks (`bootstrap.run_status`)

`docvendor status` reads `provenance.json` files and compares each record with its source through `fetch_remote` and `source_change()`, which `decide()` uses too. It writes nothing.

- A `provenance.json` can come from a pull request, so its URL is not trusted: it passes `_url_entry` and the `validate` of the source before a request. A problem with one document is a `FAILED` result, never an error for the whole run.
- `--files` compares downloaded files by SHA-256. The recorded `input_file` is not trusted: `_DownloadedFiles` compares it with the names in the folder and never opens it as a path. One copy with other content means `CHANGED`, so an old download cannot hide a new one.
- Titles come from outside: print them only through `_format_grid`, which removes line breaks and terminal codes, or as JSON.
- `ensure_ok_response` raises `DocumentNotFoundError` for HTTP 404. It is a `RemoteDocumentError`, so the sync still reports `FAILED`.
- `RemoteDocument.inactive_state` is set for a Confluence page that is archived or in the trash, for example. The sync then warns and names the state in the result, and `status` reports `INACTIVE`.

### Connections (`bootstrap.run_ping`)

`docvendor ping` runs the check of each source in `CONNECTION_CHECKS`. It uses the HTTP client of the source, not its factory, so it needs no manifest and does not start `cme`. A problem with one source is a `FAILED` row, never an error for the whole run.

- A server with public pages answers a wrong token with HTTP 200. The Confluence check therefore reads the current user and refuses `anonymous`. The Azure DevOps check lists the repositories, because `connectionData` accepts a wrong token in a public organization.
- `_clean_org_url` refuses a project in `AZURE_DEVOPS_ORG_URL` and removes a user name or password, so messages can show the address.

### Shared helpers

Reuse existing shared helpers instead of duplicating logic:
- `adapters/http.py`: `get_with_retries`, `ensure_ok_response`, `build_ssl_context`, `ssl_cert_file`, `effective_port`, `url_origin`, `trusts_system_ca`, `untrusted_certificate_message`, `REQUEST_TIMEOUT_SECONDS`
- `adapters/validation.py`: `load_yaml` (the only way to read YAML: PyYAML raises all kinds of errors for a wrong value, such as a date that does not exist), `validate_http_url`, `is_unencrypted`, `warn_if_unencrypted`, `printable_url` (each URL that goes into a report or a record: an agent acts on the lines of the report), `secret_value`, `format_validation_error`, `scrubbed_child_env`
- `adapters/filesystem.py`: `flat_name` (a short name for a file or folder that every system accepts), `app_data_folder`, `atomic_write_bytes`, `ensure_within_root`, `swap_outputs`, `read_utf8` / `write_utf8` (staged files), `is_file` (treats OS-rejected names as missing). Move a file only with `_move` in this module: Windows refuses the move while another program uses the file, so it tries again for a moment
- `adapters/markdown_utils.py`: `LineKind`, `parse_frontmatter`, `frontmatter_end_index`, `iter_markdown_lines`, `mark_indented_code` (only where such a line can be skipped safely: definition lists are indented in the same way), `relative_link_path`, `split_destination` (target, and title or image size), `match_link_definition` (`[label]: target`, but not a footnote or text), `iter_link_targets`, `sub_links` (replaces links, also when a label has inline code), `is_table_delimiter`, `extract_first_h1`, `document_title` and `clean_inline_markdown` (plain text of a title or heading), `strip_html_comment_line`, `count_hidden_parts` (comments and hidden HTML elements, with the real parser `markdown-it-py`: `split_inline_code` does not know what is code in a block), `count_invisible_characters`, `split_inline_code`, `is_escaped`, `inline_code` (the only way to put text of a document into a report or a log: a backtick in it would end the code), `split_hidden` and `without_invisible_characters` (the characters that the cleanup removes), `HTML_START_PART` / `LINK_TARGET_START_PART` (building blocks for new escapes), `LINK_TARGET_TITLE_RE`, `REF_DEF_RE`, `HTML_TARGET_RE`, `MARKDOWN_LINK_OR_IMAGE_RE`, `LINK_LABEL_PART` / `LINK_DESTINATION_PART` (building blocks for new link regexes), `THEMATIC_BREAK_RE`, `GENERATED_BANNER_PREFIX` (start of the provenance banner comment), `IMAGE_SUFFIXES`
- `adapters/typed_marks.py`: `mark_typed`, `mark_typed_formula`, `mark_typed_picture_text`, `escape_typed_marks`, `restore_typed_marks`, and `escape_literal_text` for a text that no converter changes
- `domain/models.py`: `estimate_tokens`, for each message or file that names tokens
- `application/sync_service.py`: `fetch_metadata`, the only way to call `fetch_remote`: it shows that a slow source still runs
- `application/progress.py`: `show` and `step`, the messages that a user sees while docvendor works. Put a step around each slow part. The CLI shows them without a log prefix, removes terminal codes, and hides them with `--quiet` and `--format json`
- `tests/fakes.py`: `FakeSource`, `InMemoryStateRepository`, `FakeDocumentWriter`, `make_remote`, `make_record`
- `tests/office_files.py`: `make_docx`, `make_pptx`, `make_xlsx`, `make_pdf` and their parts, for small files in memory; `live_elements` and `rendered_elements` show what a reader of the Markdown gets

## Code Style & Toolchain Rules

- Target Python 3.14 (`type X = ...`, `StrEnum`, `Self`, structural `match`/`case` where clear).
- Prioritize clarity over cleverness; avoid speculative abstractions, single-use wrappers, or extra frameworks.
- Expose immutable collections (`frozenset`, `tuple`) on frozen domain models and enforce `__post_init__` invariants (non-negative byte sizes, timezone-aware datetimes).
- Maintain `0` `pyrefly` errors, `0` `# type: ignore` comments, and avoid `Any` escaping external boundaries.

## Non-Obvious Invariants & Gotchas

- Keep `RemoteDocument.document_id` traversal validation inside `SyncService._sync_entry` via `is_safe_relative_id` (not `RemoteDocument.__post_init__`) so unsafe remote payloads fail per document (`SyncStatus.FAILED`) instead of aborting the run.
- Always configure `follow_redirects=False` on `httpx.Client` (a `3xx` is an explicit auth/SSO/URL error); enforce scheme/host/port/prefix checks before sending credentials; reject decoded `.` / `..` / `\` / `\x00` URL segments; call `ensure_within_root` before reading or writing workspace paths.
- Run subprocesses (`cme`, `az`) with `stdin=subprocess.DEVNULL`, `errors="replace"`, `check=False`, timeouts, and `env=scrubbed_child_env()` (strips `CONFLUENCE_*` / `AZURE_DEVOPS_*`; add a new source's secret prefix to `_SECRET_ENV_PREFIXES` in `adapters/validation.py`); temp `cme` credential files use mode `0600` in `TemporaryDirectory`. Run `cme` only through `_run_cme`, which forces UTF-8 output (a Windows console encoding makes `cme` exit `1`).
- Write staged files with `write_utf8`, and pass `newline="\n"` to every other `write_text` call, so that files and `content_sha256` are the same on Windows and Linux (enforced by `tests/test_architecture.py`).
- Validate external YAML/JSON/env payloads with Pydantic v2 (`extra="forbid"` for the files the tool owns, `sources.yaml`, `metadata.yaml` and `provenance.json`; remote JSON response models keep Pydantic's default and `BaseSettings` env models use `extra="ignore"`) and format errors with `include_input=False`; never log, print, or commit `.env` or secrets; translate `OSError`, `UnicodeDecodeError`, `yaml.YAMLError`, `ValidationError`, and `httpx.TransportError` into `ConfigurationError`, `RemoteDocumentError`, or `ExportError`.
- Azure DevOps query parsing uses RFC 3986 `unquote` (not `parse_qs`) so literal `+` characters in paths and branches (e.g., `C++Guide.md`) are preserved.
- `metadata.yaml` is only rewritten when a document exports or prunes (preventing no-op CI diffs) and flushes on the main thread after each completed document for crash-safe resume.
- Keep all tests offline and deterministic (`tests/fakes.py`, `respx`, `tests/confluence_server.py`, `tests/adapters/confluence/fake_cme.py`, `tests/adapters/azure_devops/fake_az.py`, `tests/adapters/local/fake_browser.py`; `test_real_cme.py` runs the installed `cme`, and the tests with the fixture `installed_browser` the installed browser, against `127.0.0.1`). Create symlinks with the `make_symlink` fixture, which skips the test where Windows refuses them.
- If adding a third-party adapter dependency, update `INFRASTRUCTURE` in `tests/test_architecture.py`.
- Do not edit `docs/gemini-code-1796981350689.md` (original immutable specification).
- When CLI options, exit codes, or env vars change, update `README.md`, `.env.example`, and `sources.example.yaml` to match `cli.py`, the source `settings.py` modules, and `adapters/http.py` (`SSL_CERT_FILE`, `DOCVENDOR_USE_SYSTEM_CA`); keep links in `README.md` and `docs/` repository-relative.
- `uv tool install` reads neither `uv.lock` nor `[tool.uv]` of this project. Every install command in `README.md` and `examples/ci/` therefore names the current release tag, `--python 3.14` and `--exclude-newer "10 days"` (enforced by `tests/test_release.py`). `.github/workflows/install.yml` runs this installation, and all tests with the newest allowed packages, each week. The steps are in `README.md`, section "Publish a Release".
- `.github/copilot-instructions.md` and the path-scoped `.github/instructions/*.md` mirror these rules for GitHub Copilot; update them when a rule here changes.

## Adding a New Source

1. Add a member to `SourceKind` in `src/docvendor/domain/models.py`.
2. Create `src/docvendor/adapters/sources/<name>/` implementing `DocumentSource` (`validate`, `canonical_key`, `fetch_remote`, `export`) and factory matching `SourceFactory`: `(stack: ExitStack, manifest: Manifest, *, sources_root: Path | None = None, use_system_ca: bool = False) -> DocumentSource`. `export` must place assets under `staging_dir / assets_prefix` and link them with relative paths starting with `assets_prefix`. Set `RemoteDocument.content_addressed=True` when `revision` hashes exact content (Git/local) so `decide()` ignores `last_modified`.
3. Register it in `SOURCE_FACTORIES`, and a source with a sign-in also in `CONNECTION_CHECKS`, in `src/docvendor/bootstrap.py` (enforced by `tests/test_architecture.py`).
4. Add offline tests under `tests/adapters/<name>/` and update `.env.example`, `sources.example.yaml`, and `README.md`.
