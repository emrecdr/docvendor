# Validated Improvements, Hardening & Feature Expansion Catalog

> **Scope:** Empirically validated audit of `docvendor` (Confluence Cloud/DC, Azure DevOps Git, and local Markdown adapters, domain/application core, filesystem/YAML adapters, CLI, and CI ergonomics).
> **Primary Consumer:** Generated Markdown documents are primarily processed by **AI/LLM agents** (coding assistants, RAG pipelines, autonomous agents). All formatting, metadata, indexing, and priority verdicts below optimize for **clean semantic Markdown, token efficiency, freshness provenance, and agent navigability**.
> **Validation Method:** Every issue below was confirmed by inspecting the exact source files and running read-only probes against the live codebase (`Python 3.13.15`, `httpx 0.29.0`, `confluence-markdown-exporter 5.9.0`, `az 2.90.0` + `azure-devops 1.0.11`) and official vendor documentation (Microsoft Learn, `httpx`, Atlassian, Antora, `llms.txt`).
> **Status:** **Waves 1–5 (plus selected Wave 3 items `H-06`, `H-07`, `R-02`, `A-03` `docvendor` naming, `H-10` `truststore`, `U-03` `--doctor`) and architecture/cleanup refactorings are implemented and verified.** Remaining Wave 3 items (`⏳ Defer`) await concrete usage triggers, and `❌ Skip` items are intentionally omitted.
> **Status (2026-12-23):** `docvendor init` (`U-03`), opt-in `--prune-files` (`F-06`), repository addresses for relative Azure DevOps links and the download of Azure DevOps images (`F-03`) are implemented too. Since version 0.3.0, docvendor and `cme` trust the certificates of the computer by default (`H-10`), and docvendor shows its steps also without a terminal (`U-02`). The [roadmap matrix](#7-prioritized-roadmap-matrix-with-practical-value-verdicts) and the [execution waves](#8-execution-waves-status) have the current status; the verdicts in sections 1 to 6 are those of the first audit.
> **Evidence links:** each item's *Evidence / Location* links point to the code as it was when the issue was found, before its fix; their line numbers do not follow later changes. For current behaviour see [README.md](../README.md), and for later follow-ups see [ARCHITECTURE_AND_PRODUCT_AUDIT.md](ARCHITECTURE_AND_PRODUCT_AUDIT.md).

---

## 0. Validation Summary (What Changed After Deeper Analysis)

Compared to the initial architectural audit, empirical testing uncovered **7 additional concrete issues/opportunities** and **refined 2 earlier assumptions**:

| Finding | Validation Result |
|---|---|
| Arbitrary host accepted by Azure DevOps parser (`H-01`) | **Confirmed via live probe:** `parse_repo_file_url("https://attacker.example/org/proj/_git/repo?path=/a.md")` succeeded and would send `Authorization` to an untrusted host when `AZURE_DEVOPS_ORG_URL` is unset. |
| Path traversal via URL-encoded `..` / `/` in `project`/`repository` (`H-02`) | **Confirmed via live probe:** `https://dev.azure.com/org/%2e%2e/_git/%2e%2e?path=/a.md` produced `document_id = "../../a.md"`, which flows into `shutil.rmtree(target_assets)`. |
| Confluence `validate()` ignores scheme, port, and Data Center context path (`H-03`) | **Newly discovered via live probe:** `http://company.atlassian.net:8080/...` and `https://intranet.corp/otherapp/...` both passed validation. |
| Azure DevOps `+` mangling in filenames & branch names (`H-05`) | **Newly discovered via live probe:** `parse_qs` turns `path=/docs/C++Guide.md&version=GBfeat/a+b` into `/docs/C  Guide.md` and `feat/a b` (causing 404s). |
| Cross-org `document_id` collision (`H-06`) | **Newly discovered via live probe:** `dev.azure.com/org1/proj/_git/repo?path=/README.md` and `org2/proj/_git/repo?path=/README.md` both produce `proj/repo/README.md`. |
| Duplicate logical Confluence pages with different URL slugs (`H-07`) | **Newly discovered via live probe:** `.../pages/123/Old+Title` and `.../pages/123/New+Title` both pass manifest validation and collide on `assets/123/`. |
| `httpx` `SSL_CERT_FILE` vs `cme`/`requests` `REQUESTS_CA_BUNDLE` mismatch (`H-10`) | **Refined via inspection of `httpx.create_ssl_context`:** `httpx 0.29.0` *does* honor `SSL_CERT_FILE`/`SSL_CERT_DIR` automatically, but does not use OS trust stores (`truststore`) and uses a different env var than `requests`/`cme` (`REQUESTS_CA_BUNDLE` / `CME_CONNECTION_CONFIG__CA_BUNDLE`). |
| Azure DevOps Git Blobs API (`R-01`) | **Verified against Microsoft Learn:** `GET .../_apis/git/repositories/{repo}/blobs/{sha1}?$format=octetstream&resolveLfs=true&api-version=7.1` supports both exact SHA-1 pinning *and* Git LFS pointer resolution (`resolveLfs=true`). |
| Local manual edit drift detection (`R-03`) | **Newly identified gap:** `decide()` checks only file existence, not content hash; manual edits to synced `.md` files go undetected or are silently overwritten. |
| Concurrent process race condition (`R-04`) | **Newly identified gap:** `atomic_write_bytes` prevents torn writes, not lost `metadata.yaml` updates or `assets/` races when two runs execute simultaneously. |
| `cme 5.9.0` anti-LLM export defaults (`AI-01`) | **Confirmed via `ExportConfig` & `get_settings()`:** `cme` defaults to `page_breadcrumbs=True`, `include_toc=True`, `convert_font_colors=True` (`<font>` HTML), `convert_status_badges=True` (`<mark>` HTML), `convert_text_highlights=True` (`<mark>` HTML), and `table_column_width='mixed'` (space-padded tables). All 10 `CME_EXPORT__*` env overrides were empirically verified against `get_settings()`. |

### ⭐ Top 12 Highest-Value Tasks (Recommended Shortlist)

Out of 31 validated items, these **12 tasks (~220 LOC total, zero new runtime dependencies)** deliver ~90% of the security, reliability, and AI-agent quality payoff with minimal complexity:

| Focus | Tasks Marked `⭐ HIGHEST VALUE` | Why They Matter Most |
|---|---|---|
| **Security & Correctness (6)** | `H-01`, `H-02`, `H-03`, `H-05`, `H-09`, `R-01` | Close confirmed token-exfiltration, path-traversal, TLS-downgrade, `+` URL mangling, unhandled-`OSError`, and Azure DevOps TOCTOU/cache-lag bugs. |
| **AI-Agent Output Quality (4)** | `AI-01`, `AI-02`, `F-01`, `F-02` | Strip 20–40% Confluence HTML/table-padding token noise, normalize Markdown across all sources, inject lean freshness/citation frontmatter, and generate deterministic `llms.txt` for 1-read agent discovery. |
| **Daily CLI Ergonomics (2)** | `U-01`, `A-02` | Report all bad URLs in one startup pass and keep `metadata.yaml` co-located with `--sources`. |

---

## 1. 🛡️ Security & Safety Hardening (`H-*`)

### `H-01` ⭐ — Restrict Azure DevOps Allowed Hosts to Prevent Credential Exfiltration
* **Issue / Opportunity:** When `AZURE_DEVOPS_ORG_URL` is unset (the default), `AzureDevOpsSource` accepts any HTTPS URL containing `/_git/` and sends the Entra ID Bearer token or CI PAT in the `Authorization` header to that arbitrary host. A malicious PR editing `sources.yaml` can exfiltrate CI tokens/PATs.
* **Evidence / Location:**
  - [azure_devops/url_parser.py](../src/docvendor/adapters/sources/azure_devops/url_parser.py#L84-L104)
  - [azure_devops/source.py](../src/docvendor/adapters/sources/azure_devops/source.py#L31-L39)
  - [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py#L53-L65)
  - Live probe confirmed: `parse_repo_file_url("https://attacker.example/org/proj/_git/repo?path=/a.md")` succeeded.
* **Proposed Solution:**
  1. In `parse_repo_file_url` / `AzureDevOpsSource.validate`, allow only `dev.azure.com` and `*.visualstudio.com` (over `https://`) by default.
  2. Permit custom hostnames (on-prem Azure DevOps Server) **only** when `AZURE_DEVOPS_ORG_URL` is explicitly configured and matches the entry's scheme, host, port, and org/collection path prefix.
  3. Explicitly set `follow_redirects=False` on `httpx.Client` (both adapters) and map `3xx` responses to a clear SSO/redirect error message.
* **Impact vs. Effort:** High impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `H-02` ⭐ — Block Path Traversal via Decoded URL Segments, `document_id`, and Symlinks
* **Issue / Opportunity:** `parse_repo_file_url` decodes URL segments with `unquote()` without rejecting `..` or `/`, allowing `%2e%2e` to turn `RepoFileRef.document_id` into `../../a.md`. That value flows directly into `LocalDocumentWriter.install` → `shutil.rmtree(target_assets)`. In addition, `LocalDocumentWriter` does not verify resolved paths stay inside `self._root`, so symlinks inside the workspace could escape the root directory.
* **Evidence / Location:**
  - [azure_devops/url_parser.py](../src/docvendor/adapters/sources/azure_devops/url_parser.py#L28-L32), [L70](../src/docvendor/adapters/sources/azure_devops/url_parser.py#L70)
  - [sync_service.py](../src/docvendor/application/sync_service.py#L121-L129)
  - [filesystem.py](../src/docvendor/adapters/filesystem.py#L53-L60)
  - Live probe confirmed: `https://dev.azure.com/org/%2e%2e/_git/%2e%2e?path=/a.md` → `document_id = "../../a.md"`.
* **Proposed Solution:**
  1. Reject `.`, `..`, `/`, `\`, and NUL bytes in decoded `org`, `project`, `repository`, and `collection` segments.
  2. Add a pure domain/application validation check on `remote.document_id` (must be a safe relative path with no `..` and no leading `/`).
  3. In `LocalDocumentWriter.install`, resolve `target_file.parent`, `target_assets`, and `self._root` and assert `.is_relative_to(root_resolved)` before any `rmtree`, `copytree`, or write.
* **Impact vs. Effort:** High impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `H-03` ⭐ — Enforce Full Origin & Context-Path Validation on Confluence URLs
* **Issue / Opportunity:** `ConfluenceSource.validate()` checks only `hostname`, ignoring `scheme`, `port`, and Data Center context path. A manifest entry using `http://company.atlassian.net:8080/...` or `https://intranet.corp/otherapp/...` passes validation and is forwarded verbatim to `cme`, risking TLS downgrade or routing credentials to the wrong service/port on a shared host.
* **Evidence / Location:** [confluence/source.py](../src/docvendor/adapters/sources/confluence/source.py#L35-L41). Live probe confirmed both scheme/port mismatch and DC context-path mismatch were accepted.
* **Proposed Solution:** Compare `(scheme, hostname, effective_port)` against `CONFLUENCE_BASE_URL`, and when `base_url` includes a non-empty context path (e.g., `/confluence`), require `entry_parts.path` to start with `f"{base_path}/"`.
* **Impact vs. Effort:** High impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `H-04` — Atomic Asset Directory Replacement (Prevent Asset Loss on Mid-Install Failure)
* **Issue / Opportunity:** `LocalDocumentWriter.install` executes `shutil.rmtree(target_assets)` **before** copying new assets or writing the new `.md` file. Any failure during `copytree` or `atomic_write_bytes` (disk full, I/O error, Ctrl+C) leaves the previous Markdown intact with permanently deleted assets.
* **Evidence / Location:** [filesystem.py](../src/docvendor/adapters/filesystem.py#L53-L62).
* **Proposed Solution:** Stage assets into a sibling temp directory (`.assets.<name>.new.tmp`), write the Markdown atomically, then swap `target_assets` via rename (`target` → `.old.tmp`, `.new.tmp` → `target`, delete `.old.tmp`), restoring `.old.tmp` on error. Skip touching `target_assets` altogether when a source never stages assets (`staged.assets_dir is None` and the record had no managed assets).
* **Impact vs. Effort:** Moderate impact (re-running recovers partial crashes; clean ~12-line hygiene fix) / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon** *(re-running recovers partial crashes; still a clean ~12-line hygiene fix)*

### `H-05` ⭐ — Fix `+` Character Mangling in Azure DevOps File Paths & Branch Names
* **Issue / Opportunity:** `parse_repo_file_url` uses `urllib.parse.parse_qs`, which decodes `+` as a space (`unquote_plus`). Real Git paths like `/docs/C++Guide.md` or branches like `GBfeature/a+b` are silently corrupted to `/docs/C  Guide.md` and `feature/a b`, causing 404 failures.
* **Evidence / Location:** [azure_devops/url_parser.py](../src/docvendor/adapters/sources/azure_devops/url_parser.py#L106-L110). Live probe confirmed `path=/docs/C++Guide.md&version=GBfeat/a+b` decoded to `/docs/C  Guide.md` and `feat/a b`.
* **Proposed Solution:** Parse raw query pairs using `unquote` (RFC 3986 percent-decoding, preserving literal `+`) instead of `parse_qs`'s HTML form `unquote_plus` behavior, while still decoding `%20` and `%2F` properly.
* **Impact vs. Effort:** Medium-High impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `H-06` — Eliminate Cross-Org & Cross-Source `document_id` Collisions
* **Issue / Opportunity:** `RepoFileRef.document_id` omits the organization (`f"{project}/{repository}/{file_path}"`), so two Azure DevOps files from different organizations (`org1` vs `org2`) sharing a project/repo/path generate identical `document_id`s and collide on `assets/<document_id>/`. Similarly, `SyncService` puts Confluence and Azure DevOps assets in the same flat `attachments_dir / remote.document_id` namespace.
* **Evidence / Location:** [azure_devops/url_parser.py](../src/docvendor/adapters/sources/azure_devops/url_parser.py#L28-L31) and [sync_service.py](../src/docvendor/application/sync_service.py#L121). Live probe confirmed `org1` and `org2` produced the exact same `document_id`.
* **Proposed Solution:** Include the org identifier (or a short deterministic hash prefix of `org_url`) in `RepoFileRef.document_id`, and optionally namespace asset folders by source or keep safe unique IDs (`<org>/<project>/<repo>/<path>` or `<short-sha>-<slug>`).
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **⏳ Defer** *(easy 2-line fold-in if already editing `url_parser.py`)*

### `H-07` — Detect Duplicate Logical Documents in `sources.yaml`
* **Issue / Opportunity:** `manifest_yaml.py` only checks exact raw URL string uniqueness. Two entries pointing to the same Confluence page with different title slugs (`.../pages/123/Old+Title` and `.../pages/123/New+Title`) or the same Azure DevOps file with different percent-encoding (`%2F` vs `/`) both pass validation and overwrite each other's `assets/<document_id>/` directory.
* **Evidence / Location:** [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L78-L82). Live probe confirmed both Confluence slug variants passed validation.
* **Proposed Solution:** Expose a normalized canonical key per entry from each source (or during `bootstrap.py` validation) and fail startup with exit code `2` if two entries resolve to the same logical remote document.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **⏳ Defer**

### `H-08` — Scrub Unrelated Secrets from `cme` Subprocess Environment & Clean Temp Files on `SIGTERM`
* **Issue / Opportunity:**
  1. `CmeExporter.export` passes `{**os.environ, ...}` to `cme`, exposing unrelated secrets (`AZURE_DEVOPS_PAT`, `CONFLUENCE_API_TOKEN`, etc.) to child process crash logs/diagnostics.
  2. On `SIGTERM` (CI job cancellation/timeout), Python terminates immediately without running `TemporaryDirectory.__exit__`, leaving the temporary `0600` `app_data.json` containing Confluence credentials in `/tmp`.
* **Evidence / Location:** [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L57-L62), [L90-L102](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L90-L102).
* **Proposed Solution:**
  1. Strip `CONFLUENCE_*` and `AZURE_DEVOPS_*` keys from the `cme` child `env` dict (preserving `PATH`, `HOME`, `HTTP(S)_PROXY`, `SSL_CERT_FILE`, and user `CME_EXPORT__*` vars).
  2. Install a `SIGTERM` handler in `cli.py` that triggers clean unwind (`KeyboardInterrupt` / `EXIT_INTERRUPTED` or exit code `143`), ensuring `ExitStack` deletes temporary credential files and retains completed sync records.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **✅ Do Now** *(especially `SIGTERM` cleanup in CI)*

### `H-09` ⭐ — Catch `OSError` During `metadata.yaml` Persistence
* **Issue / Opportunity:** `YamlStateRepository.save()` calls `atomic_write_bytes()` directly; if the metadata directory is read-only or disk is full, an unhandled `OSError` crashes the CLI with a raw Python traceback instead of a clean error message and deterministic exit code.
* **Evidence / Location:** [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L90-L101) and [cli.py](../src/docvendor/cli.py#L83-L90).
* **Proposed Solution:** Wrap `atomic_write_bytes` in `YamlStateRepository.save()` to catch `OSError` and raise a domain error (`ConfigurationError` or a dedicated `StatePersistenceError(SyncError)`), handled cleanly in `cli.py`.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `H-10` — Unified Corporate TLS / Custom CA Support Across `httpx` and `cme`
* **Issue / Opportunity:** In enterprise networks behind SSL-inspecting proxies (Zscaler, corporate CAs), `httpx 0.29.0` reads `SSL_CERT_FILE` / `SSL_CERT_DIR` (falling back to `certifi`, ignoring macOS Keychain / Windows Cert Store), while `cme` (`requests`) reads `REQUESTS_CA_BUNDLE` / `CME_CONNECTION_CONFIG__CA_BUNDLE`. Users get inconsistent TLS behavior where heartbeat succeeds and `cme` fails (or vice versa).
* **Evidence / Location:** Inspected `httpx.create_ssl_context` (`httpx 0.29.0`), [confluence/api_client.py](../src/docvendor/adapters/sources/confluence/api_client.py#L70-L75), [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py#L61-L65), and [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L90-L102).
* **Proposed Solution:** Support an optional unified CA bundle env var (or forward `SSL_CERT_FILE` into `CME_CONNECTION_CONFIG__CA_BUNDLE` when unset) and optionally integrate `truststore` (`--use-system-ca` / default when installed) so both `httpx` and `cme` honor the enterprise CA consistently.
* **Impact vs. Effort:** Medium-High impact (enterprise adoption) / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 3-line `SSL_CERT_FILE` forward** / **⏳ Defer `truststore` dep**

---

## 2. ⚡ Reliability, Correctness & Performance (`R-*`)

### `R-01` ⭐ — Pin Azure DevOps Downloads via Git Blobs API (`objectId` + `resolveLfs=true`) & Fix Cache-Lag Re-Syncs
* **Issue / Opportunity:**
  1. `AzureDevOpsSource.export()` downloads by branch name (`download=true` on Items API) instead of the `objectId` inspected during `fetch_remote()`, leaving a TOCTOU window where disk content diverges from `metadata.yaml`.
  2. Microsoft Learn notes `latestProcessedChange` is cache-backed and may lag; because `decide()` compares `last_modified` even when `objectId` (exact Git blob SHA-1) matches, cache-lag changes trigger spurious re-downloads.
  3. `response.content` buffers arbitrarily large files in memory without a size limit, and Git LFS pointers aren't resolved.
* **Evidence / Location:** [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py#L121-L162), [azure_devops/source.py](../src/docvendor/adapters/sources/azure_devops/source.py#L44-L58), [change_detection.py](../src/docvendor/domain/change_detection.py#L38). Verified Blobs API v7.1 on Microsoft Learn.
* **Proposed Solution:**
  1. Download via `GET {org}/{project}/_apis/git/repositories/{repo}/blobs/{objectId}?$format=octetstream&resolveLfs=true&api-version=7.1` using `remote.revision`, guaranteeing cryptographic consistency between metadata and file bytes.
  2. Stream downloads with a safety cap (e.g., 25 MB default) to prevent accidental OOM.
  3. Allow sources with content-addressed revisions (like Git SHA-1) to make `revision` authoritative in `decide()`, or store `last_modified` as informational without triggering re-exports when `revision` is unchanged.
* **Impact vs. Effort:** High impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)** *(skip 25 MB streaming cap)*

### `R-02` — Bounded Concurrency (`--concurrency`) + Jittered Backoff + HTTP-Date `Retry-After`
* **Issue / Opportunity:** `SyncService.run` processes all documents sequentially. For 100 docs, sequential heartbeats take ~20–30s even when 0 docs changed, and sequential `cme` exports scale linearly. Deterministic `2**attempt` backoff (`1s, 2s, 4s`) lacks jitter and ignores RFC 9110 HTTP-date `Retry-After` headers.
* **Evidence / Location:** [sync_service.py](../src/docvendor/application/sync_service.py#L62-L65), [confluence/api_client.py](../src/docvendor/adapters/sources/confluence/api_client.py#L78-L86), [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py#L68-L76).
* **Proposed Solution:**
  1. Add `--concurrency N` (default e.g. `4` for heartbeats / HTTP downloads, capped lower for `cme` subprocesses or per-source semaphore) using `ThreadPoolExecutor`, guarding `state.upsert` + `state_repository.save` with a `threading.Lock` and preserving manifest order in `SyncReport`.
  2. Add equal jitter to exponential backoff and parse HTTP-date `Retry-After` via `email.utils.parsedate_to_datetime`.
* **Impact vs. Effort:** High impact (3–6× faster runs at scale) / Medium effort.
* **Priority:** **P1** · **Practical Verdict:** **⏳ Defer** *(until manifests exceed ~40 docs)*

### `R-03` — Local Drift Detection via `content_sha256` in `metadata.yaml`
* **Issue / Opportunity:** `decide()` only verifies that `destination` exists on disk. If a developer manually edits a synced `.md` file locally:
  - When upstream is unchanged, the local drift goes completely unnoticed (even in `--dry-run`).
  - When upstream changes, the developer's local edits are silently overwritten with zero warning.
* **Evidence / Location:** [change_detection.py](../src/docvendor/domain/change_detection.py#L36-L42), [models.py](../src/docvendor/domain/models.py#L70-L80).
* **Proposed Solution:** Store an optional `content_sha256: str | None = None` field in `SyncRecord` / `metadata.yaml` (backward-compatible with existing `version: 1` metadata). Compute local file SHA-256 during change detection:
  - Warn (or fail in strict CI `--check` mode) when local file content differs from `content_sha256`!
  - Optionally restore drifted files automatically or flag them with a `DRIFTED` status unless `--force` is passed.
* **Impact vs. Effort:** High impact (prevents silent lost edits and doc drift) / Low-Medium effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon**

### `R-04` — Advisory Process Lockfile for Concurrent Runs
* **Issue / Opportunity:** `atomic_write_bytes` prevents torn writes, but if two terminals or overlapping CI runners execute in the same workspace simultaneously, the second writer's `metadata.yaml` overwrites the first's updates and both can race on `assets/` swaps.
* **Evidence / Location:** [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L70-L101), [bootstrap.py](../src/docvendor/bootstrap.py#L35-L53).
* **Proposed Solution:** Acquire a lightweight non-blocking advisory lock (`.docvendor.lock` beside `metadata.yaml` via `fcntl.flock` on POSIX / `msvcrt` on Windows, or `filelock`) for non-dry runs, failing fast with exit code `2` and a clear message ("another sync is already running") if held.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P2** · **Practical Verdict:** **❌ Skip / Overkill**

---

## 3. 🏛️ Architecture & Codebase Modernization (`A-*`)

### `A-01` — Consolidate Shared HTTP Retry Client & Secret Helpers
* **Issue / Opportunity:** `confluence/api_client.py` and `azure_devops/api_client.py` duplicate ~45 lines of identical retry/backoff/`Retry-After`/timeout code, and both `settings.py` files duplicate `secret_value()`. Future adapters will keep copying this boilerplate.
* **Evidence / Location:** [confluence/api_client.py](../src/docvendor/adapters/sources/confluence/api_client.py#L26-L28), [L78-L86](../src/docvendor/adapters/sources/confluence/api_client.py#L78-L86), the retry loop at former lines 149–170 (now shared as `get_with_retries` in [http.py](../src/docvendor/adapters/http.py#L97)) vs [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py#L20-L22), [L68-L76](../src/docvendor/adapters/sources/azure_devops/api_client.py#L68-L76), [L164-L192](../src/docvendor/adapters/sources/azure_devops/api_client.py#L164-L192).
* **Proposed Solution:** Extract `adapters/http.py` containing one cohesive `get_with_retries()` helper (with jitter + HTTP-date `Retry-After` + explicit `follow_redirects=False` + `3xx` handling) and move `secret_value()` into `adapters/validation.py`. Keep it functional and simple — no deep inheritance hierarchy.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon**

### `A-02` ⭐ — Align `--metadata` Default Path with `--sources` Directory
* **Issue / Opportunity:** Destinations resolve relative to `options.sources_file.resolve().parent`, whereas `--metadata` defaults to `Path("metadata.yaml")` relative to CWD. Running `docvendor --sources docs/sources.yaml` splits outputs under `docs/` and state at `./metadata.yaml`.
* **Evidence / Location:** [bootstrap.py](../src/docvendor/bootstrap.py#L45-L46), [cli.py](../src/docvendor/cli.py#L17-L18).
* **Proposed Solution:** Default `--metadata` to `None` and resolve it to `sources.resolve().parent / "metadata.yaml"` when not explicitly provided.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `A-03` — Neutral Package/CLI Naming & Optional Confluence Dependency Extra
* **Issue / Opportunity:**
  1. The tool supports multiple sources (`confluence` + `azure_devops`), yet the package, binary, logger, and temp prefixes were all named after Confluence only.
  2. `confluence-markdown-exporter` is a mandatory dependency in [pyproject.toml](../pyproject.toml#L10-L17) pulling ~35 transitive packages (`lxml`, `atlassian-python-api`, `beautifulsoup4`, `questionary`, etc.), even for teams using only Azure DevOps.
* **Evidence / Location:** [pyproject.toml](../pyproject.toml#L1-L21), [bootstrap.py](../src/docvendor/bootstrap.py#L10-L11).
* **Proposed Solution:**
  1. Give the package, binary, logger, and temp prefixes one source-neutral name before v1.0.
  2. Optionally move `confluence-markdown-exporter` to an extra (`[project.optional-dependencies] confluence = [...]`, or keep an `all` default) and lazily import source factories inside `bootstrap.py`.
* **Impact vs. Effort:** Medium impact / Medium effort (cheapest before v1.0 release).
* **Priority:** **P2** · **Practical Verdict:** **✅ Done: renamed to `docvendor`** / **❌ Skip optional extra**

### `A-04` — Forward-Compatible `metadata.yaml` Schema Evolution
* **Issue / Opportunity:** `_StateFile` enforces `version: Literal[1] = 1` with `extra="forbid"`. Adding fields in future releases (like `content_sha256`, `has_assets`, or collection provenance) without a version-migration path could cause older CLI versions or mixed developer machines to fail with exit code `2`.
* **Evidence / Location:** [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L16-L34).
* **Proposed Solution:** Keep new v1.x fields strictly optional with defaults (e.g., `content_sha256: str | None = None`), and document/implement a clean `version: 1 -> 2` loader upgrade hook only when breaking structural changes are required.
* **Impact vs. Effort:** Medium impact / Low effort.
* **Priority:** **P2** · **Practical Verdict:** **❌ Skip / Overkill**

---

## 4. 🎨 CLI UX & Developer Ergonomics (`U-*`)

### `U-01` ⭐ — Aggregate All Entry Validation Errors Before Aborting
* **Issue / Opportunity:** `bootstrap.py` stops on the first failing `validate(entry)` call, forcing users with multiple bad URLs in `sources.yaml` into repetitive fix-and-rerun cycles.
* **Evidence / Location:** [bootstrap.py](../src/docvendor/bootstrap.py#L41-L42).
* **Proposed Solution:** Collect all `ConfigurationError`s across all entries and raise one aggregated, bulleted error listing every invalid entry with its destination/URL.
* **Impact vs. Effort:** High impact / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `U-02` — Rich Terminal Output, Live Progress, Timing, and `--format table|json|markdown`
* **Issue / Opportunity:**
  1. `format_report` uses fixed `:<50` padding, which misaligns long destination paths and breaks on multi-line errors.
  2. Long multi-page exports print nothing to stdout until the entire batch completes, looking hung on interactive terminals.
  3. CI workflows lack machine-readable `--format json` or PR-ready `--format markdown` output (for GitHub `$GITHUB_STEP_SUMMARY` or Azure Pipelines summaries), and reports omit per-document/total elapsed duration.
  4. CLI help copy in [cli.py](../src/docvendor/cli.py#L23) and [L71](../src/docvendor/cli.py#L71) still refers only to Confluence / `cme`.
* **Evidence / Location:** [cli.py](../src/docvendor/cli.py#L21-L75).
* **Proposed Solution:**
  1. Render a Rich table on TTY (color-coded statuses, clean wrapping, elapsed timing) and add `--format table|json|markdown`.
  2. Add an optional progress callback (`on_document_done`) on `SyncService.run` so interactive terminals display live progress on stderr while keeping `SyncService` UI-agnostic.
  3. Update CLI help text to reflect multi-source support (Confluence + Azure DevOps).
* **Impact vs. Effort:** High impact / Low-Medium effort.
* **Priority:** **P1** · **Practical Verdict:** **✅ Do Now (help text & dynamic width)** / **🟡 Worth Doing Soon (Rich progress & `--format`)**

### `U-03` — Targeted Syncing (`--only`, `--source`), CI Drift Gate (`--check`), and Pre-Flight `doctor`
* **Issue / Opportunity:** Developers cannot test a single document or source quickly (`--only docs/guide.md`, `--source azure_devops`), cannot run a strict CI freshness check that fails PRs when docs are stale (`--check`), and have no `doctor` / `validate` command to check auth (`az login`, Confluence credentials, `cme`) + manifest validity without running a sync.
* **Evidence / Location:** [cli.py](../src/docvendor/cli.py#L52-L92).
* **Proposed Solution:**
  1. Add `--source <kind>` and `--only <glob>` filters (automatically disabling stale-entry warnings/pruning while filtered).
  2. Add `--check` mode (runs dry-run and exits with code `3` if any document is out of sync or locally drifted).
  3. Add a `validate` / `doctor` command (validates manifest, checks `cme`/`az` availability, verifies credentials with a lightweight auth probe) and an optional `init` command to scaffold starter `sources.yaml` + `.env.example`.
* **Impact vs. Effort:** High impact / Medium effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon (`--only`/`--source`/`--check`)** / **⏳ Defer (subcommands)**

### `U-04` — Turnkey CI/CD Pipeline Templates (GitHub Actions & Azure Pipelines)
* **Issue / Opportunity:** Teams adopting the tool in CI must hand-craft scheduled workflows, commit-back logic (`[skip ci]`), PR creation, and secret plumbing for `az login`/OIDC or PATs.
* **Evidence / Location:** [README.md](../README.md#L135-L143) only shows a 2-line shell snippet.
* **Proposed Solution:** Ship ready-to-copy templates under `examples/ci/` (`azure-pipelines.yml` using `AzureCLI@2` workload identity federation — zero PATs! — and `github-actions-sync.yml` creating an automated PR when docs change).
* **Impact vs. Effort:** Medium-High impact / Low effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon** *(for your active CI platform only)*

---

## 5. 🚀 Feature Expansion & Competitive Differentiation (`F-*`)

### `F-01` ⭐ — Lean Provenance Frontmatter & "Do Not Edit" Banner (`ProvenanceProcessor`)
* **Issue / Opportunity:** Synced `.md` files give no visual or machine-readable cue that they are generated artifacts, leading developers to edit them locally (losing changes on the next sync) and depriving AI agents and static doc portals of freshness/source provenance.
* **Evidence / Location:** The `DocumentProcessor` port already exists in [ports.py](../src/docvendor/application/ports.py#L39-L44) and [sync_service.py](../src/docvendor/application/sync_service.py#L125-L126) with zero implementations.
* **Proposed Solution:** Implement an opt-in `ProvenanceProcessor` (configured under `defaults:` in `sources.yaml`) that injects/merges **lean** YAML frontmatter (`title`, `source`, `source_url`, `last_modified`, `revision` — avoiding bloated metadata that wastes agent context tokens) and an HTML banner comment (`<!-- Generated by docvendor; edit upstream at <url> -->`). Merge into existing YAML frontmatter when a source document (e.g., Azure Repos) already has one instead of prepending a duplicate `---` block.
* **Impact vs. Effort:** High impact (gives AI agents reliable freshness/citation metadata and stops accidental local edits) / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `F-02` ⭐ — Deterministic AI-Ready `llms.txt` & Docs Catalog Generator
* **Issue / Opportunity:** Teams sync fragmented enterprise documentation (Confluence + Azure Repos) into repositories primarily so AI coding agents (Antigravity, Cursor, Claude Code, Copilot, Context7, internal RAG) have fresh, version-controlled domain knowledge. None of the metadata already stored in `metadata.yaml` is currently emitted as a navigable index.
* **Evidence / Location:** [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L16-L34) already captures `title`, `destination`, `source`, `url`, `revision`, and `last_modified`.
* **Proposed Solution:** Add an optional post-sync generator (e.g., `outputs.llms_txt: "llms.txt"` and/or `outputs.index_md: "docs/INDEX.md"` in `sources.yaml`) that deterministically builds a spec-compliant `llms.txt` (concise doc title, relative path, source, `last_modified`, and top-level `##` headings/first summary line) so AI agents find the right doc in 1 read instead of grepping the whole tree — zero LLM calls, pure Python. Only rewrite `llms.txt` when its generated content changes so no-op runs keep git diffs clean.
* **Impact vs. Effort:** High impact (direct AI-agent navigation & token savings) / Low effort.
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `F-03` — Azure DevOps Relative Asset Downloading & Link Rewriting
* **Issue / Opportunity:** `AzureDevOpsSource` downloads only the `.md` file (`assets_dir=None`). Relative image/diagram links inside Azure Repos Markdown (`./images/arch.png`, `../assets/flow.svg`) break once copied to a different repo structure. *(Note: for text-only LLM agents reading Markdown/Mermaid rather than binary PNGs, downloading binary images is lower priority unless multimodal agents or human portals render them.)*
* **Evidence / Location:** [azure_devops/source.py](../src/docvendor/adapters/sources/azure_devops/source.py#L51-L58).
* **Proposed Solution:** Parse Markdown image/asset references (using `markdown-it-py`, already installed), resolve repo-relative paths safely within the repository, fetch each blob via the Azure DevOps Git Items/Blobs API (`resolveLfs=true`) into `staging_dir / assets_prefix`, and rewrite those relative links cleanly.
* **Impact vs. Effort:** Conditional impact (high only if multimodal/human rendering needs Azure Repos images) / Medium effort.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer**

### `F-04` — Dynamic Discovery (`collections:` for Confluence Trees/Labels & Azure DevOps Globs)
* **Issue / Opportunity:** Manually listing every page URL in `sources.yaml` creates maintenance drift compared to Antora playbooks and `mkdocs-multirepo-plugin`.
* **Evidence / Location:** [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L44-L83).
* **Proposed Solution:** Support optional `collections:` rules expanded into `DocumentEntry` objects before `SyncService.run()`:
  - **Azure DevOps:** `recursionLevel=Full` + glob pattern (`docs/**/*.md`) → `destination_dir`.
  - **Confluence:** parent page descendants (`GET /wiki/api/v2/pages/{id}/descendants`) or CQL label query → `destination_dir` (slugified filename mapping).
* **Impact vs. Effort:** High impact / Medium-High effort.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer**

### `F-05` — Cross-Document Internal Link Rewriting (`CrossLinkProcessor`)
* **Issue / Opportunity:** Links between two synced Confluence pages (or between an Azure DevOps doc and a synced Confluence page) remain external or broken relative `cme` paths. AI coding agents actively follow relative Markdown links between local docs and fail when links point to authenticated Confluence URLs.
* **Evidence / Location:** Documented as a v1 limitation in [README.md](../README.md#L150).
* **Proposed Solution:** Add a `CrossLinkProcessor` (implementing `DocumentProcessor`) that maps all synced `(url, confluence_page_id) -> destination` and rewrites matching Markdown links to valid relative local paths (`os.path.relpath`).
* **Impact vs. Effort:** High impact (enables multi-hop agent traversal across local docs) / Medium effort.
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon**

### `F-06` — Additional Sources (Azure DevOps Wiki, GitHub/GitLab Repos) & Opt-In `--prune-files`
* **Issue / Opportunity:**
  1. Microsoft-stack teams heavily use **Azure DevOps Wikis** (`/_wiki/wikis/...`) alongside Azure Repos; an adapter can reuse `token_provider.py` and `adapters/http.py` directly.
  2. **GitHub / GitLab** repo file adapters (`gh auth token` / `GITHUB_TOKEN`) follow the exact same Git-blob architecture.
  3. `--prune-metadata` leaves removed or relocated `.md` files and `assets/<id>/` folders behind as orphans on disk.
* **Evidence / Location:** [bootstrap.py](../src/docvendor/bootstrap.py#L20-L23), [sync_service.py](../src/docvendor/application/sync_service.py#L72-L77).
* **Proposed Solution:** Add `SourceKind.AZURE_DEVOPS_WIKI` and `SourceKind.GITHUB` adapters; add an opt-in `--prune-files` flag that deletes **only** files/asset directories explicitly recorded in `metadata.yaml` when their URL is removed or relocated.
* **Impact vs. Effort:** Medium-High impact / Medium effort.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer**

---

## 6. 🤖 AI-Agent-Friendly Markdown Optimizations (`AI-*`)

Because AI/LLM agents are the primary consumers of synced `.md` files, **signal-to-token ratio**, **clean semantic structure**, and **fast discovery** matter more than visual Wiki fidelity.

### `AI-01` ⭐ — Token-Efficient, Noise-Free `cme` Export Defaults
* **Issue / Opportunity:** Inspecting `confluence-markdown-exporter 5.9.0` (`ExportConfig`) shows its defaults optimize for visual HTML fidelity rather than LLM agents: it emits Confluence breadcrumb links (`page_breadcrumbs=True`), redundant TOC link blocks (`include_toc=True`), inline HTML `<font color=...>` tags (`convert_font_colors=True`), `<mark style=...>` tags (`convert_status_badges=True`, `convert_text_highlights=True`), and space-padded Markdown tables (`table_column_width='mixed'`). It also allows `embed_images=True` via user config, which injects massive base64 image blobs into Markdown.
* **Evidence / Location:** All 10 `CME_EXPORT__*` env overrides were empirically verified against `confluence_markdown_exporter.utils.app_data_store.ExportConfig` and `get_settings()` (`cme 5.9.0`), plus [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L90-L102).
* **Proposed Solution:**
  1. Set AI-friendly `cme` defaults in `CmeExporter.export` (via `setdefault` for optional overrides, and forced `false` for `EMBED_IMAGES`):
     - `CME_EXPORT__PAGE_BREADCRUMBS=false`
     - `CME_EXPORT__INCLUDE_TOC=false`
     - `CME_EXPORT__CONVERT_FONT_COLORS=false`
     - `CME_EXPORT__CONVERT_STATUS_BADGES=false`
     - `CME_EXPORT__CONVERT_TEXT_HIGHLIGHTS=false`
     - `CME_EXPORT__TABLE_FORMAT=markdown`
     - `CME_EXPORT__TABLE_COLUMN_WIDTH=compact` (eliminates space-padding token waste in pipe tables)
     - `CME_EXPORT__EMBED_IMAGES=false` (prevents context-window-destroying base64 URIs)
     - `CME_EXPORT__INCLUDE_MACRO=inline` (inlines Confluence include/excerpt macros for self-contained context)
  2. Add an optional `attachments_export: referenced | disabled` setting under `defaults:` in `sources.yaml` (forwarding `CME_EXPORT__ATTACHMENTS_EXPORT=disabled` for text-only AI agent repos that do not want binary PNG/PDF attachments committed to Git).
* **Impact vs. Effort:** Very High impact (20–40% cleaner/smaller Markdown with zero HTML style noise) / Very Low effort (~10 lines, zero new deps).
* **Priority:** **P0** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `AI-02` ⭐ — Deterministic `AgentMarkdownProcessor` (Cross-Source Markdown Hygiene)
* **Issue / Opportunity:** Exported Markdown from Confluence and hand-authored Azure Repos Markdown frequently contain CRLF line endings, UTF-8 BOMs, zero-width Unicode characters (`\u200b`, `\ufeff`), runs of 3+ blank lines, trailing whitespace, or accidental inline `data:image/...;base64,...` data URIs — all of which pollute git diffs and waste LLM tokens.
* **Evidence / Location:** Existing `DocumentProcessor` hook in [ports.py](../src/docvendor/application/ports.py#L39-L44) and [sync_service.py](../src/docvendor/application/sync_service.py#L125-L126).
* **Proposed Solution:** Implement a small, deterministic `AgentMarkdownProcessor` (running for all sources) that:
  1. Normalizes `\r\n` → `\n`, strips BOM and zero-width chars, trims trailing spaces, collapses >2 consecutive blank lines to 1 (strictly outside fenced code blocks), and ensures a single trailing newline.
  2. Detects and logs a clear warning (or strips when configured) if inline `data:image/...;base64,...` URIs appear in the Markdown.
* **Impact vs. Effort:** High impact / Low effort (~45 lines, pure Python stdlib).
* **Priority:** **P1** · **Practical Verdict:** **✅ Do Now (⭐ HIGHEST VALUE)**

### `AI-03` — Context-Budget Visibility (`size_bytes` / Estimated Tokens & Oversized-Doc Warnings)
* **Issue / Opportunity:** A single bloated Confluence page (e.g., an auto-generated changelog or giant pasted log table) can silently reach 200 KB+ (~50,000 tokens), blowing up an AI agent's context window when opened. Today there is no visibility into synced document sizes.
* **Evidence / Location:** [models.py](../src/docvendor/domain/models.py#L70-L80), [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L16-L25).
* **Proposed Solution:** Record `size_bytes` (and optionally `estimated_tokens ≈ len(text) // 4`) in `metadata.yaml` and `llms.txt`, and log a warning whenever a synced doc exceeds a configurable threshold (e.g., default 64 KB / ~16k tokens) so teams can split or trim overly large pages.
* **Impact vs. Effort:** Medium-High impact / Low effort (~15 lines).
* **Priority:** **P1** · **Practical Verdict:** **🟡 Worth Doing Soon**

---

## 7. Prioritized Roadmap Matrix (With Practical Value Verdicts)

Legend: **⭐ HIGHEST VALUE** (top 12 picks delivering maximum ROI) · **✅ Do Now** (clear real-world ROI, low complexity) · **🟡 Worth Doing Soon** (high value once running in a team repo/CI) · **⏳ Defer** (wait for concrete scale/usage trigger) · **❌ Skip** (overkill / YAGNI).

### 🔴 P0 — Critical (Security, Data Integrity & Immediate AI-Readiness — 9 Options, All `⭐ HIGHEST VALUE`)
| ID | Option | Verdict / Status | Real & Practical Value | Primary Files |
|---|---|---|---|---|
| `H-01` ⭐ | Restrict Azure DevOps URLs to `dev.azure.com` / `*.visualstudio.com` (unless `AZURE_DEVOPS_ORG_URL` matches) + explicit `follow_redirects=False` | **✅ Done (Wave 1)** | Stops token/PAT exfiltration via malicious `sources.yaml` PRs | `azure_devops/url_parser.py`, `source.py`, `api_client.py` |
| `H-02` ⭐ | Reject `..`/`/` in decoded URL segments & `document_id`; enforce `is_relative_to(root)` before any `rmtree`/write | **✅ Done (Wave 1)** | Prevents path traversal & unsafe `rmtree` outside project root | `azure_devops/url_parser.py`, `sync_service.py`, `adapters/filesystem.py` |
| `H-03` ⭐ | Validate scheme, port, and Data Center context path on Confluence URLs | **✅ Done (Wave 1)** | Catches `http://` typos & wrong DC context paths before `cme` runs | `confluence/source.py` |
| `H-05` ⭐ | Fix `+` decoding bug in Azure DevOps `path` and `version` query params | **✅ Done (Wave 1)** | Prevents 404s on real paths/branches containing `+` (e.g., `C++Guide.md`) | `azure_devops/url_parser.py` |
| `H-09` ⭐ | Catch `OSError` in `YamlStateRepository.save()` and raise handled domain error | **✅ Done (Wave 1)** | Avoids raw Python tracebacks on read-only/full disks | `adapters/state_yaml.py`, `cli.py` |
| `U-01` ⭐ | Aggregate all startup entry validation errors into one combined report | **✅ Done (Wave 1)** | Fixes all bad URLs in one pass instead of N edit-run cycles | `application/manifest_ops.py`, `bootstrap.py` |
| `AI-01` ⭐ | Token-efficient `cme` export defaults (strip breadcrumbs, TOC, `<font>`, `<mark>`, compact tables, no base64, optional `attachments_export: disabled`) | **✅ Done (Wave 1)** | Cuts 20–40% HTML/token noise per Confluence page via built-in `cme` flags | `confluence/cme_exporter.py`, `adapters/manifest_yaml.py` |
| `F-01` ⭐ | `ProvenanceProcessor` (lean YAML frontmatter + "Do not edit" banner, merged if frontmatter exists) | **✅ Done (Wave 1)** | Gives AI agents `source_url`/`last_modified`/`revision` for citations & stops manual edits | `adapters/processors.py` |
| `F-02` ⭐ | Deterministic `llms.txt` & catalog index generator (content-diffed writes) | **✅ Done (Wave 1)** | Lets AI coding agents discover the right doc in 1 read instead of scanning all files | `adapters/index_writer.py` |

### 🟡 P1 — Core Enhancements (v1.0 Reliability, Ergonomics & Hygiene — 16 Options)
| ID | Option | Verdict / Status | Real & Practical Value | Primary Files |
|---|---|---|---|---|
| `AI-02` ⭐ | `AgentMarkdownProcessor` (normalize `\r\n`/BOM/zero-width/blank lines & warn on base64 data URIs) | **✅ Done (Wave 1)** | Keeps both Confluence and Azure Repos Markdown clean and token-lean | `adapters/processors.py` |
| `R-01` ⭐ | Pin Azure DevOps downloads via Git Blobs API (`objectId` + `resolveLfs=true`) & ignore cache-lag timestamps *(skip 25 MB cap)* | **✅ Done (Wave 1)** | Eliminates branch TOCTOU, supports Git LFS, stops spurious CI re-syncs | `azure_devops/api_client.py`, `source.py`, `change_detection.py` |
| `A-02` ⭐ | Default `--metadata` alongside `--sources` parent directory | **✅ Done (Wave 1)** | Fixes CWD vs `--sources` path mismatch (`--sources docs/sources.yaml`) | `cli.py`, `bootstrap.py` |
| `H-08` | `SIGTERM` cleanup handler + scrub `AZURE_DEVOPS_*`/`CONFLUENCE_*` from `cme` child env | **✅ Done (Wave 1)** | Prevents leaked `/tmp` credential JSONs on CI cancellation | `confluence/cme_exporter.py`, `cli.py` |
| `H-04` | Atomic asset directory swap (temp copy → replace `.md` → swap dirs → cleanup) | **✅ Done (Wave 2)** | Prevents asset deletion on mid-install write failures | `adapters/filesystem.py` |
| `AI-03` | Record `size_bytes` / estimated tokens in `metadata.yaml` + `llms.txt` and warn on oversized docs | **✅ Done (Wave 2)** | Surfaces large pages before they silently degrade agent context | `domain/models.py`, `adapters/state_yaml.py`, `adapters/index_writer.py` |
| `R-03` | Local drift detection via `content_sha256` in `metadata.yaml` | **✅ Done (Wave 2)** | Prevents silently overwriting manual edits and flags local drift in CI | `domain/models.py`, `change_detection.py`, `adapters/state_yaml.py` |
| `A-01` | Extract shared `adapters/http.py` (retry + jitter + HTTP-date `Retry-After`) & shared `secret_value` | **✅ Done (Wave 2)** | Eliminates duplicated retry/secret boilerplate across source adapters | `adapters/http.py`, `adapters/validation.py`, both `api_client.py` |
| `U-02` | Fix stale Confluence-only help text & dynamic width + progress + `--format table\|json\|markdown` *(stdlib, no Rich dep)* | **✅ Done (Help/Width/Progress/--format)** | Dynamic table/JSON/Markdown reports + `stderr` progress with zero extra deps, and `--quiet` | `cli.py`, `application/progress.py`, `application/sync_service.py` |
| `U-03` | `--only`, `--source`, `--check`, `--doctor`, `init` subcommand | **✅ Done** | Fast filtered testing, CI PR freshness gates (exit `3`), and pre-flight validation | `cli.py`, `bootstrap.py` |
| `U-04` | Turnkey CI template (`azure-pipelines.yml` with `AzureCLI@2` / GitHub Actions PR workflow) | **✅ Done (Wave 2)** | Ready-to-copy templates under `examples/ci/` (zero-PAT OIDC on ADO) | `examples/ci/` |
| `F-05` | `CrossLinkProcessor` rewriting links between synced Confluence & Azure DevOps docs | **✅ Done (Wave 2)** | Lets AI agents traverse cross-links locally without auth failures | `adapters/processors.py` |
| `H-06` | Include org/server identifier in Azure DevOps `document_id` to prevent cross-org collisions | **✅ Done (Wave 3)** | Prevents `assets/<document_id>/` collisions across orgs and on-prem servers | `azure_devops/url_parser.py` |
| `H-07` | Detect duplicate logical documents (same page ID / different slug or URL encoding) at startup | **✅ Done (Wave 3)** | Fails startup (exit `2`) when two entries target the same upstream document | `application/manifest_ops.py`, `ports.py`, source adapters |
| `H-10` | Unified corporate TLS/CA (`SSL_CERT_FILE` → `cme` + `truststore` `--use-system-ca`) | **✅ Done (Wave 3)** | Forwards `SSL_CERT_FILE` to `cme` and trusts the OS cert store via `truststore`, by default and also in `cme` | `adapters/http.py`, `cme_exporter.py`, `run_cme.py` |
| `R-02` | Bounded concurrency (`--concurrency N`) for metadata checks & exports | **✅ Done (Wave 3)** | Speeds up large manifests using `ThreadPoolExecutor` + main-thread `metadata.yaml` commits | `sync_service.py`, `cli.py` |

### 🟢 P2 — Future Growth & Explicit Skips (6 Options)
| ID | Option | Verdict / Status | Real & Practical Value |
|---|---|---|---|
| `F-03` | Azure DevOps relative binary image downloading & link rewriting (links to other files point to the repository) | **✅ Done** | Migrated documents need their diagrams |
| `F-04` | Dynamic `collections:` discovery (`source: local ✅ Wave 5`; Confluence trees/CQL & ADO `**/*.md` globs `⏳`) | **✅ Local / ⏳ Remote** | Local folder/glob discovery is live; remote Confluence/ADO expansion stays deferred until >25–30 remote URLs |
| `F-06` | Azure DevOps Wiki, GitHub/GitLab adapters (`⏳`), opt-in `--prune-files` (`✅`) | **✅ --prune-files / ⏳ Adapters** | Add adapters only when an actual doc source is needed; `--prune-files` deletes only files whose hash equals the record |
| `A-03` | Source-neutral package and CLI name (`✅`) & `[confluence]` extra (`❌ Skip`) | **✅ Renamed / ❌ Extra** | Package, folder, and CLI command are all named `docvendor` |
| `R-04` | Advisory OS process lockfile (`.docvendor.lock`) | **❌ Skipped** | Cross-platform `fcntl`/`msvcrt` lockfiles add edge cases CI exclusive locks already solve |
| `A-04` | Formal `metadata.yaml` `v1 -> v2` migration hook | **❌ Skipped** | Pure YAGNI; optional fields with defaults evolve `version: 1` cleanly |

---

## 8. Execution Waves (Status)

1. **Wave 1 — Hardening + AI-Ready Core — ✅ Completed:**
   - **Security & Bugs:** `H-01` ⭐, `H-02` ⭐, `H-03` ⭐, `H-05` ⭐, `H-08` (`SIGTERM` + env scrub), `H-09` ⭐, `R-01` ⭐, `A-02` ⭐, `U-01` ⭐, and `U-02` (help text & dynamic column width).
   - **AI-Agent Output:** `AI-01` ⭐ (`cme` flags + `attachments_export`), `AI-02` ⭐ (`AgentMarkdownProcessor`), `F-01` ⭐ (`ProvenanceProcessor`), and `F-02` ⭐ (`llms.txt`).
2. **Wave 2 — Team Repo & CI Maturity — ✅ Completed:**
   - `H-04` (atomic asset swap), `H-10` (`SSL_CERT_FILE` → `cme` forward), `A-01` (shared `http.py` + `secret_value`), `R-03` (`content_sha256` drift detection), `AI-03` (`size_bytes`/token estimates + oversized-doc warnings), `U-02` (timing, TTY progress, `--format table|json|markdown`), `U-03` (`--only`, `--source`, `--check`), `U-04` (`examples/ci/`), and `F-05` (`CrossLinkProcessor`).
3. **Wave 3 — Implemented Additions (`✅`) & Remaining Trigger-Based Backlog (`⏳`):**
   - **Completed (`✅`):** `H-06` (org-scoped ADO `document_id`), `H-07` (startup duplicate logical document check), `R-02` (`--concurrency N`), `A-03` (source-neutral `docvendor` name), `H-10` (`truststore` + `--use-system-ca`), `U-03` (`--doctor`, `init`), `F-06` (`--prune-files`), and `F-03` (addresses of relative ADO links, download of ADO images).
   - **Deferred (`⏳`):** `F-04` (remote Confluence/ADO collections; local `collections:` done in Wave 5), and `F-06` (Wiki/GitHub adapters).
4. **Explicitly Avoided (`❌ Skipped`):** `R-04` (OS lockfiles), `A-03` optional `cme` extra, and `A-04` schema migrator.
5. **Wave 4 — Deep Audit Hardening & Product Polish — ✅ Completed:**
   - **Security & Parsing:** `ensure_within_root` source-doc symlink guard in `render_llms_txt`; origin-scoped Confluence lookups + `[ref]: url` rewriting in `CrossLinkProcessor`; strict YAML mapping validation in `parse_frontmatter` (stops leading `---` horizontal rules from swallowing content); full chained HTML comment stripping; and Confluence `edit-v2` actionable error hints + case-insensitive `?pageid=`.
   - **Reliability & Performance:** Lock-free main-thread `metadata.yaml` commits in `SyncService`; lazy `AzCliBearerAuth` token refresh (`expires_on` + `401`/`203` retry) and `60.0s` Azure DevOps blob read timeout; Data Center `state` page-ID indexing in `CrossLinkProcessor`.
   - **AI Output & CLI UX:** Azure DevOps H1 title consistency in `ProvenanceProcessor`; directory-grouped `llms.txt` sections (`## <Dir>`); structured `--format json` error payloads on exit `2`/`130`; `NO_COLOR`-aware TTY status colors; actionable missing-manifest hint; and honest `--doctor` check wording + `--use-system-ca`/`cme` CA note.
6. **Wave 5 — LLM-Agent Markdown Hygiene & `source: local` Import — ✅ Completed:**
   - **Confluence Exporter & Attachment Hygiene (`cme_exporter.py`):** Forced `CME_EXPORT__PAGE_HREF=relative` and `CME_EXPORT__PAGE_HREF_RELATIVE_ONLY_IF_ANCESTOR_OF=0` so cross-page links resolve via upstream web URLs into `CrossLinkProcessor`; added single-table Page Properties (`PAGE_PROPERTIES_FORMAT=table`) and lean metadata defaults; added `_strip_disabled_attachment_links` placeholders when `attachments_export: disabled`.
   - **Cross-Source Markdown Normalization (`processors.py`, `markdown_utils.py`, `index_writer.py`):** Extended `normalize_agent_markdown` to normalize Unicode whitespace (`\xa0`, `\u2028`/`\u2029`) and BOM/invisible chars (preserving ZWJ emojis and BOM-prefixed YAML frontmatter), strip empty HTML anchors and trailing ATX hashes, convert ADO `[[_TOC_]]`/`::: mermaid`, convert Setext→ATX headings, compact GFM pipe tables in linear time, standardize `---` rules and `-` bullets, space top-level headings/fences, and warn via `lint_markdown_headings`; added inline-code-safe plain-text `llms.txt` summaries and relative ADO link resolution.
   - **Local Markdown Source (`source: local`):** Added `SourceKind.LOCAL`, manifest `path:` + source-neutral `collections:` (`source: local`) folder/glob import, `LocalSettings` (`LOCAL_DOCS_ROOT`), `--doctor` `collections` / `local_files` offline existence checks, and `LocalSource` with confinement/self-overwrite guards, composite source+asset SHA-256 `revision` tracking, staged local attachments (inline & reference definitions), and `CrossLinkProcessor` / `ProvenanceProcessor` / `llms.txt` / optional `outputs.llms_full_txt` bundle integration.
   - **Post-Wave-5 Hardening:** Wired `allowed_ado_org_url` (including `.env` fallback via `azure_devops_org_url()`) into `CrossLinkProcessor` for self-hosted Azure DevOps Server cross-links; let relative Azure DevOps links from a version-pinned document resolve to the same file configured without a version (default branch); preserved `llms.txt`/`llms-full.txt` when `--source` excludes `collections`; eliminated duplicate/contradictory `--doctor` failure entries; added `cme` lockfile attachment-download verification (`_check_attachments_downloaded`); added `AzCliBearerAuth` unrefreshable-token circuit-breaker & shared `scrubbed_child_env()`; added `.env` loading to `ssl_cert_file()`; reported post-sync `SyncReport.index_error` without masking document failures; hardened `ensure_within_root` / `is_file` against NUL bytes and OS-rejected lengths; and refined nested code-fence, Setext-indent, thematic-break, and short-row GFM table normalization.
   - **Architecture & Product Audit — Options A & B (see [ARCHITECTURE_AND_PRODUCT_AUDIT.md](ARCHITECTURE_AND_PRODUCT_AUDIT.md)):** Accepted CommonMark `<...>` link destinations with spaces and `[bracketed]` link/image labels (e.g. `cme`'s `[[PROJ-1]](url)` Jira links) in the shared Markdown link parsing used by `CrossLinkProcessor`, `LocalSource`, `CmeExporter`, and `index_writer`, percent-encoding spaces in rewritten paths and `#fragments`; added optional single-line `outputs.title` / `outputs.description` for the `llms.txt` / `llms-full.txt` headers; rejected Confluence short `/x/...` links with an actionable hint; added a `git diff` hint to the `DRIFTED` reason; guarded `confluence_markdown_exporter` in the architecture test; and documented attachment-only Confluence updates and AI coding-agent integration (`AGENTS.md` / `CLAUDE.md` / Copilot pointers, `mcpdoc` with its `markdownify` caveat) in `README.md`. A libyaml `CSafeDumper` switch for `metadata.yaml` saves was reverted after review: it escapes emoji and writes 123–128-character keys differently, so it is not byte-identical; `test_save_keeps_the_pure_python_yaml_format` pins the format.
