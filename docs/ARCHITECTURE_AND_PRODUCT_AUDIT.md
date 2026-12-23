# Architectural, Security, Performance & Product Audit — `docvendor`

> **Scope:** Deep, empirically validated architectural, security, performance, UX, and competitive audit of `docvendor`: the `init` commit (`de89156`) plus the staged follow-up changes (Azure DevOps org URL also read from `.env`, default-tolerant `cme` lockfile models, `SSL_CERT_FILE` documentation). Covers Confluence Cloud & Data Center, Azure DevOps Git, and local Markdown sources.
> **Primary Consumer & Document Style:** Synced Markdown outputs and planning docs are built for **AI/LLM coding agents** and **engineering teams**. Every finding below is backed by direct code inspection, live Python/stdlib/package probes against the workspace, and current 2025/2026 ecosystem standards (`llmstxt.org`, Atlassian, Microsoft Learn, Antora, `mkdocs-multirepo`, Mintlify, Context7, Repomix, and `mcpdoc`).
> **Baseline Verification Status:** `303` passing tests, `96.17%` branch coverage, `0` `ruff` / `pyrefly` errors, `0` `# type: ignore` or `Any` in `src/`, `0` AST duplicate definitions, `uv lock --check` green (`54` packages), and Clean/Hexagonal boundaries enforced by [test_architecture.py](../tests/test_architecture.py).
> **Revision (2026-12-15):** A second validation pass re-checked every claim against the code, the installed `cme 5.9.0` source, live probes, and a re-run benchmark. It found **no critical bug**, corrected the claims listed in [Second Validation Pass](#second-validation-pass-2026-12-15), and re-ranked every item. IDs were renumbered to match the corrected priorities; the roadmap's **Was** column maps each new ID to its first-pass ID.
> **Status (2026-12-17):** Options A and B are implemented: `P1-1`, `P1-2`, `P1-4` (doc note), `P1-5`, `P1-6`, `P1-7`, `P2-2`, and `P2-5` are ✅ Done. The libyaml step in `P1-3` was reverted after review because it changes the `metadata.yaml` format. Two optional extras were left out after validation (see `P1-5` and `P1-6`).
> **Status (2026-12-23):** `P2-8` is ✅ Done, as the subcommand `docvendor init`; the root command still syncs. For `P2-3`, links to other Data Center pages now have the address of the server, but the first-run and reverse gaps are open. `P2-11` is ✅ Done: a sync and `fetch` save the images of Azure DevOps files, and other relative links point to the repository. Line numbers in the links of this document are those at the time of the audit.

---

## 0. Executive Validation Summary & Baseline Strengths

### Verified Strengths (Preserve As-Is)
- **Clean/Hexagonal Boundaries:** Inward-only imports ([domain/models.py](../src/docvendor/domain/models.py), [application/ports.py](../src/docvendor/application/ports.py)) keep business rules pure and testable with in-memory fakes.
- **Crash-Safe Atomic Persistence:** [atomic_write_bytes](../src/docvendor/adapters/filesystem.py#L43-L57) (`mkstemp` + `flush` + `fsync` + `0o644` `replace`), lock-free main-thread `metadata.yaml` commits under `--concurrency` ([sync_service.py](../src/docvendor/application/sync_service.py#L105-L166)), and non-masking `SyncReport.index_error` handling ([bootstrap.py](../src/docvendor/bootstrap.py#L357-L367)).
- **Security Posture:** `follow_redirects=False` on all `httpx.Client` instances, scheme/host/port/base-path allowlists, traversal rejection in `url_parser.py` and `ensure_within_root`, `scrubbed_child_env()` for both `cme` and `az` subprocesses, and mode `0600` temp credential files.
- **Empirically Confirmed `cme 5.9.0` Internals:** Live inspection of installed `confluence-markdown-exporter 5.9.0` confirmed `DatabaseDataCache` and `PageMetadataCache` are process-local in-memory caches (class-level dicts; safe under `--concurrency` subprocess isolation) and `_CmeLock` ([cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L118-L158)) accurately catches silent attachment download failures.

### First Validation Pass (Hypothesis → Refinement)

| Finding | Initial Hypothesis | Refinement (second-pass corrections in *italics*) |
| --- | --- | --- |
| Angle-bracket & nested-bracket Markdown links (now `P1-1`, `P1-2`) | Thought to only affect `CrossLinkProcessor` and `LocalSource` | Nested brackets also affect `index_writer` summaries (`_INLINE_LINK_RE`/`_INLINE_IMAGE_RE` duplicate the shared regex). *Angle brackets do not affect `index_writer`, and `CmeExporter` only fails on input `cme` never writes (corrections 1–2).* |
| Per-document `metadata.yaml` save cost (now `P1-3`) | Thought to be minor overhead for bulk imports | Cost grows with N² on runs that export many documents. *Re-measured `2.41s` (200 docs) / `14.7s` (500); a libyaml switch was tried and reverted because it changes the file format (correction 7, `P1-3`).* |
| CLI onboarding (now `P2-8`) | Considered `docvendor init` subcommand | Adding a Typer subcommand converts Typer from single-command mode to a multi-command group, breaking `docvendor --doctor` / `docvendor`. A **`--init` flag** preserves 100% CLI compatibility. *Reverses an earlier deferral: owner decision (correction 12).* |
| Asset swap rollback (now `P2-1`) | Swap `target_assets` before `atomic_write_bytes` | Swapping before `atomic_write_bytes` also requires handling **first-time asset creation** (`old_assets is None` -> delete `target_assets` if `.md` write fails). *Rare and self-healing (correction 5).* |
| Data Center `/display/` Run-1 links (now `P2-3`) | Thought a callback during `export` would fix Run-1 cross-links | Under `--concurrency > 1`, sibling workers run concurrently; a pre-export lookup for `/display/` entries resolves IDs before workers start. *Without a shared cache, and only the less common link direction (correction 8).* |
| Tiny-link URLs (now `P2-2`) | Checked `/wiki/x/...` on Cloud | Live probe confirmed **both** Cloud `/wiki/x/<id>` and Data Center `/x/<id>` are rejected; regex should handle `(?:wiki/)?x/`. *The error already lists the accepted URL forms (correction 9).* |
| Architecture dependency guard (now `P2-5`) | General `INFRASTRUCTURE` check | Checked `pyproject.toml`: **6 of 7** runtime packages are listed; only `confluence_markdown_exporter` is missing. *No `src/` module imports it (correction 6).* |

### Second Validation Pass (2026-12-15)

| # | First-Pass Claim | Correction | Evidence |
| --- | --- | --- | --- |
| 1 | `cme` frequently emits angle-bracketed destinations (`<my diagram.png>`) | `cme 5.9.0` never does: it writes spaces as `%20` in image, attachment, draw.io, and Gliffy paths. The angle-bracket gap concerns local and Azure DevOps Markdown only. | `confluence_markdown_exporter/confluence.py` (`convert_img`, `convert_attachments`) |
| 2 | `extract_headings_and_summary` fails on `<path with spaces>` | It handles them: `See [My Guide](<my guide.md>) now.` becomes `See My Guide now.` | Live probe |
| 3 | Badge images such as `[![Build](badge.svg)](ci.html)` are skipped | The inner image matches and is copied; only the outer link is not rewritten by `CrossLinkProcessor`. | Live probe |
| 4 | *(not covered)* | `cme` writes Jira issue links as `[[PROJ-1]](url)` because docvendor disables Jira enrichment; these stay raw in `llms.txt` summaries. This is the most common real nested-bracket case. | `CME_EXPORT__ENABLE_JIRA_ENRICHMENT=false` in [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L230); live probe |
| 5 | Four confirmed critical (P0) bugs | None is critical: two link-parsing gaps (`P1-1`, `P1-2`), a rare failure that heals on the next run (`P2-1`: the record is not saved, so `decide()` sees a stale revision and re-exports), and a test-only guard (`P2-5`). | [change_detection.py](../src/docvendor/domain/change_detection.py#L47-L53) |
| 6 | `INFRASTRUCTURE` checks "6 of them (`httpx`, …, `subprocess`, `truststore`)" | It lists six runtime packages plus the stdlib `subprocess` module. No `src/` module imports `confluence_markdown_exporter` (`cme` runs as a subprocess), so the missing entry guards a hypothetical import. | [test_architecture.py](../tests/test_architecture.py#L13-L22) |
| 7 | `116x` `metadata.yaml` overhead; fix by throttling saves | The ratio to a single save is expected (N saves); the absolute N² cost matters. libyaml cuts it 3.3–4.4× but is not byte-identical (it escapes emoji and writes 123–128-character keys differently), so it was reverted. The three state loads per run cost milliseconds. | Benchmark in `P1-3` |
| 8 | Data Center `/display/` pre-fetch with a per-URL `RemoteDocument` cache | `cme` on Data Center usually writes `/display/` links, which already match `/display/` entries without stored state; the item covers the less common page-id direction and misses the documented reverse gap. A cache shared by worker threads conflicts with the no-shared-mutable-state rule under `--concurrency`. | [README.md](../README.md#L455), `CLAUDE.md` |
| 9 | Tiny links fail "with a generic error" | The error already lists the accepted URL forms; it only does not name the short link as the cause. | [url_parser.py](../src/docvendor/adapters/sources/confluence/url_parser.py#L53-L56) |
| 10 | `processors.py` is ~30% of `src/` | About 16% (868 of 5,477 lines). | `wc -l` |
| 11 | `llms-full.txt` has no size/token visibility; High impact | `llms.txt` already shows a token estimate per document and the sync warns about oversized documents; only the bundle total is missing. Impact is Medium-Low. | [index_writer.py](../src/docvendor/adapters/index_writer.py#L280-L284), [sync_service.py](../src/docvendor/application/sync_service.py#L303-L310) |
| 12 | `--init` and remote Azure DevOps `collections:` are P1 | Both reverse or tighten deferrals in [IMPROVEMENTS_AND_HARDENING.md](IMPROVEMENTS_AND_HARDENING.md) (`U-03` `init` subcommand deferred; `F-04` remote collections deferred until >25–30 remote URLs) without saying so. | IMPROVEMENTS_AND_HARDENING.md lines 374, 386, 403 |
| 13 | Line anchors, scope line, competitor names | Fixed the missing-manifest (`manifest_yaml.py` L208-L212), Known Limitations (`README.md` L441-L449), and `bootstrap.py` anchors; replaced the undefined "Option 1 polish" scope; competitor names now match their Atlassian Marketplace listings. | — |

---

## 1. 🛡️ Hardening, Performance & Stability

### `P1-1` — Support Angle-Bracketed Link & Asset Destinations with Spaces (`<my guide.md>`)
* **Issue / Opportunity:** CommonMark allows angle-bracketed destinations containing spaces, such as `![Flow](<my diagram.png>)`, `[My Guide](<my guide.md>)`, and `[ref]: <my diagram.png>`. The shared regexes forbid whitespace inside `<...>`, so `LocalSource` does not copy such images (the synced doc keeps a link to a file that is not next to it, with no error), and `CrossLinkProcessor` leaves such links to other synced docs unrewritten. `cme 5.9.0` never writes these destinations (it percent-encodes spaces), so Confluence exports are not affected; the gap concerns local Markdown and Azure DevOps repo files written by tools or people that use `<...>`.
* **Evidence / Location:**
  - [markdown_utils.py](../src/docvendor/adapters/markdown_utils.py#L14-L23): `LINK_TARGET_TITLE_RE` (`^<?([^\s<>]+)>?`) does not match `<my guide.md>`; `REF_DEF_RE` (`(<?)([^\s<>]+)(>?)`) matches `[ref]: <my diagram.png>` but captures `my` as the target.
  - Consumers: [processors.py](../src/docvendor/adapters/processors.py#L777) (`CrossLinkProcessor._rewrite_segment`), [local/source.py](../src/docvendor/adapters/sources/local/source.py#L305-L335) (`_collect_referenced_assets`, `_rewrite_asset_link`, `export`), and [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L170) (`_strip_disabled_attachment_links`; unaffected in practice).
  - `index_writer` is **not** affected: `extract_headings_and_summary` strips `[My Guide](<my guide.md>)` to `My Guide` (live probe).
* **Proposed Solution:** ✅ Done: `LINK_TARGET_TITLE_RE` and `REF_DEF_RE` in [markdown_utils.py](../src/docvendor/adapters/markdown_utils.py) accept both forms and expose one named `target` group (via conditional groups), so `CrossLinkProcessor`, `LocalSource`, and `CmeExporter` read `group("target")` instead of needing a new helper. Rewritten targets were already `%20`-encoded; reference definitions keep their angle brackets.
* **Impact vs. Effort:** Medium impact (local / Azure DevOps docs with spaces in file names) / Low-Medium effort (~40–60 LOC including tests across three consumers).
* **Priority:** **P1** · **Practical Verdict:** **✅ Done**

### `P1-2` — Support One-Level Nested Brackets in Markdown Link & Image Labels (`[[RFC] Title](url)`)
* **Issue / Opportunity:** Links whose label includes brackets, such as `[[RFC] Architecture](docs/arch.md)` or `![[ADR-1] Flow](diagram.png)`, are skipped because `[^\[\]\n]+` rejects any `[` or `]` inside the label. `cme` itself writes Jira issue links as `[[PROJ-1]](url)` (docvendor disables Jira enrichment, so `cme` falls back to this form), and these stay raw in `llms.txt` summaries. For clickable badges (`[![Build](badge.svg)](ci.html)`) the inner image matches and is copied; only the outer link is not rewritten.
* **Evidence / Location:**
  - [markdown_utils.py](../src/docvendor/adapters/markdown_utils.py#L24-L32) (`MARKDOWN_LINK_OR_IMAGE_RE`), [processors.py](../src/docvendor/adapters/processors.py#L63) (`_LINK_RE`), and [index_writer.py](../src/docvendor/adapters/index_writer.py#L27-L29) (`_INLINE_IMAGE_RE`, `_INLINE_LINK_RE`, `_REF_LINK_RE`, near-duplicates of the shared regex).
  - **Live probe:** `CrossLinkProcessor`'s regex and the shared regex find no link in `[[RFC] Title](docs/arch.md)` or `![[ADR-1] Flow](diagram.png)`, and `extract_headings_and_summary` returns `Tracks [[PROJ-1]](https://jira/x) now.` unchanged.
* **Proposed Solution:** ✅ Done: the shared `LINK_LABEL_PART` accepts a `[bracketed]` run inside a label unless that run starts a link of its own (`[...](`). The innermost link therefore still wins, as in CommonMark, and the image inside `[![Build](badge.svg)](ci.html)` is still the match (the outer link stays unrewritten, as before). `processors.py` and `index_writer.py` build their regexes from `LINK_LABEL_PART` / `LINK_DESTINATION_PART` instead of duplicating them; `index_writer` keeps separate image and link passes so linked images reduce to their alt text. Already-synced documents pick up new cross-link rewrites on their next upstream change or with `--force` (processor output is not versioned); local documents whose newly recognised assets change their `revision` re-export once.
* **Impact vs. Effort:** Low-Medium impact (cleaner `llms.txt` summaries, rare missed cross-links) / Very Low effort (~10 LOC plus tests; reduces duplication).
* **Priority:** **P1** · **Practical Verdict:** **✅ Done**

### `P1-3` — Per-Document `metadata.yaml` Save Cost (libyaml Tried and Reverted; Keep Save-After-Every-Document)
* **Issue / Opportunity:** Every exported document calls `SyncService._commit_record()`, which YAML-serializes the entire `SyncState` and calls `os.fsync()`, so a run that exports N documents costs O(N²). This only applies to runs that export many documents (first sync, `--force`, regenerating after a processor change); unchanged documents are skipped and trigger no save.
* **Evidence / Location:** [sync_service.py](../src/docvendor/application/sync_service.py#L105-L110) and [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L96-L110).
* **Measured (second pass, records built with `tests/fakes.py`):**

  | Documents | Per-document saves (current) | One save (current) | Per-document saves (libyaml `CSafeDumper`) |
  | --- | --- | --- | --- |
  | 200 | `2.41s` | `0.024s` | `0.55s` |
  | 500 | `14.7s` | `0.060s` | `4.5s` |

  The first pass measured `4.545s` at 200 documents with larger records. The ratio to a single save is expected (N saves); the absolute N² cost is what matters.
* **Proposed Solution:**
  1. **❌ Reverted (2026-12-17, after code review):** dumping with `yaml.CSafeDumper` is *not* byte-identical. libyaml escapes characters outside the Basic Multilingual Plane (the emoji in a title becomes `\U0001F680`) and writes 123–128-character keys as plain keys where PyYAML writes `? key`. Existing `metadata.yaml` files would be rewritten on upgrade, and the format could flip between machines with and without libyaml. The saving (about 2 s at 200 and 10 s at 500 exported documents) is small next to a `cme` export per page, so `save()` keeps `yaml.safe_dump`; `test_save_keeps_the_pure_python_yaml_format` guards the format.
  2. **Defer (only for 500+ document vaults):** a time-throttled flush (for example at most every 2 s, plus a final flush in `finally:`). A crash then loses the unsaved records: most documents are simply re-exported (`decide()` sees a stale revision), but force-exported documents can show as `DRIFTED` (as the README already notes for `SIGTERM`), and it relaxes the crash-safe resume rule in `CLAUDE.md`.
  3. **Skip:** the three `metadata.yaml` loads per run ([bootstrap.py](../src/docvendor/bootstrap.py#L294), [sync_service.py](../src/docvendor/application/sync_service.py#L73), [bootstrap.py](../src/docvendor/bootstrap.py#L360)) cost milliseconds each; passing state between them is not worth the plumbing.
* **Impact vs. Effort:** Low impact (seconds on runs that export hundreds of documents) / no low-risk fix left (libyaml reverted).
* **Priority:** **P1** · **Practical Verdict:** **❌ Reverted (libyaml) / ⏳ Defer (throttle) / ❌ Skip (state reloads)**

### `P1-4` — Document Confluence Attachment-Only Update Behavior (Optional Version Check Later)
* **Issue / Opportunity:** Uploading a new version of an attached image/PDF in Confluence does not bump `page.version.number` or `createdAt`, so `ConfluenceApiClient` skips updating the attachment until page text edits or `--force --only <dest>` is run. (Not re-tested against a live Confluence instance in the second pass.)
* **Evidence / Location:** [confluence/api_client.py](../src/docvendor/adapters/sources/confluence/api_client.py#L104-L109) and [README.md](../README.md#L447-L456) (now listed under Known Limitations).
* **Proposed Solution:** ✅ Done: README Known Limitations documents this and the `docvendor --force --only <destination>` workaround. Optionally add an opt-in manifest setting (`check_attachment_versions: true`) later to include attachment versions in the heartbeat when teams update embedded diagrams frequently without editing page prose.
* **Impact vs. Effort:** Medium impact / Trivial effort (doc note) · Medium effort (opt-in check).
* **Priority:** **P1** (doc note) / **P2** (opt-in check) · **Practical Verdict:** **✅ Done (doc note) / ⏳ Defer Check**

### `P2-1` — Swap `target_assets` Before Writing `target_file` (Narrow a Rare `.md` / `assets/` Mismatch)
* **Issue / Opportunity:** In `LocalDocumentWriter._install_with_assets`, `atomic_write_bytes(target_file, markdown_bytes)` executes **before** the `target_assets` swap. If a rename in the swap raises (e.g., a Windows file lock, antivirus, or a permissions change), `old_assets` is restored while `target_file` already holds the **new** Markdown. The window is rare and heals itself: the document is reported `FAILED`, its record is not saved, and the next run re-exports it because `decide()` sees the stale revision.
* **Evidence / Location:** [filesystem.py](../src/docvendor/adapters/filesystem.py#L126-L139).
* **Proposed Solution:** Perform the `target_assets` swap **before** `atomic_write_bytes(target_file, markdown_bytes)`:
  1. Move existing `target_assets` -> `old_assets` (if present), then move `new_assets` -> `target_assets`.
  2. Call `atomic_write_bytes(target_file, markdown_bytes)`.
  3. On any `BaseException` during `atomic_write_bytes`, restore state: remove the new `target_assets` (`rmtree(..., ignore_errors=True)`), and if `old_assets` exists, move it back to `target_assets` (when `old_assets is None`, the newly created `target_assets` is simply removed).
* **Impact vs. Effort:** Low impact (narrows a rare, self-healing window) / Very Low effort (~12 LOC plus rollback tests).
* **Priority:** **P2** · **Practical Verdict:** **⏳ Optional**

### `P2-2` — Actionable Error Hint for Confluence Short Tiny-Links (`/wiki/x/...` & `/x/...`)
* **Issue / Opportunity:** Confluence's "Copy Link" action can emit short tiny-links (`https://company.atlassian.net/wiki/x/AQAA...` on Cloud; `https://confluence.corp/x/AQAA...` on Data Center). Both are rejected with `Unsupported Confluence page URL (expected /pages/<id>/, ?pageId=<id> or /display/<SPACE>/<Title>)`, which lists the accepted forms but does not say that a short link is the cause, as the `/pages/edit-v2/` message already does.
* **Evidence / Location:** [confluence/url_parser.py](../src/docvendor/adapters/sources/confluence/url_parser.py#L41-L56).
* **Proposed Solution:** ✅ Done: `parse_page_url` matches `/x/<code>` at the end of the path (Cloud `/wiki/x/`, Data Center `/x/`, with or without a context path) and raises `ConfigurationError` telling the user to open the link in a browser and copy the full `/pages/<id>/...` or `?pageId=<id>` URL; the README lists it under Common Errors.
* **Impact vs. Effort:** Low-Medium impact / Very Low effort (~5 LOC plus a test).
* **Priority:** **P2** · **Practical Verdict:** **✅ Done**

### `P2-3` — Data Center `/display/` Cross-Links: First-Run Page-ID Links & the Reverse Gap
* **Issue / Opportunity:** `CrossLinkProcessor` adds page-id keys only from `initial_state`. On a first run, entries configured as `/display/SPACE/Title` have no stored `document_id`, so links to them written as `/pages/<id>` or `?pageId=<id>` stay unrewritten, and later runs skip the unchanged linking docs. This is the less common direction: per the README's Known Limitations, `cme` on Data Center usually writes page links as `/display/SPACE/Title`, and those match `/display/` entries directly without stored state. The larger, already documented gap is the reverse: `cme`'s `/display/` links to pages configured by page id stay upstream links. A pre-export lookup of `/display/` entries does not fix that; it needs the space key and title of page-id entries (for example stored in `metadata.yaml`).
* **Evidence / Location:** [bootstrap.py](../src/docvendor/bootstrap.py#L294-L329), [processors.py](../src/docvendor/adapters/processors.py#L619-L632), and [README.md](../README.md#L455).
* **Proposed Solution:** Defer until Data Center pages are actually synced, then address both directions together. If the first-run case is implemented, resolve missing `/display/` IDs in `bootstrap` before the run with one metadata call per such entry (first run only) and **no** per-URL `RemoteDocument` cache: a cache shared by worker threads conflicts with the rule to keep `fetch_remote` / `export` free of shared mutable state under `--concurrency`.
* **Impact vs. Effort:** Medium impact (Data Center only) / Medium effort.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer Until Data Center Pages Are Synced** (owner decision 2026-12-15: not needed now; revisit only if Data Center pages that link to each other are synced)

### `P2-4` — Cache `ssl_cert_file()` Once per Confluence Source Run
* **Issue / Opportunity:** `CmeExporter.export()` calls `ssl_cert_file()` on every page export, instantiating `_TlsSettings()` and re-reading `.env`.
* **Evidence / Location:** [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L236) and [http.py](../src/docvendor/adapters/http.py#L44-L47).
* **Measured:** about `0.8 ms` per call, next to a `cme` subprocess that takes seconds per page.
* **Proposed Solution:** None; reading the setting per export keeps `.env` changes and tests simple at negligible cost.
* **Impact vs. Effort:** Negligible impact / Very Low effort.
* **Priority:** **P2** · **Practical Verdict:** **❌ Skip**

---

## 2. 🏛️ Architecture & Codebase Modernization

### `P2-5` — Guard `confluence_markdown_exporter` in `tests/test_architecture.py`
* **Issue / Opportunity:** `pyproject.toml` lists 7 runtime dependencies; `INFRASTRUCTURE` in `tests/test_architecture.py` covers six of them (`httpx`, `yaml`, `pydantic`, `pydantic_settings`, `typer`, `truststore`) plus the stdlib `subprocess` module, and omits `confluence_markdown_exporter`. No module under `src/` imports it (`cme` runs as a subprocess; only `tests/adapters/confluence/test_cme_exporter.py` imports its lockfile models), so the missing entry guards a hypothetical future import.
* **Evidence / Location:** [pyproject.toml](../pyproject.toml#L10-L18) and [test_architecture.py](../tests/test_architecture.py#L13-L22).
* **Proposed Solution:** ✅ Done: added `"confluence_markdown_exporter"` to `INFRASTRUCTURE` in [tests/test_architecture.py](../tests/test_architecture.py#L13-L22).
* **Impact vs. Effort:** Low impact (completes the runtime-dependency list in the boundary check) / Trivial effort (1 line).
* **Priority:** **P2** · **Practical Verdict:** **✅ Done**

### `P2-6` — Modularize 868-LOC `adapters/processors.py` into `adapters/processors/`
* **Issue / Opportunity:** [processors.py](../src/docvendor/adapters/processors.py) is **868 lines** (about 16% of the 5,477 lines in `src/`), combining three unrelated processors: `AgentMarkdownProcessor` + Markdown normalization/linting (~480 LOC), `ProvenanceProcessor` (~60 LOC), and `CrossLinkProcessor` (~320 LOC). A `grep` confirmed only `bootstrap.py` and `tests/adapters/test_processors.py` import from it, and only its 5 public names.
* **Evidence / Location:** [processors.py](../src/docvendor/adapters/processors.py#L1-L872), [bootstrap.py](../src/docvendor/bootstrap.py#L15-L19), and [test_processors.py](../tests/adapters/test_processors.py#L11).
* **Proposed Solution:** Convert `adapters/processors.py` into a package `adapters/processors/` with `agent_markdown.py`, `provenance.py`, `cross_links.py`, and `__init__.py` re-exporting all 5 public symbols (`AgentMarkdownProcessor`, `ProvenanceProcessor`, `CrossLinkProcessor`, `normalize_agent_markdown`, `lint_markdown_headings`). Zero API breakage and no new abstractions.
* **Impact vs. Effort:** Medium maintainability impact / Low effort (pure refactor, no behavior change).
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer Until the Next Change Inside `processors.py`**

### `P2-7` — YAGNI Coupling Watchpoints (`bootstrap.py` & `CrossLinkProcessor`)
* **Observation (Keep Pragmatic Today):**
  1. [bootstrap.py](../src/docvendor/bootstrap.py#L93-L107), [L190-L207](../src/docvendor/bootstrap.py#L190-L207), and [L317-L322](../src/docvendor/bootstrap.py#L317-L322) call `LocalSource`-specific helpers (`expand_collections`, `check_files_exist`) and use `isinstance(local_source, LocalSource)` / `isinstance(ado_source, AzureDevOpsSource)` checks.
  2. `CrossLinkProcessor` imports `parse_page_url` and `parse_repo_file_url` directly from the Confluence and Azure DevOps adapter packages.
* **Proposed Solution:** **Do NOT over-engineer today.** With 1 collection source and 3 total sources, concrete wiring in the composition root is simpler and clearer than premature protocols. Introduce a tiny `CollectionExpander` protocol only when implementing remote `collections:` (`P2-10`), and link-resolver decoupling only if adding a 4th+ source.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer Until Triggered**

---

## 3. 🎨 CLI UX & Developer Experience Enhancements

### `P1-5` — Spec-Compliant `llms.txt` Custom `outputs.title` / `description` (Optional Bundle-Size Line)
* **Issue / Opportunity:** Per `llmstxt.org`, the `# H1` of `llms.txt` names the project and the `> blockquote` summarizes it; today both are hardcoded (`# Documentation Index`, `> Synced technical documentation index generated by docvendor.`), and `llms-full.txt` likewise uses `# Documentation Bundle`. Size visibility already exists per document: `llms.txt` lists a `~Nk tokens` estimate for each doc, and the sync warns about documents above `max_doc_size_bytes`. Only the `llms-full.txt` bundle total is not reported.
* **Evidence / Location:** [index_writer.py](../src/docvendor/adapters/index_writer.py#L231-L277), [index_writer.py](../src/docvendor/adapters/index_writer.py#L280-L284) (`_format_tokens`), [sync_service.py](../src/docvendor/application/sync_service.py#L303-L310) (oversized-document warning), and [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L59-L84).
* **Proposed Solution:** Add optional `outputs.title` and `outputs.description` strings (with the current values as defaults) used by both files' headers. ✅ Done; blank or multi-line values are rejected when the manifest loads. The optional `llms-full.txt` total-size log line was left out: `llms.txt` already shows a token estimate per document, so the extra line adds little.
* **Impact vs. Effort:** Medium-Low impact / Very Low effort (~25 LOC).
* **Priority:** **P1** · **Practical Verdict:** **✅ Done**

### `P1-6` — Actionable `DRIFTED` Micro-Copy & `--dry-run` Output Preview Note
* **Issue / Opportunity:**
  1. `decide()` reports `local file modified since last sync (use --force to overwrite)` without suggesting `git diff` to inspect local edits before overwriting. The only test checks the substring `local file modified` ([test_change_detection.py](../tests/domain/test_change_detection.py#L183)), so the new wording keeps it passing.
  2. `--dry-run` skips the configured `outputs.llms_txt` / `outputs.llms_full_txt` writes without saying so.
* **Evidence / Location:** [change_detection.py](../src/docvendor/domain/change_detection.py#L57) and [bootstrap.py](../src/docvendor/bootstrap.py#L349-L355).
* **Proposed Solution:** Update the `DRIFTED` message to `local file modified since last sync (inspect with 'git diff'; use --force to overwrite)` (✅ Done). The `--dry-run` note was dropped after validation: the dry-run summary is already titled `Sync summary (dry run, nothing written)`.
* **Impact vs. Effort:** Low-Medium UX impact / Trivial effort (~8 LOC).
* **Priority:** **P1** · **Practical Verdict:** **✅ Done** (message)

### `P2-8` — Non-Breaking `docvendor --init` Starter Manifest Scaffolding
* **Issue / Opportunity:** When installed globally via `uv tool install`, running `docvendor` in a fresh repo fails with `Manifest not found: sources.yaml (create one from sources.example.yaml or pass --sources <path>)`, referencing a `sources.example.yaml` file that only exists inside this source repo.
* **Evidence / Location:** [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L208-L212), [cli.py](../src/docvendor/cli.py#L179-L245), and [README.md](../README.md#L65-L73).
* **Design Validation:** Adding a Typer subcommand (`@app.command("init")`) would turn the CLI into a subcommand group and break existing single-command invocations (`docvendor --doctor`, `docvendor --sources ...`). Using a boolean option **`--init`** (just like `--doctor`) preserves 100% backward compatibility.
* **Proposed Solution:** Add `--init` on `main()` (refusing to overwrite an existing `--sources` file, writing a commented starter manifest, and printing next steps `docvendor --doctor` -> `docvendor --dry-run`), and update the missing-manifest hint in `manifest_yaml.py` to mention `--init`.
* **Owner Decision:** The hardening plan deferred an `init` command (`U-03` in [IMPROVEMENTS_AND_HARDENING.md](IMPROVEMENTS_AND_HARDENING.md)) until there is a concrete need. Worth doing once teams install the tool with `uv tool install` in their own repositories.
* **Result (2026-12-23):** Implemented as a subcommand. A Typer callback with `invoke_without_command` keeps every call without a subcommand, so the compatibility problem above does not occur.
* **Impact vs. Effort:** Medium onboarding impact (shared installs) / Low effort (~35 LOC).
* **Priority:** **P2** · **Practical Verdict:** **✅ Done** (as `docvendor init`)

### `P2-9` — Optional `--doctor --online` Connectivity Probe
* **Issue / Opportunity:** `--doctor` validates config/binaries offline; expired PATs or missing Confluence space read permissions surface only on `--dry-run`.
* **Evidence / Location:** [bootstrap.py](../src/docvendor/bootstrap.py#L159-L163).
* **Proposed Solution:** Keep `--doctor` offline and fast by default; add `--online` only if users request single-command live token verification beyond `--dry-run`.
* **Priority:** **P2** · **Practical Verdict:** **⏳ Defer**

---

## 4. 🚀 Competitive Gap Analysis & Feature Expansion

### 2025/2026 Ecosystem Positioning

| Category | Representative Tools (2025/2026) | Their Focus | How `docvendor` Compares |
| --- | --- | --- | --- |
| **Git -> Confluence Sync** | *Repo Docs* (GitHub Markdown Sync for Confluence), *CodeDoc* (Git Sync for Confluence) | Publish Markdown/code from Git repos into Confluence pages | Opposite direction; does not unify docs inside coding repos or target LLM token efficiency. |
| **Multi-Repo Doc Portals** | *Antora*, *mkdocs-multirepo-plugin*, *Docusaurus*, *Mintlify* | Aggregate docs across Git repos for human web portals | Strong dynamic folder/glob discovery & relative image sync; Mintlify adds native `llms.txt` + MCP; none extract Confluence Cloud/DC cleanly into Git. |
| **AI Context Packagers / MCP** | *Repomix*, *Gitingest*, *Context7*, *`mcpdoc`* | Token-lean single-file bundles (`Repomix`), `llms.txt` MCP serving (`mcpdoc`), live library docs (`Context7`) | Operate on code or public docs already in Git/web; `docvendor` uniquely bridges **private Confluence + Azure Repos + local Markdown vaults** into clean, incremental Git-tracked Markdown + `llms.txt`/`llms-full.txt`. |

### High-Value Differentiators & Capabilities

1. **`P1-7` — Turnkey AI Coding-Agent Integration Guide (`README.md`)**: Document ready-to-copy snippets showing how to reference generated `llms.txt` / `llms-full.txt` from `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, and optionally expose it via `mcpdoc` MCP — matching Mintlify/Context7 agent onboarding with **zero runtime dependencies**. The README's current AI-assistant section ([README.md](../README.md#L481-L488)) covers this repository's own contributor instructions, not how a consuming repository points agents at the generated files. **Priority: P1 (✅ Done: README section "Using the Synced Docs with AI Coding Agents"; it points `mcpdoc` at `llms-full.txt` because `mcpdoc` only reads the local files it is started with)**
2. **`P2-10` — Remote `collections:` for Azure DevOps Git Folder Globs (`F-04`)**: Extend the `collections:` section with `source: azure_devops` using the Azure DevOps Git Items API (`recursionLevel=Full`) + `glob` filtering so teams syncing many repo Markdown docs don't list every file manually. **Priority: P2 (⏳ Defer until more than 25–30 remote Azure DevOps URLs, matching the `F-04` trigger in [IMPROVEMENTS_AND_HARDENING.md](IMPROVEMENTS_AND_HARDENING.md))**
3. **`P2-11` — Azure DevOps Relative Binary Image Sync (`F-03`)**: Reuse `markdown_utils.py` link helpers so `AzureDevOpsSource` downloads relative `./img.png` blobs (in `referenced` mode) or emits `[Image omitted: ...]` placeholders (in `disabled` mode), giving parity with `ConfluenceSource` and `LocalSource`. Already listed under Known Limitations ([README.md](../README.md#L454)). **Priority: P2 (✅ Done; in `disabled` mode, the images link to the repository)**
4. **`P2-12` — Additional Sources & Confluence Descendant `collections:` (`F-04` Confluence / `F-06`)**: Add `SourceKind.AZURE_DEVOPS_WIKI` (`/_wiki/wikis/...`, reusing `AzCliBearerAuth` + `http.py`), `SourceKind.GITHUB` (`gh auth token` / `GITHUB_TOKEN`), or Confluence descendant page discovery when concrete team sources require them. **Priority: P2 (⏳ Defer)**
5. **Explicit Non-Goals (Avoid Over-Engineering):** Do **not** embed LLM summarization/vector RAG, an internal MCP server binary, or a persistent file-watcher daemon; deterministic CLI + Git + `llms.txt`/`llms-full.txt` + external `mcpdoc` keeps complexity low and reproducibility 100%.

---

## 5. Prioritized Roadmap Matrix

### 🔴 P0 — Critical
None. The second validation pass found no critical bug: the four former P0 items are two link-parsing gaps (`P1-1`, `P1-2`), a rare failure that heals on the next run (`P2-1`), and a test-only guard (`P2-5`).

### 🟡 P1 — Do Now / Worth Doing Soon (UX, AI Output, Performance)
| ID | Was | Item | Evidence / Location | Verdict | Impact / Effort |
| --- | --- | --- | --- | --- | --- |
| **P1-1** | `P0-1` | Angle-bracketed destinations with spaces (`<my guide.md>`) in `CrossLinkProcessor` and `LocalSource` | [markdown_utils.py](../src/docvendor/adapters/markdown_utils.py#L14-L23), [processors.py](../src/docvendor/adapters/processors.py#L777), [local/source.py](../src/docvendor/adapters/sources/local/source.py#L329) | **✅ Done** | Medium / Low-Med |
| **P1-2** | `P0-2` | One-level nested brackets (`[[RFC] Title](url)`, `cme`'s `[[PROJ-1]](url)`) & shared link regex in `index_writer` | [markdown_utils.py](../src/docvendor/adapters/markdown_utils.py#L24-L32), [processors.py](../src/docvendor/adapters/processors.py#L63), [index_writer.py](../src/docvendor/adapters/index_writer.py#L27-L29) | **✅ Done** | Low-Med / Very Low |
| **P1-3** | `P1-6a` | `metadata.yaml` save cost (libyaml reverted, throttle deferred, reloads skipped) | [sync_service.py](../src/docvendor/application/sync_service.py#L105-L110), [state_yaml.py](../src/docvendor/adapters/state_yaml.py#L96-L110) | **❌ Reverted** (libyaml) | Low / — |
| **P1-4** | `P1-4c` | Known Limitations note for Confluence attachment-only updates | [confluence/api_client.py](../src/docvendor/adapters/sources/confluence/api_client.py#L104-L109), [README.md](../README.md#L447-L456) | **✅ Done** | Medium / Trivial |
| **P1-5** | `P1-2` | Optional `outputs.title` / `outputs.description` (total-size line left out) | [index_writer.py](../src/docvendor/adapters/index_writer.py#L231-L277), [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L59-L84) | **✅ Done** | Med-Low / Very Low |
| **P1-6** | `P1-4d` | `git diff` hint in `DRIFTED` message (`--dry-run` note dropped: the summary already says nothing was written) | [change_detection.py](../src/docvendor/domain/change_detection.py#L57), [bootstrap.py](../src/docvendor/bootstrap.py#L349-L355) | **✅ Done** | Low-Med / Trivial |
| **P1-7** | `P1-4e` | README guide: point `AGENTS.md` / `CLAUDE.md` / Copilot at `llms.txt`, optional `mcpdoc` | [README.md](../README.md#L273-L292) | **✅ Done** | Medium / Trivial |

### 🟢 P2 — Quick Wins, Owner Decisions & Deferrals
| ID | Was | Item | Evidence / Location | Verdict | Impact / Effort |
| --- | --- | --- | --- | --- | --- |
| **P2-1** | `P0-3` | Swap `target_assets` before writing the `.md`, with rollback | [filesystem.py](../src/docvendor/adapters/filesystem.py#L126-L139) | **⏳ Optional** | Low / Very Low |
| **P2-2** | `P1-4b` | Short-link (`/x/...`) error hint | [confluence/url_parser.py](../src/docvendor/adapters/sources/confluence/url_parser.py#L41-L56) | **✅ Done** | Low-Med / Very Low |
| **P2-3** | `P1-6b` | Data Center `/display/` cross-links (first-run page-id links & reverse gap) | [bootstrap.py](../src/docvendor/bootstrap.py#L294-L329), [processors.py](../src/docvendor/adapters/processors.py#L619-L632), [README.md](../README.md#L455) | **⏳ Defer** (links have the address of the server since 0.1.1) | Medium (DC only) / Medium |
| **P2-4** | `P2-1` | Cache `ssl_cert_file()` per run | [cme_exporter.py](../src/docvendor/adapters/sources/confluence/cme_exporter.py#L236) | **❌ Skip** | Negligible / Very Low |
| **P2-5** | `P0-4` | Add `"confluence_markdown_exporter"` to `INFRASTRUCTURE` | [test_architecture.py](../tests/test_architecture.py#L13-L22), [pyproject.toml](../pyproject.toml#L11) | **✅ Done** | Low / Trivial |
| **P2-6** | `P1-3` | Split `adapters/processors.py` into `adapters/processors/` | [processors.py](../src/docvendor/adapters/processors.py) | **⏳ Defer** (with next change inside it) | Medium / Low |
| **P2-7** | `P2-5`, `P2-6` | Coupling watchpoints (`bootstrap.py` wiring, `CrossLinkProcessor` URL parsers) | [bootstrap.py](../src/docvendor/bootstrap.py#L190-L207) | **⏳ Defer Until Triggered** | — |
| **P2-8** | `P1-1` | Non-breaking `docvendor --init` & missing-manifest hint | [cli.py](../src/docvendor/cli.py#L179), [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L208-L212) | **✅ Done** (as `docvendor init`) | Medium / Low |
| **P2-9** | `P2-4b` | Optional `--doctor --online` probe | [bootstrap.py](../src/docvendor/bootstrap.py#L159-L163) | **⏳ Defer** | Low-Med / Medium |
| **P2-10** | `P1-5` | Remote `collections:` for `source: azure_devops` Git folder globs | [manifest_yaml.py](../src/docvendor/adapters/manifest_yaml.py#L87-L102), [azure_devops/api_client.py](../src/docvendor/adapters/sources/azure_devops/api_client.py) | **⏳ Defer** (>25–30 remote URLs) | High when needed / Medium |
| **P2-11** | `P2-2` | Azure DevOps relative binary images & `[Image omitted: ...]` (`F-03`) | [azure_devops/source.py](../src/docvendor/adapters/sources/azure_devops/source.py#L65-L80) | **✅ Done** | Medium / Medium |
| **P2-12** | `P2-3` | Additional sources (`AZURE_DEVOPS_WIKI`, `GITHUB`), Confluence descendant `collections:`, `CollectionExpander` protocol | [bootstrap.py](../src/docvendor/bootstrap.py#L62-L66) | **⏳ Defer** | High when needed / Medium |

---

## 6. Recommended Execution Options

| Option | Scope | Pros | Trade-Offs |
| --- | --- | --- | --- |
| **Option A — Low-Risk Quick Wins (✅ Implemented 2026-12-15)** | `P1-3` (libyaml, reverted 2026-12-17 after review), `P1-4` (attachment note), `P1-5` (`outputs.title` / `description`), `P1-6` (`DRIFTED` wording), `P1-7` (agent integration guide), `P2-2` (tiny-link hint), `P2-5` (architecture guard) | About 60 LOC plus tests, mostly docs; no structural change or new behavior on existing manifests. | Leaves the link-parsing gaps for local / Azure DevOps Markdown. |
| **Option B — Option A + Link Parsing (✅ Implemented 2026-12-15)** | Option A + `P1-1` (angle-bracket destinations) + `P1-2` (nested brackets) | Correct handling of `<...>` paths and bracketed labels across `CrossLinkProcessor`, `LocalSource`, and `index_writer`. | About 50–70 more LOC on shared regexes used by several consumers; needs broad tests. |
| **Option C — Owner Decisions** | `P2-8` (`--init`), `P2-3` (only if Data Center pages are synced), the throttled flush in `P1-3` (only for 500+ document vaults), `P2-6` (with the next `processors.py` change) | Each addresses a specific future need. | Reverses earlier deferrals or adds code before there is a concrete need. |

**Recommendation:** **Options A and B** are implemented. Take **Option C** items only when their trigger appears.
