---
name: "Adapters & Source Integrations"
description: "Reuse shared HTTP/TLS, URL validation, filesystem, and Markdown helpers and enforce security boundaries across adapters/."
applyTo: "src/docvendor/adapters/**/*.py"
---

# Adapter Implementation Guidelines

- **Reuse shared adapter helpers instead of duplicating logic:**
  - `docvendor.adapters.http`: `get_with_retries`, `ensure_ok_response`, `build_ssl_context`, `ssl_cert_file`, `effective_port`, `url_origin`, `trusts_system_ca`, `untrusted_certificate_message`, `REQUEST_TIMEOUT_SECONDS`.
  - `docvendor.adapters.validation`: `validate_http_url`, `is_unencrypted`, `warn_if_unencrypted`, `secret_value`, `format_validation_error`, `scrubbed_child_env`.
  - `docvendor.adapters.filesystem`: `flat_name` (a short name for a file or folder that every system accepts), `atomic_write_bytes`, `ensure_within_root`, `swap_outputs`, `read_utf8` / `write_utf8` (staged files), `is_file`.
  - `docvendor.adapters.markdown_utils`: `LineKind`, `parse_frontmatter`, `frontmatter_end_index`, `iter_markdown_lines`, `mark_indented_code`, `iter_link_targets`, `sub_links`, `split_destination`, `match_link_definition`, `relative_link_path`, `is_table_delimiter`, `extract_first_h1`, `document_title`, `clean_inline_markdown`, `strip_html_comment_line`, `split_inline_code`, `escape_literal_text`, `LINK_TARGET_TITLE_RE`, `REF_DEF_RE`, `HTML_TARGET_RE`, `MARKDOWN_LINK_OR_IMAGE_RE`, `LINK_LABEL_PART` / `LINK_DESTINATION_PART` (building blocks for new link regexes), `THEMATIC_BREAK_RE`, `GENERATED_BANNER_PREFIX`, `IMAGE_SUFFIXES`.
- **Network & URL security:** Set `follow_redirects=False` on every `httpx.Client` (treat `3xx` as explicit auth/SSO/URL errors). Enforce scheme/host/port/prefix checks before sending credentials, reject decoded `.` / `..` / `\` / `\x00` segments, and check `ensure_within_root` before reading or writing local files.
- **Subprocess safety:** Pass `stdin=subprocess.DEVNULL`, `errors="replace"`, `check=False`, explicit timeouts, and pass `env=scrubbed_child_env()` so child processes never see `CONFLUENCE_*` / `AZURE_DEVOPS_*` keys (add a new source's secret prefix to `_SECRET_ENV_PREFIXES` in `adapters/validation.py`). Create temporary credential files with mode `0600` inside `tempfile.TemporaryDirectory`. Run `cme` only through `_run_cme`, which forces UTF-8 output (a Windows console encoding makes `cme` exit `1`).
- **Links from `cme`:** `cme` copies an address without a host from the page, such as `/confluence/spaces/...`; `ConfluenceSource.export` adds the origin. `CONFLUENCE_BASE_URL` can contain a password: use `ConfluenceSource._public_origin`, never `netloc`, in messages and documents.
- **Images of Azure DevOps files:** `azure_devops/images.py` saves the images that a file shows. An image that cannot be read fails the document, except HTTP 404: the revision stays the same, so no later run would add the image.
- **Connection checks:** A check in `CONNECTION_CHECKS` (`docvendor ping`) must fail for a wrong token also on a server with public pages, which answers with HTTP 200. It reads no document and does not start `cme`.
- **Line endings:** Write staged files with `write_utf8`, and pass `newline="\n"` to every other `write_text` call, so that files and `content_sha256` are the same on Windows and Linux (enforced by `tests/test_architecture.py`).
- **Boundary typing & error translation:** Validate external YAML/JSON/env payloads with Pydantic v2 (`extra="forbid"` for the files the tool owns, `sources.yaml`, `metadata.yaml` and `provenance.json`; remote JSON response models keep Pydantic's default and `BaseSettings` env models use `extra="ignore"`; format errors with `include_input=False`), narrow dict keys/values at the boundary (avoid `Any` escaping), and translate `OSError`, `UnicodeDecodeError`, `yaml.YAMLError`, `ValidationError`, and `httpx.TransportError` into `ConfigurationError`, `RemoteDocumentError`, or `ExportError`.
- **Optional packages:** Import `markitdown`, `pptx`, `pdfplumber` and `lxml` only in `sources/local/office_converter.py` and the modules that it imports. They belong to the extra `docvendor[office]`. Set `ORT_DISABLE_TELEMETRY` before the import of `markitdown`.
- **Azure DevOps URL parsing:** Parse query strings with RFC 3986 `unquote` (not `parse_qs`) so literal `+` characters in paths and branches (e.g. `C++Guide.md`) are preserved.
