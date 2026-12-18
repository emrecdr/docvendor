# docvendor — Detailed Implementation Plan

> **Audience:** an engineer or LLM that will implement the tool step by step without asking questions.
> **Source spec:** [gemini-code-1796981350689.md](./gemini-code-1796981350689.md) (call it "the spec").
> **Rule for the implementer:** do the phases in order. After every phase run the **phase gate** commands. Don't move on until they pass. If something in section 13 ("Stop and ask if…") happens, stop and report back instead of guessing.
> **Status:** Initial v1 implementation (Phases 0–8), the Azure DevOps Git and local Markdown (`source: local`) adapters, Waves 1–5 of [IMPROVEMENTS_AND_HARDENING.md](./IMPROVEMENTS_AND_HARDENING.md), architecture/cleanup refactorings, and the follow-ups in [ARCHITECTURE_AND_PRODUCT_AUDIT.md](./ARCHITECTURE_AND_PRODUCT_AUDIT.md) are **implemented and verified**. This plan is kept as the original build record and is not updated as the code changes: see [README.md](../README.md) for current CLI/manifest usage, [IMPROVEMENTS_AND_HARDENING.md](./IMPROVEMENTS_AND_HARDENING.md) for completed waves and deferred items, and [ARCHITECTURE_AND_PRODUCT_AUDIT.md](./ARCHITECTURE_AND_PRODUCT_AUDIT.md) for the latest validated backlog.

---

## 0. Ground rules (read first)

| Topic | Rule |
|---|---|
| Python | **3.13** exactly (`.python-version` = `3.13`, `requires-python = ">=3.13"`). |
| Package/project manager | **uv** only. Never call `pip` directly. Run everything with `uv run …`. |
| Lint + format | **ruff** (`uv run ruff format .` and `uv run ruff check .`). |
| Type checking | **pyrefly** (`uv run pyrefly check`). Zero errors is required. |
| Tests | **pytest** (+ `pytest-cov`, `respx`). |
| Dependency freshness | Use the newest versions, but with a 3-day cooldown: `[tool.uv] exclude-newer = "P3D"` in `pyproject.toml`. **Never** pin versions by hand; let `uv add` choose. |
| Style | Clarity over cleverness. Small functions, explicit names, type hints everywhere, no magic, no metaprogramming, no global mutable state. |
| Architecture | Domain → Application → Adapters → Composition root/CLI (details in section 3). Inner layers never import outer layers (an automated test enforces this). |
| Secrets | Never log, print or write secrets except into the temporary `cme` config file (mode `0600`, deleted after the run). |
| Output Audience | Generated `.md` files are primarily consumed by **AI/LLM agents**. Keep Markdown clean, semantic, token-efficient, and free of avoidable HTML/UI chrome or base64 blobs. |

Versions that `uv` resolved on 2026-12-11 with `exclude-newer = "P3D"` (for reference only; whatever `uv` resolves on your day is correct):

| Package | Version | Group |
|---|---|---|
| confluence-markdown-exporter (`cme`) | 5.9.0 | runtime |
| httpx | 0.29.0 | runtime |
| pydantic | 2.14.4 | runtime |
| pydantic-settings | 2.16.4 | runtime |
| pyyaml | 6.0.4 | runtime |
| typer | 0.29.3 | runtime |
| ruff | 0.17.6 | dev |
| pyrefly | 1.5.2 | dev |
| pytest | 9.2.0 | dev |
| pytest-cov | 7.1.0 | dev |
| respx | 0.23.1 | dev |
| types-pyyaml | 6.0.12.20261206 | dev |
| uv (tool itself) | 0.13.13 | — |

---

## 1. Analysis of the spec

### 1.1 What is good and kept as-is
- Batch CLI, no daemon, no database, Confluence stays the single source of truth.
- A cheap metadata check (the "heartbeat") before any expensive export.
- `cme` runs as a subprocess against a temporary staging directory.
- Atomic file writes and saving state after every page, so an interrupted run keeps its progress.
- Exit codes `0` (ok), `1` (some pages failed), `2` (configuration error).
- CLI options `--sources`, `--metadata`, `--dry-run`, `--force`, `--prune-metadata`, `--verbose`.
- Retry policy: 10 s timeout, up to 3 retries with exponential backoff on 429/5xx, `Retry-After` respected, no retry on 401/403/404.

### 1.2 Problems found in the spec and the decisions taken

| # | Problem in the spec | Decision |
|---|---|---|
| D1 | The YAML examples contain Markdown-mangled URLs (`"[https://…](https://…)"`). | Manifest URLs must be plain URLs. Validation rejects values starting with `[` and gives a hint ("looks like a Markdown link"). |
| D2 | Spec says Python 3.11+. | Python 3.13 (user requirement). Use 3.12/3.13 features where they make code clearer (`type X = …` aliases, `StrEnum`, `Self`, `match` is optional). |
| D3 | `/display/SPACE/Title` URLs contain **no page id**, yet the spec says "extract page_id". | Data Center: resolve via `GET /rest/api/content?spaceKey=…&title=…&expand=version`. Cloud: `/display/` URLs are rejected at start-up with a clear message ("use the /pages/<id>/ URL"). |
| D4 | Moving attachments and rewriting image links is error-prone (spec 2.2 step 3). | **No link rewriting.** We set `cme` path templates through `CME_EXPORT__*` environment variables so the staging layout already matches the final layout: page → `<staging>/<page_id>.md`, attachments → `<staging>/<attachments_dir>/<page_id>/<file>`, links relative. Moving `<page_id>.md` to `<dest_dir>/<name>.md` and the folder to `<dest_dir>/<attachments_dir>/<page_id>/` keeps every link valid. |
| D5 | The skip rule doesn't check whether the **destination changed**, which contradicts spec section 5. | Skip requires `stored destination == configured destination` as well. |
| D6 | Comparing `last_modified` as **strings** breaks when the format differs (`.000Z` vs `+01:00`). | Parse to timezone-aware datetimes, normalize to UTC, compare datetimes. |
| D7 | `cme` may exit with code 0 even when a page failed. | After `cme` runs, the expected `<page_id>.md` must exist; otherwise the page is `FAILED`. |
| D8 | `cme` has its own change detection, stale cleanup and Jira enrichment (Jira enrichment fails without Jira credentials). | Force `CME_EXPORT__SKIP_UNCHANGED=false`, `CME_EXPORT__CLEANUP_STALE=false`, `CME_EXPORT__ENABLE_JIRA_ENRICHMENT=false`. Run with `stdin=DEVNULL` so `cme` never opens its interactive config menu. |
| D9 | Writing `last_run_at` on every run makes the committed `metadata.yaml` change on every CI run (git noise). | `metadata.yaml` is written **only when something changed** (a page exported or entries pruned). `last_run_at` = time of the last run that changed state. |
| D10 | Secrets could leak through pydantic error messages (they include input values). | Settings/manifest errors are formatted with `exc.errors(include_input=False)`. |
| D11 | Page URLs on a different host than `CONFLUENCE_BASE_URL` would send credentials to the wrong place or fail confusingly. | Start-up validation: every Confluence URL host must equal the base URL host (else exit 2). |
| D12 | "Relative to the repository root" is ambiguous. | Destinations are relative to **the directory that contains the manifest file** (works no matter which directory you run from). |
| D13 | CREATED vs UPDATED isn't defined precisely. | `CREATED` = the destination file did not exist before the export; `UPDATED` = it existed. In dry-run the same status is shown with message `would export: <reason>`. |
| D14 | Corrupt `metadata.yaml` behaviour isn't defined. | Abort with exit 2 and never overwrite it. |
| D15 | **New requirement:** more document sources later (for example Azure DevOps repos). | The core is source-agnostic. Each source is one adapter implementing the `DocumentSource` port and is registered in one dictionary. The manifest has an optional `source` field (default `confluence`). Metadata fields are generic (`document_id`, `revision`). There's an optional processing step (`DocumentProcessor` port) between gathering and saving. See section 11. |
| D16 | `CONFLUENCE_BASE_URL` for Cloud may be given with or without `/wiki`. | For Cloud, a trailing `/wiki` is stripped; the client adds `/wiki/api/v2/...` itself. |
| D17 | Typer vs argparse. | Typer (already a dependency of `cme`, so it adds no weight). |

### 1.3 Deliberate deviations from the original spec
1. **Generic keys** (adopted for multi-source readiness):
   - `sources.yaml`: top-level list `pages:` → `documents:`; each entry gets an optional `source:` (default `confluence`).
   - `metadata.yaml`: `pages:` → `documents:`; `page_id` → `document_id`; `version_number` (int) → `revision` (string, e.g. `"14"`); new fields `source` and `title`.
2. **Name:** `docvendor` (package and CLI command), a source-neutral name instead of the spec's Confluence-only working name.

### 1.4 Known limitations (v1, document them in the README)
- Links **between** Confluence pages are generated by `cme` relative to its own layout and may not resolve in the repository.
- When a destination changes, the old file is left in place (a warning is logged). The tool never deletes user files.
- A page deleted in Confluence is reported as `FAILED` (404); its local file stays.
- Pages are processed sequentially (simple, predictable, gentle on the API).

---

## 2. Final file formats

### 2.1 `sources.yaml` (team-maintained, committed)
```yaml
version: 1
defaults:
  attachments_dir: "assets"        # relative to each destination file's directory
documents:
  - url: "https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview"
    destination: "docs/architecture/overview.md"
  - source: confluence             # optional, default "confluence"
    url: "https://company.atlassian.net/wiki/spaces/ENG/pages/987654321/Deployment+Runbook"
    destination: "docs/operations/deployment-runbook.md"
```
Validation rules (all → exit 2):
- `version` must be `1`. Unknown keys anywhere are errors (`extra="forbid"`).
- `documents` must contain at least one entry.
- `url`: absolute `http`/`https` URL; unique across entries.
- `destination`: relative POSIX path, no `..`, not absolute, no backslashes, ends with `.md`; unique across entries (compared case-insensitively, so macOS doesn't collide).
- `attachments_dir`: relative path, no `..`, must not contain `{` or `}`.
- `source`: one of the `SourceKind` values (today only `confluence`).
- Source-specific checks (Confluence URL format, host == base URL host, no `/display/` on Cloud) run at start-up through `DocumentSource.validate`.

### 2.2 `metadata.yaml` (tool-managed, committed or cached in CI)
```yaml
version: 1
last_run_at: '2026-12-11T10:30:02Z'
documents:
  https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview:
    source: confluence
    document_id: '123456789'
    title: Architecture Overview
    destination: docs/architecture/overview.md
    revision: '14'
    last_modified: '2026-12-10T14:22:11Z'
    last_synced_at: '2026-12-11T10:30:02Z'
```
- Missing file, or an empty file → empty state.
- Keys sorted by URL (stable git diffs). All datetimes are UTC, ISO-8601.

### 2.3 Environment variables (Confluence source)

| Variable | Required | Description |
|---|---|---|
| `CONFLUENCE_BASE_URL` | yes | e.g. `https://company.atlassian.net` (Cloud) or `https://confluence.company.com[/context]` (DC) |
| `CONFLUENCE_AUTH_TYPE` | yes | `cloud` (Basic: email + API token) or `datacenter` (Bearer PAT) |
| `CONFLUENCE_USERNAME` | cloud | Atlassian account email |
| `CONFLUENCE_API_TOKEN` | cloud | Atlassian API token |
| `CONFLUENCE_PAT` | datacenter | Personal Access Token |
| `CME_CONFIG_PATH` | no | Use an existing `cme` `app_data.json` instead of generating a temporary one |

A local `.env` file in the working directory is also read (never commit it).

### 2.4 Exit codes

| Code | Meaning |
|---|---|
| 0 | All documents were created, updated or skipped |
| 1 | At least one document failed |
| 2 | Configuration error (manifest, environment, metadata file, `cme` missing) |
| 130 | Interrupted with Ctrl+C (completed documents are kept) |

---

## 3. Architecture

### 3.1 Layers (Onion / Hexagonal / Clean / DDD, kept small)

```mermaid
flowchart TD
    CLI["cli.py (presentation)"] --> BOOT["bootstrap.py (composition root)"]
    BOOT --> ADP["adapters (YAML, filesystem, Confluence: httpx + cme)"]
    BOOT --> APP["application (SyncService use case + ports)"]
    ADP --> APP
    ADP --> DOM["domain (models, change detection, errors)"]
    APP --> DOM
```

| Layer | Package | Contains | May import |
|---|---|---|---|
| Domain | `docvendor.domain` | Entities/value objects (frozen dataclasses), pure rules (`decide`), error types | stdlib only |
| Application | `docvendor.application` | Ports (`typing.Protocol`), `SyncService` use case | domain + stdlib |
| Adapters | `docvendor.adapters` | YAML files, filesystem, Confluence API (httpx), `cme` subprocess, env settings (pydantic) | domain, application, 3rd-party |
| Composition root | `docvendor.bootstrap` | Builds adapters, registers sources, wires the service | everything |
| Presentation | `docvendor.cli` | Typer command, logging setup, summary table, exit codes | bootstrap, domain |

Patterns used, and why:
- **Ports & Adapters:** `DocumentSource`, `DocumentWriter`, `StateRepository`, `DocumentProcessor` are Protocols; tests swap them for fakes.
- **Repository:** `StateRepository` hides YAML from the use case.
- **Registry + factory functions:** `SOURCE_FACTORIES` maps `SourceKind` to a factory. Adding a source means adding one entry.
- **DTO vs domain model:** pydantic models live only in adapters (they parse files, env and HTTP JSON) and are mapped to plain domain dataclasses.
- Deliberately **not** used: DI containers, plugin entry points, abstract base class hierarchies, async, event buses (YAGNI).

### 3.2 Pipeline per document (inside `SyncService`)

```mermaid
flowchart LR
    A["fetch_remote (heartbeat)"] --> B{"decide()"}
    B -- SKIP --> S["SKIPPED"]
    B -- EXPORT --> C["source.export to staging"]
    C --> D["processors (optional)"]
    D --> E["writer.install (atomic)"]
    E --> F["state.upsert + save"]
```
Gather → Process → Save → Record. Any `RemoteDocumentError` or `ExportError` → that document is `FAILED`, its previous metadata is kept, and the loop continues.

### 3.3 Final project tree (project root = `<repo-root>`)
```text
docvendor/
├── .env.example
├── .gitignore
├── .python-version
├── README.md
├── pyproject.toml
├── uv.lock
├── sources.example.yaml
├── docs/
│   ├── gemini-code-1796981350689.md      # original spec (unchanged)
│   └── IMPLEMENTATION_PLAN.md            # this file
├── src/docvendor/
│   ├── __init__.py
│   ├── __main__.py
│   ├── py.typed
│   ├── cli.py
│   ├── bootstrap.py
│   ├── domain/
│   │   ├── __init__.py
│   │   ├── errors.py
│   │   ├── models.py
│   │   └── change_detection.py
│   ├── application/
│   │   ├── __init__.py
│   │   ├── ports.py
│   │   └── sync_service.py
│   └── adapters/
│       ├── __init__.py
│       ├── validation.py
│       ├── filesystem.py
│       ├── manifest_yaml.py
│       ├── state_yaml.py
│       └── sources/
│           ├── __init__.py
│           └── confluence/
│               ├── __init__.py
│               ├── settings.py
│               ├── url_parser.py
│               ├── api_client.py
│               ├── cme_exporter.py
│               └── source.py
└── tests/
    ├── __init__.py
    ├── fakes.py
    ├── test_architecture.py
    ├── test_cli.py
    ├── domain/
    │   ├── __init__.py
    │   ├── test_models.py
    │   └── test_change_detection.py
    ├── application/
    │   ├── __init__.py
    │   └── test_sync_service.py
    └── adapters/
        ├── __init__.py
        ├── test_filesystem.py
        ├── test_manifest_yaml.py
        ├── test_state_yaml.py
        └── confluence/
            ├── __init__.py
            ├── fake_cme.py
            ├── test_settings.py
            ├── test_url_parser.py
            ├── test_api_client.py
            ├── test_cme_exporter.py
            └── test_source.py
```
Every `__init__.py` holds only a one-line module docstring. Test directories need `__init__.py` so that `from tests.fakes import …` works.

---

## 4. Phase 0 — Project scaffold

### Step 0.1 — Check tools
```bash
cd /path/to/docvendor
uv --version          # must be 0.13.x or newer (supports exclude-newer = "P3D")
uv python install 3.13
```

### Step 0.2 — Create the project
```bash
uv init --lib --name docvendor --python 3.13 .
```
This creates `pyproject.toml`, `.python-version` (`3.13`), `README.md`, `src/docvendor/__init__.py`, `src/docvendor/py.typed` and possibly `.gitignore`/a git repo. Check that `.python-version` contains `3.13`.

### Step 0.3 — Add the cooldown rule BEFORE adding dependencies
Append to `pyproject.toml`:
```toml
[tool.uv]
exclude-newer = "P3D"
required-version = ">=0.13"
```

### Step 0.4 — Add dependencies (let uv choose versions)
```bash
uv add confluence-markdown-exporter httpx pydantic pydantic-settings pyyaml typer
uv add --dev ruff pyrefly pytest pytest-cov respx types-pyyaml
```

### Step 0.5 — Finish `pyproject.toml`
Keep the `[project] dependencies` and `[dependency-groups] dev` lists exactly as `uv add` wrote them. Set/add the remaining sections so the file looks like this (version numbers in the lists are whatever uv wrote):
```toml
[project]
name = "docvendor"
version = "0.1.0"
description = "Sync documentation from Confluence (and future sources) into local Markdown files."
readme = "README.md"
requires-python = ">=3.13"
dependencies = [
    # as written by `uv add` — do not edit by hand
]

[project.scripts]
docvendor = "docvendor.cli:app"

[build-system]
requires = ["uv_build>=0.13.13,<0.14.0"]   # keep what uv init generated
build-backend = "uv_build"

[dependency-groups]
dev = [
    # as written by `uv add --dev` — do not edit by hand
]

[tool.uv]
exclude-newer = "P3D"
required-version = ">=0.13"

[tool.ruff]
line-length = 100
src = ["src", "tests"]

[tool.ruff.lint]
select = [
    "E", "W", "F", "I", "N", "UP", "B", "A", "C4", "DTZ", "T20", "PT",
    "RET", "SIM", "ARG", "PTH", "S", "ANN", "RUF", "PL",
]
ignore = ["PLR0913", "PLR2004"]

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["S101", "S105", "S106", "S603", "ARG", "PLR2004", "ANN401"]

[tool.ruff.format]
docstring-code-format = true

[tool.pyrefly]
project-includes = ["src", "tests"]
search-path = ["src", "."]
python-version = "3.13"

[tool.pytest.ini_options]
minversion = "9.0"
testpaths = ["tests"]
addopts = ["-ra", "--strict-markers", "--strict-config"]

[tool.coverage.run]
branch = true
source = ["docvendor"]
```
Then run `uv sync` and `uv lock --check`.

### Step 0.6 — Create the folder skeleton
Create every directory and `__init__.py` from the tree in 3.3 (each `__init__.py` contains just a docstring such as `"""Domain layer: pure business models and rules."""`). Replace the generated `src/docvendor/__init__.py` content (uv puts a `hello()` function there) with:
```python
"""docvendor: sync documentation sources into local Markdown files."""
```
(Do **not** create `src/docvendor/__main__.py` yet — it imports `cli.py`, so it is created in Phase 5 alongside `cli.py` to keep `pyrefly check` at 0 errors in every phase.)

### Phase 0 gate
```bash
uv run python --version                       # Python 3.13.x
uv run python -c "import httpx, pydantic, pydantic_settings, yaml, typer; print('ok')"
uv run cme version                            # prints confluence-markdown-exporter <version>
uv run ruff --version && uv run pyrefly --version && uv run pytest --version
```

---

## 5. Phase 1 — Domain layer (pure, stdlib only)

### 5.1 `src/docvendor/domain/errors.py`
```python
"""Error types shared by all layers. Each error carries a human-readable message."""


class SyncError(Exception):
    """Base class for all expected (handled) errors of this application."""


class ConfigurationError(SyncError):
    """Invalid user input: manifest, environment, metadata file or missing tool. Exit code 2."""


class RemoteDocumentError(SyncError):
    """A document could not be checked at its source (not found, auth, network...)."""


class ExportError(SyncError):
    """A document could not be exported, processed or written locally."""
```

### 5.2 `src/docvendor/domain/models.py`
```python
"""Domain models. Plain frozen dataclasses: no I/O, no third-party imports."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath


class SourceKind(StrEnum):
    """Where a document comes from. Add a member here when adding a new source."""

    CONFLUENCE = "confluence"


class SyncStatus(StrEnum):
    """Outcome of syncing one document."""

    CREATED = "CREATED"
    UPDATED = "UPDATED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class DocumentEntry:
    """One manifest entry: fetch `url` from `source` and save it at `destination`."""

    source: SourceKind
    url: str
    destination: PurePosixPath  # relative to the manifest directory, ends with ".md"


@dataclass(frozen=True, slots=True)
class Manifest:
    """The validated content of sources.yaml."""

    entries: tuple[DocumentEntry, ...]
    attachments_dir: PurePosixPath

    @property
    def source_kinds(self) -> set[SourceKind]:
        return {entry.source for entry in self.entries}

    @property
    def urls(self) -> set[str]:
        return {entry.url for entry in self.entries}


@dataclass(frozen=True, slots=True)
class RemoteDocument:
    """Lightweight remote metadata used for change detection (no content)."""

    document_id: str
    title: str
    revision: str  # Confluence: version number as text; Git sources: commit/object id
    last_modified: datetime | None  # timezone-aware UTC; None if the source has no timestamp


@dataclass(frozen=True, slots=True)
class StagedDocument:
    """A document exported into a temporary staging directory, ready to be saved."""

    markdown_file: Path
    assets_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class SyncRecord:
    """What we know about a document after its last successful sync."""

    source: SourceKind
    document_id: str
    title: str
    destination: PurePosixPath
    revision: str
    last_modified: datetime | None
    last_synced_at: datetime


@dataclass(slots=True)
class SyncState:
    """All sync records, keyed by manifest URL. Mutated by the sync service."""

    records: dict[str, SyncRecord] = field(default_factory=dict)
    last_run_at: datetime | None = None

    def get(self, url: str) -> SyncRecord | None:
        return self.records.get(url)

    def upsert(self, url: str, record: SyncRecord) -> None:
        self.records[url] = record

    def remove(self, url: str) -> None:
        self.records.pop(url, None)

    def stale_urls(self, configured_urls: Iterable[str]) -> list[str]:
        """URLs that have a record but are no longer in the manifest (sorted)."""
        configured = set(configured_urls)
        return sorted(url for url in self.records if url not in configured)


@dataclass(frozen=True, slots=True)
class DocumentResult:
    """Result line for one document in the final report."""

    url: str
    destination: PurePosixPath
    status: SyncStatus
    message: str = ""


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Result of a whole run."""

    results: tuple[DocumentResult, ...]
    stale_urls: tuple[str, ...] = ()
    pruned: bool = False
    dry_run: bool = False

    @property
    def has_failures(self) -> bool:
        return any(result.status is SyncStatus.FAILED for result in self.results)

    def count(self, status: SyncStatus) -> int:
        return sum(1 for result in self.results if result.status is status)
```
Note: don't give `Manifest.attachments_dir` a default; ruff rule RUF009 forbids function calls in dataclass defaults.

### 5.3 `src/docvendor/domain/change_detection.py`
```python
"""Pure change-detection rule: should a document be exported or skipped?"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from docvendor.domain.models import RemoteDocument, SyncRecord


class Action(StrEnum):
    SKIP = "skip"
    EXPORT = "export"


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    reason: str


def decide(
    *,
    remote: RemoteDocument,
    record: SyncRecord | None,
    destination: PurePosixPath,
    destination_exists: bool,
    force: bool,
) -> Decision:
    """Return EXPORT or SKIP. Rules are checked in this exact order."""
    if force:
        return Decision(Action.EXPORT, "forced (--force)")
    if record is None:
        return Decision(Action.EXPORT, "not synced before")
    if record.destination != destination:
        return Decision(Action.EXPORT, f"destination changed (was {record.destination})")
    if not destination_exists:
        return Decision(Action.EXPORT, "local file missing")
    if record.revision != remote.revision or record.last_modified != remote.last_modified:
        return Decision(
            Action.EXPORT,
            f"changed at source (revision {record.revision} -> {remote.revision})",
        )
    return Decision(Action.SKIP, "unchanged")
```

### 5.4 Tests
`tests/domain/test_change_detection.py`: one test per rule, using `@pytest.mark.parametrize` where it fits. Build a base `RemoteDocument(document_id="1", title="T", revision="5", last_modified=datetime(2026, 12, 10, 14, 0, tzinfo=UTC))` and a matching `SyncRecord` with `destination=PurePosixPath("docs/a.md")`.

| Case | Inputs | Expected action / reason contains |
|---|---|---|
| force wins | everything unchanged, `force=True` | EXPORT, "forced" |
| first sync | `record=None` | EXPORT, "not synced before" |
| destination changed | record destination `docs/old.md` | EXPORT, "destination changed" |
| file missing | `destination_exists=False` | EXPORT, "local file missing" |
| revision changed | remote revision `"6"` | EXPORT, "5 -> 6" |
| timestamp changed only | same revision, `last_modified` +1 min | EXPORT, "changed at source" |
| unchanged | all equal, file exists | SKIP, "unchanged" |
| same instant, other timezone | remote `last_modified` is the same moment in `+01:00` | SKIP |

`tests/domain/test_models.py`: `SyncState.upsert/get/remove`, `stale_urls` (sorted, ignores configured ones), `SyncReport.has_failures` and `count`, `Manifest.source_kinds/urls`.

### Phase 1 gate
```bash
uv run ruff format . && uv run ruff check . && uv run pyrefly check && uv run pytest tests/domain -q
```

---

## 6. Phase 2 — Application layer (ports + use case)

### 6.1 `src/docvendor/application/ports.py`
```python
"""Ports: interfaces the application needs. Adapters implement them."""

from contextlib import AbstractContextManager
from pathlib import Path, PurePosixPath
from typing import Protocol

from docvendor.domain.models import (
    DocumentEntry,
    RemoteDocument,
    StagedDocument,
    SyncState,
)


class DocumentSource(Protocol):
    """A place documents are gathered from (Confluence today, Azure DevOps later)."""

    def validate(self, entry: DocumentEntry) -> None:
        """Raise ConfigurationError if this source cannot handle `entry`."""
        ...

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        """Cheap metadata lookup (no content). Raise RemoteDocumentError on failure."""
        ...

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        """Write Markdown (and assets) into `staging_dir`. Raise ExportError on failure.

        Contract: assets go under `staging_dir / assets_prefix`, and asset links inside the
        Markdown are relative links starting with `assets_prefix`.
        """
        ...


class DocumentProcessor(Protocol):
    """Optional step that changes a staged document before it is saved (none in v1)."""

    def process(self, staged: StagedDocument, entry: DocumentEntry, remote: RemoteDocument) -> None:
        """Modify files in the staging directory in place. Raise ExportError on failure."""
        ...


class DocumentWriter(Protocol):
    """Saves documents into the local output tree."""

    def exists(self, destination: PurePosixPath) -> bool:
        """True if the destination file already exists."""
        ...

    def staging(self) -> AbstractContextManager[Path]:
        """Context manager giving a fresh temporary directory, removed afterwards."""
        ...

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        """Move the staged document to its final place. Raise ExportError on failure."""
        ...


class StateRepository(Protocol):
    """Loads and saves the sync state (metadata.yaml)."""

    def load(self) -> SyncState:
        """Raise ConfigurationError if the stored state is unreadable."""
        ...

    def save(self, state: SyncState) -> None:
        """Persist the state atomically."""
        ...
```

### 6.2 `src/docvendor/application/sync_service.py`
```python
"""Use case: sync every manifest entry (gather -> detect -> export -> process -> save)."""

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath

from docvendor.application.ports import (
    DocumentProcessor,
    DocumentSource,
    DocumentWriter,
    StateRepository,
)
from docvendor.domain.change_detection import Action, decide
from docvendor.domain.errors import ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    DocumentResult,
    Manifest,
    SourceKind,
    SyncRecord,
    SyncReport,
    SyncState,
    SyncStatus,
)

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    """Current UTC time without microseconds (keeps metadata.yaml readable)."""
    return datetime.now(UTC).replace(microsecond=0)


class SyncService:
    """Orchestrates one sync run. Knows nothing about YAML, HTTP or cme."""

    def __init__(
        self,
        *,
        sources: Mapping[SourceKind, DocumentSource],
        writer: DocumentWriter,
        state_repository: StateRepository,
        processors: Sequence[DocumentProcessor] = (),
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sources = sources
        self._writer = writer
        self._state_repository = state_repository
        self._processors = processors
        self._clock = clock

    def run(
        self,
        manifest: Manifest,
        *,
        force: bool = False,
        dry_run: bool = False,
        prune: bool = False,
    ) -> SyncReport:
        state = self._state_repository.load()
        results = tuple(
            self._sync_entry(entry, state, manifest.attachments_dir, force=force, dry_run=dry_run)
            for entry in manifest.entries
        )

        stale = state.stale_urls(manifest.urls)
        for url in stale:
            logger.warning("Metadata entry %s is no longer in the manifest", url)

        pruned = False
        if prune and stale and not dry_run:
            for url in stale:
                state.remove(url)
            state.last_run_at = self._clock()
            self._state_repository.save(state)
            pruned = True

        return SyncReport(results=results, stale_urls=tuple(stale), pruned=pruned, dry_run=dry_run)

    def _sync_entry(
        self,
        entry: DocumentEntry,
        state: SyncState,
        attachments_dir: PurePosixPath,
        *,
        force: bool,
        dry_run: bool,
    ) -> DocumentResult:
        source = self._sources[entry.source]
        try:
            remote = source.fetch_remote(entry)
        except RemoteDocumentError as exc:
            logger.error("Cannot check %s: %s", entry.url, exc)
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc))

        record = state.get(entry.url)
        existed = self._writer.exists(entry.destination)
        decision = decide(
            remote=remote,
            record=record,
            destination=entry.destination,
            destination_exists=existed,
            force=force,
        )
        if decision.action is Action.SKIP:
            return DocumentResult(entry.url, entry.destination, SyncStatus.SKIPPED, decision.reason)

        status = SyncStatus.UPDATED if existed else SyncStatus.CREATED
        if record is not None and record.destination != entry.destination:
            logger.warning(
                "Destination of %s changed; old file %s was left in place",
                entry.url,
                record.destination,
            )
        if dry_run:
            return DocumentResult(
                entry.url, entry.destination, status, f"would export: {decision.reason}"
            )

        assets_prefix = attachments_dir / remote.document_id
        try:
            with self._writer.staging() as staging_dir:
                staged = source.export(entry, remote, staging_dir, assets_prefix)
                for processor in self._processors:
                    processor.process(staged, entry, remote)
                self._writer.install(
                    staged, entry.destination, entry.destination.parent / assets_prefix
                )
        except ExportError as exc:
            logger.error("Cannot export %s: %s", entry.url, exc)
            return DocumentResult(entry.url, entry.destination, SyncStatus.FAILED, str(exc))

        now = self._clock()
        state.upsert(
            entry.url,
            SyncRecord(
                source=entry.source,
                document_id=remote.document_id,
                title=remote.title,
                destination=entry.destination,
                revision=remote.revision,
                last_modified=remote.last_modified,
                last_synced_at=now,
            ),
        )
        state.last_run_at = now
        self._state_repository.save(state)  # flush after every document
        return DocumentResult(entry.url, entry.destination, status, decision.reason)
```
Rules the code above implements (keep them if you refactor):
- Adapters must translate their own exceptions (httpx, OSError, subprocess) into `RemoteDocumentError`/`ExportError`. The service catches **only** those two, so real bugs aren't hidden.
- State is saved only after a successful export, or after pruning.

### 6.3 `tests/fakes.py` (shared test doubles)
```python
"""Test doubles for the application ports."""

import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from docvendor.domain.errors import ExportError, RemoteDocumentError
from docvendor.domain.models import (
    DocumentEntry,
    RemoteDocument,
    SourceKind,
    StagedDocument,
    SyncRecord,
    SyncState,
)

FIXED_NOW = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)
DEFAULT_MODIFIED = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)


def make_remote(
    document_id: str = "1",
    revision: str = "1",
    last_modified: datetime | None = DEFAULT_MODIFIED,
    title: str = "Page",
) -> RemoteDocument:
    return RemoteDocument(
        document_id=document_id, title=title, revision=revision, last_modified=last_modified
    )


def make_record(remote: RemoteDocument, destination: str = "docs/a.md") -> SyncRecord:
    return SyncRecord(
        source=SourceKind.CONFLUENCE,
        document_id=remote.document_id,
        title=remote.title,
        destination=PurePosixPath(destination),
        revision=remote.revision,
        last_modified=remote.last_modified,
        last_synced_at=FIXED_NOW,
    )


class FakeSource:
    """In-memory DocumentSource. `remotes` maps URL -> RemoteDocument or an error to raise."""

    def __init__(
        self,
        remotes: dict[str, RemoteDocument | RemoteDocumentError],
        export_error: ExportError | None = None,
    ) -> None:
        self.remotes = remotes
        self.export_error = export_error
        self.exported_urls: list[str] = []

    def validate(self, entry: DocumentEntry) -> None:
        return None

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        result = self.remotes[entry.url]
        if isinstance(result, RemoteDocumentError):
            raise result
        return result

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        self.exported_urls.append(entry.url)
        if self.export_error is not None:
            raise self.export_error
        markdown = staging_dir / "page.md"
        markdown.write_text(
            f"# Page {remote.title}\n![img]({assets_prefix.as_posix()}/img.png)\n",
            encoding="utf-8",
        )
        assets = staging_dir / assets_prefix
        assets.mkdir(parents=True)
        (assets / "img.png").write_bytes(b"png")
        return StagedDocument(markdown_file=markdown, assets_dir=assets)


class InMemoryStateRepository:
    """StateRepository that keeps the state in memory and counts saves."""

    def __init__(self, state: SyncState | None = None) -> None:
        self.state = state if state is not None else SyncState()
        self.save_count = 0

    def load(self) -> SyncState:
        return self.state

    def save(self, state: SyncState) -> None:
        self.state = state
        self.save_count += 1


class FakeDocumentWriter:
    """DocumentWriter backed by a test directory (`tmp_path`), independent of adapters."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def exists(self, destination: PurePosixPath) -> bool:
        return (self._root / destination).is_file()

    @contextmanager
    def staging(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        target_assets = self._root / assets_destination
        if target_assets.exists():
            shutil.rmtree(target_assets)
        if staged.assets_dir is not None and staged.assets_dir.is_dir():
            shutil.copytree(staged.assets_dir, target_assets)
        target = self._root / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(staged.markdown_file.read_bytes())
```

### 6.4 `tests/application/test_sync_service.py`
Uses `FakeDocumentWriter(tmp_path)` from `tests/fakes.py` so Phase 2 is self-contained and has no dependency on Phase 3 adapters. Helpers and first test:
```python
from pathlib import Path, PurePosixPath

from docvendor.application.sync_service import SyncService
from docvendor.domain.models import DocumentEntry, Manifest, SourceKind, SyncStatus
from tests.fakes import (
    FIXED_NOW,
    FakeDocumentWriter,
    FakeSource,
    InMemoryStateRepository,
    make_remote,
)

URL_A = "https://company.atlassian.net/wiki/spaces/ENG/pages/1/A"
URL_B = "https://company.atlassian.net/wiki/spaces/ENG/pages/2/B"


def make_manifest(*entries: tuple[str, str]) -> Manifest:
    return Manifest(
        entries=tuple(
            DocumentEntry(SourceKind.CONFLUENCE, url, PurePosixPath(dest)) for url, dest in entries
        ),
        attachments_dir=PurePosixPath("assets"),
    )


def make_service(tmp_path: Path, source: FakeSource, repo: InMemoryStateRepository) -> SyncService:
    return SyncService(
        sources={SourceKind.CONFLUENCE: source},
        writer=FakeDocumentWriter(tmp_path),
        state_repository=repo,
        clock=lambda: FIXED_NOW,
    )


def test_first_run_exports_and_records(tmp_path: Path) -> None:
    source = FakeSource({URL_A: make_remote(document_id="1", revision="3")})
    repo = InMemoryStateRepository()

    report = make_service(tmp_path, source, repo).run(make_manifest((URL_A, "docs/a.md")))

    assert [r.status for r in report.results] == [SyncStatus.CREATED]
    assert (tmp_path / "docs/a.md").is_file()
    assert (tmp_path / "docs/assets/1/img.png").is_file()
    assert repo.state.records[URL_A].revision == "3"
    assert repo.state.records[URL_A].last_synced_at == FIXED_NOW
    assert repo.save_count == 1
```
Write one test for each remaining row:

| Test name | Setup | Assertions |
|---|---|---|
| `test_unchanged_document_is_skipped` | state has `make_record(remote)`, file `docs/a.md` exists | SKIPPED, `source.exported_urls == []`, `save_count == 0` |
| `test_new_revision_is_updated` | record revision "1", remote "2", file exists | UPDATED, record revision "2", exported once |
| `test_timestamp_change_only_is_updated` | same revision, different `last_modified` | UPDATED |
| `test_missing_local_file_is_recreated` | record matches, file absent | CREATED, file exists |
| `test_destination_change_exports_to_new_path` | record destination `docs/old.md` (file exists), entry `docs/a.md` | CREATED, new file exists, old file still exists, record destination updated |
| `test_force_reexports_unchanged` | unchanged + `force=True` | UPDATED |
| `test_dry_run_writes_nothing` | two entries (one new, one unchanged) + `dry_run=True` | statuses CREATED + SKIPPED, message starts with `"would export"`, no new files, `save_count == 0`, `exported_urls == []` |
| `test_remote_error_marks_failed_and_continues` | URL_A raises `RemoteDocumentError("HTTP 404: page not found")`, URL_B ok; state has an old record for URL_A | A FAILED with "404" in message, B CREATED, old record for A unchanged, `report.has_failures` |
| `test_export_error_keeps_old_file_and_record` | file exists with "old", record revision "1", remote "2", `export_error=ExportError("boom")` | FAILED, file still "old", record revision still "1" |
| `test_stale_entries_reported_not_pruned_by_default` | state has record for URL_B; manifest only URL_A | `report.stale_urls == (URL_B,)`, record still present, `report.pruned is False` |
| `test_prune_removes_stale_entries` | same + `prune=True` | record removed, `report.pruned is True`, saved |
| `test_prune_ignored_in_dry_run` | same + `prune=True, dry_run=True` | record kept, `save_count == 0` |
| `test_processors_run_before_install` | a small local `AppendProcessor` class appending `"\nprocessed\n"` to `staged.markdown_file` | installed file ends with "processed" |
| `test_reexport_replaces_old_assets` | create `docs/assets/1/old.png`, force export | `old.png` gone, `img.png` present |

### Phase 2 gate
```bash
uv run ruff format . && uv run ruff check . && uv run pyrefly check && uv run pytest tests/domain tests/application -q
```

---

## 7. Phase 3 — Local adapters (filesystem, manifest, state)

### 7.1 `src/docvendor/adapters/filesystem.py`
```python
"""Local filesystem adapter: atomic writes and installing staged documents."""

import os
import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from docvendor.domain.errors import ExportError
from docvendor.domain.models import StagedDocument

FILE_MODE = 0o644


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` so that readers never see a partially written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.chmod(FILE_MODE)  # mkstemp creates 0600 files
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class LocalDocumentWriter:
    """DocumentWriter that saves documents below `root` (the manifest directory)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def exists(self, destination: PurePosixPath) -> bool:
        return (self._root / destination).is_file()

    @contextmanager
    def staging(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory(prefix="docvendor-") as tmp:
            yield Path(tmp)

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        target_file = self._root / destination
        target_assets = self._root / assets_destination
        try:
            if target_assets.exists():
                shutil.rmtree(target_assets)
            if staged.assets_dir is not None and staged.assets_dir.is_dir():
                shutil.copytree(staged.assets_dir, target_assets)
            atomic_write_bytes(target_file, staged.markdown_file.read_bytes())
        except OSError as exc:
            raise ExportError(f"cannot write {destination}: {exc}") from exc
```
Pitfall: annotate `@contextmanager` functions with `-> Generator[Path]` (pyrefly warns that `Iterator` is deprecated here).

### 7.2 `src/docvendor/adapters/validation.py`
```python
"""Helpers to turn pydantic errors into safe, readable messages (never includes input values)."""

from pydantic import ValidationError


def format_validation_error(exc: ValidationError) -> str:
    lines: list[str] = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {location}: {error['msg']}")
    return "\n".join(lines)
```

### 7.3 `src/docvendor/adapters/manifest_yaml.py`
```python
"""Reads and validates sources.yaml into a domain Manifest."""

from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal, Self
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from docvendor.adapters.validation import format_validation_error
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, Manifest, SourceKind


def _relative_path(value: str) -> PurePosixPath:
    if "\\" in value:
        raise ValueError("use forward slashes '/'")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() in {"", "."}:
        raise ValueError("must be a relative path inside the project (no '..', not absolute)")
    return path


def _ensure_unique(values: list[str], field_name: str) -> None:
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {field_name}: {', '.join(duplicates)}")


class _Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachments_dir: str = "assets"

    @field_validator("attachments_dir")
    @classmethod
    def _check_attachments_dir(cls, value: str) -> str:
        if "{" in value or "}" in value:
            raise ValueError("must not contain '{' or '}'")
        return _relative_path(value.strip()).as_posix()


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    destination: str
    source: SourceKind = SourceKind.CONFLUENCE

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        url = value.strip()
        if url.startswith("["):
            raise ValueError("looks like a Markdown link; use the plain URL")
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("must be an absolute http(s) URL")
        return url

    @field_validator("destination")
    @classmethod
    def _check_destination(cls, value: str) -> str:
        path = _relative_path(value.strip())
        if path.suffix.lower() != ".md":
            raise ValueError("must end with .md")
        return path.as_posix()


class _ManifestFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    defaults: _Defaults = Field(default_factory=_Defaults)
    documents: list[_Entry] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        _ensure_unique([entry.url for entry in self.documents], "url")
        _ensure_unique([entry.destination.lower() for entry in self.documents], "destination")
        return self


def load_manifest(path: Path) -> Manifest:
    """Load sources.yaml. Raise ConfigurationError with a readable message on any problem."""
    if not path.is_file():
        raise ConfigurationError(f"Manifest not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"Cannot read manifest {path}: {exc}") from exc
    try:
        parsed = _ManifestFile.model_validate(raw)
    except ValidationError as exc:
        raise ConfigurationError(
            f"Invalid manifest {path}:\n{format_validation_error(exc)}"
        ) from exc
    return Manifest(
        entries=tuple(
            DocumentEntry(
                source=entry.source, url=entry.url, destination=PurePosixPath(entry.destination)
            )
            for entry in parsed.documents
        ),
        attachments_dir=PurePosixPath(parsed.defaults.attachments_dir),
    )
```

### 7.4 `src/docvendor/adapters/state_yaml.py`
```python
"""Reads and writes metadata.yaml (the sync state)."""

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from docvendor.adapters.filesystem import atomic_write_bytes
from docvendor.adapters.validation import format_validation_error
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SourceKind, SyncRecord, SyncState


class _RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: SourceKind
    document_id: str
    title: str = ""
    destination: str
    revision: str
    last_modified: AwareDatetime | None = None
    last_synced_at: AwareDatetime


class _StateFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    last_run_at: AwareDatetime | None = None
    documents: dict[str, _RecordModel] = Field(default_factory=dict)


def _to_utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _to_domain(model: _RecordModel) -> SyncRecord:
    return SyncRecord(
        source=model.source,
        document_id=model.document_id,
        title=model.title,
        destination=PurePosixPath(model.destination),
        revision=model.revision,
        last_modified=_to_utc(model.last_modified),
        last_synced_at=model.last_synced_at.astimezone(UTC),
    )


def _to_model(record: SyncRecord) -> _RecordModel:
    return _RecordModel(
        source=record.source,
        document_id=record.document_id,
        title=record.title,
        destination=record.destination.as_posix(),
        revision=record.revision,
        last_modified=record.last_modified,
        last_synced_at=record.last_synced_at,
    )


class YamlStateRepository:
    """StateRepository backed by a YAML file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> SyncState:
        if not self._path.exists():
            return SyncState()
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigurationError(f"Cannot read metadata file {self._path}: {exc}") from exc
        if raw is None:
            return SyncState()
        try:
            parsed = _StateFile.model_validate(raw)
        except ValidationError as exc:
            raise ConfigurationError(
                f"Invalid metadata file {self._path}:\n{format_validation_error(exc)}"
            ) from exc
        return SyncState(
            records={url: _to_domain(model) for url, model in parsed.documents.items()},
            last_run_at=_to_utc(parsed.last_run_at),
        )

    def save(self, state: SyncState) -> None:
        model = _StateFile(
            last_run_at=state.last_run_at,
            documents={url: _to_model(state.records[url]) for url in sorted(state.records)},
        )
        text = yaml.safe_dump(
            model.model_dump(mode="json"),
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        atomic_write_bytes(self._path, text.encode("utf-8"))
```
Notes: `model_dump(mode="json")` writes UTC datetimes as `2026-12-10T14:22:11Z`. PyYAML quotes strings that look like numbers or timestamps (`'14'`, `'2026-…Z'`), so their types survive a round trip.

### 7.5 Tests
`tests/adapters/test_filesystem.py`:
- `atomic_write_bytes` creates missing parent directories, overwrites existing content, sets mode `0o644` (`stat.S_IMODE(path.stat().st_mode) == 0o644`), leaves no `*.tmp` files in the directory.
- `LocalDocumentWriter.exists` is True only for files.
- `install` copies the markdown and assets; removes an old assets dir before copying; removes the old assets dir when `assets_dir=None`; raises `ExportError` when the destination path is an existing **directory**.
- `staging()` yields an existing directory that's deleted after the `with` block.

`tests/adapters/test_manifest_yaml.py`: write YAML text into `tmp_path / "sources.yaml"` and call `load_manifest`. Use `pytest.raises(ConfigurationError, match=...)`.

| Case | Expected |
|---|---|
| valid two entries | 2 entries, `source == SourceKind.CONFLUENCE`, destinations are `PurePosixPath`, `attachments_dir == PurePosixPath("assets")` |
| custom `attachments_dir: "_media"` | `PurePosixPath("_media")` |
| missing file | "Manifest not found" |
| invalid YAML (`"documents: [\n"`) | "Cannot read manifest" |
| empty file | "Invalid manifest" |
| `version: 2` | "version" |
| `documents: []` | "documents" |
| duplicate URL | "duplicate url" |
| duplicate destination differing only in case | "duplicate destination" |
| destination `/abs/a.md` / `../a.md` / `docs/a.txt` / `docs\\a.md` | error mentioning destination |
| URL `ftp://x/y`, `not a url` | "http(s)" |
| URL `"[https://a/b](https://a/b)"` | "Markdown link" |
| unknown key `foo: 1` in an entry | "foo" |
| `source: azure_devops` (not yet supported) | "source" |
| `attachments_dir: "../x"` or `"a{b}"` | "attachments_dir" |

`tests/adapters/test_state_yaml.py`:
- missing file → empty `SyncState`; empty file → empty; `"   \n"` → empty.
- round trip: `save` then `load` gives equal records (including a record with `last_modified=None`, and one with microseconds `123000`).
- saved YAML: `yaml.safe_load(text)["documents"][url]["revision"] == "14"` (string), keys sorted.
- a datetime stored in `+01:00` loads as the equal UTC instant.
- invalid YAML → `ConfigurationError("Cannot read metadata file…")`; wrong shape (e.g. `documents: 5`) → `ConfigurationError("Invalid metadata file…")`; naive datetime `"2026-12-10T14:22:11"` → `ConfigurationError`.

### Phase 3 gate
```bash
uv run ruff format . && uv run ruff check . && uv run pyrefly check && uv run pytest -q
```

---

## 8. Phase 4 — Confluence source adapter

All files live in `src/docvendor/adapters/sources/confluence/`.

### 8.1 `settings.py`
```python
"""Confluence settings read from environment variables (and an optional .env file)."""

from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from docvendor.adapters.validation import format_validation_error
from docvendor.domain.errors import ConfigurationError

type AuthType = Literal["cloud", "datacenter"]


def secret_value(value: SecretStr | None) -> str:
    """Return the plain secret, or an empty string when it's not set."""
    return value.get_secret_value() if value is not None else ""


class ConfluenceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONFLUENCE_", env_file=".env", extra="ignore")

    base_url: str
    auth_type: AuthType
    username: str | None = None
    api_token: SecretStr | None = None
    pat: SecretStr | None = None
    cme_config_path: Path | None = Field(default=None, validation_alias="CME_CONFIG_PATH")

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("must be an absolute http(s) URL")
        return url

    @model_validator(mode="after")
    def _check_credentials(self) -> Self:
        if self.auth_type == "cloud":
            self.base_url = self.base_url.removesuffix("/wiki")
            if not self.username or not secret_value(self.api_token):
                raise ValueError("cloud auth needs CONFLUENCE_USERNAME and CONFLUENCE_API_TOKEN")
        elif not secret_value(self.pat):
            raise ValueError("datacenter auth needs CONFLUENCE_PAT")
        return self


def load_confluence_settings() -> ConfluenceSettings:
    """Read settings from the environment. Raise ConfigurationError without leaking secrets."""
    try:
        return ConfluenceSettings()
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid Confluence configuration (environment variables):\n"
            + format_validation_error(exc)
        ) from exc
```

### 8.2 `url_parser.py`
```python
"""Turns a Confluence page URL into a page reference. Pure functions, no I/O."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

from docvendor.domain.errors import ConfigurationError

_PAGES_PATH = re.compile(r"/pages/(\d+)(?:/|$)")
_DISPLAY_PATH = re.compile(r"/display/([^/]+)/([^/]+)/?$")


@dataclass(frozen=True, slots=True)
class PageIdRef:
    page_id: str


@dataclass(frozen=True, slots=True)
class SpaceTitleRef:
    space_key: str
    title: str


type PageRef = PageIdRef | SpaceTitleRef


def parse_page_url(url: str) -> PageRef:
    """Parse Cloud `/pages/<id>/...`, `?pageId=<id>` or DC `/display/<SPACE>/<Title>` URLs."""
    parts = urlsplit(url)
    page_ids = parse_qs(parts.query).get("pageId", [])
    if page_ids and page_ids[0].isdigit():
        return PageIdRef(page_ids[0])
    if match := _PAGES_PATH.search(parts.path):
        return PageIdRef(match.group(1))
    if match := _DISPLAY_PATH.search(parts.path):
        return SpaceTitleRef(space_key=unquote(match.group(1)), title=unquote_plus(match.group(2)))
    raise ConfigurationError(
        "Unsupported Confluence page URL (expected /pages/<id>/, ?pageId=<id> "
        f"or /display/<SPACE>/<Title>): {url}"
    )
```

### 8.3 `api_client.py` (heartbeat)
```python
"""Read-only Confluence REST lookups ("heartbeat"): page id, title, version, timestamp."""

import logging
import time
from collections.abc import Callable
from datetime import UTC

import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from docvendor.adapters.sources.confluence.settings import (
    AuthType,
    ConfluenceSettings,
    secret_value,
)
from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    PageRef,
    SpaceTitleRef,
)
from docvendor.domain.errors import RemoteDocumentError
from docvendor.domain.models import RemoteDocument

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10.0
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0
_STATUS_MESSAGES = {
    401: "HTTP 401: authentication failed (check credentials)",
    403: "HTTP 403: permission denied",
    404: "HTTP 404: page not found (deleted, moved or no access)",
}


class _CloudVersion(BaseModel):
    number: int
    created_at: AwareDatetime = Field(alias="createdAt")


class _CloudPage(BaseModel):
    page_id: str = Field(alias="id")
    title: str
    version: _CloudVersion


class _DataCenterVersion(BaseModel):
    number: int
    when: AwareDatetime


class _DataCenterPage(BaseModel):
    page_id: str = Field(alias="id")
    title: str
    version: _DataCenterVersion


class _DataCenterSearch(BaseModel):
    results: list[_DataCenterPage]


def create_http_client(settings: ConfluenceSettings) -> httpx.Client:
    """httpx client with auth, JSON accept header and a 10 s timeout."""
    headers = {"Accept": "application/json"}
    auth: httpx.Auth | None = None
    if settings.auth_type == "cloud":
        auth = httpx.BasicAuth(settings.username or "", secret_value(settings.api_token))
    else:
        headers["Authorization"] = f"Bearer {secret_value(settings.pat)}"
    return httpx.Client(
        base_url=settings.base_url,
        auth=auth,
        headers=headers,
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
    )


def _backoff_seconds(attempt: int) -> float:
    return float(2**attempt)  # 1, 2, 4 ...


def _retry_after_seconds(response: httpx.Response) -> float | None:
    header = response.headers.get("Retry-After", "").strip()
    if header.isdigit():
        return min(float(header), MAX_RETRY_AFTER_SECONDS)
    return None


class ConfluenceApiClient:
    """Fetches page metadata without downloading the body or attachments."""

    def __init__(
        self,
        client: httpx.Client,
        auth_type: AuthType,
        *,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._auth_type = auth_type
        self._max_retries = max_retries
        self._sleep = sleep

    def get_page(self, ref: PageRef) -> RemoteDocument:
        if isinstance(ref, SpaceTitleRef):
            return self._get_page_by_title(ref)
        return self._get_page_by_id(ref)

    def _get_page_by_id(self, ref: PageIdRef) -> RemoteDocument:
        if self._auth_type == "cloud":
            data = self._get_json(f"/wiki/api/v2/pages/{ref.page_id}")
            return _parse_cloud_page(data)
        data = self._get_json(f"/rest/api/content/{ref.page_id}", params={"expand": "version"})
        return _parse_data_center_page(data)

    def _get_page_by_title(self, ref: SpaceTitleRef) -> RemoteDocument:
        if self._auth_type == "cloud":
            raise RemoteDocumentError("'/display/' URLs are not supported on Confluence Cloud")
        data = self._get_json(
            "/rest/api/content",
            params={
                "spaceKey": ref.space_key,
                "title": ref.title,
                "type": "page",
                "expand": "version",
            },
        )
        try:
            search = _DataCenterSearch.model_validate(data)
        except ValidationError as exc:
            raise RemoteDocumentError("unexpected response format from Confluence") from exc
        if not search.results:
            raise RemoteDocumentError(f"page '{ref.title}' not found in space {ref.space_key}")
        return _to_remote_from_data_center(search.results[0])

    def _get_json(self, path: str, params: dict[str, str] | None = None) -> object:
        response = self._request_with_retries(path, params)
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError as exc:
                raise RemoteDocumentError(f"invalid JSON returned by {path}") from exc
        message = _STATUS_MESSAGES.get(
            response.status_code, f"HTTP {response.status_code}: unexpected response"
        )
        raise RemoteDocumentError(message)

    def _request_with_retries(self, path: str, params: dict[str, str] | None) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = self._client.get(path, params=params)
            except httpx.TransportError as exc:  # includes timeouts and connection errors
                if attempt >= self._max_retries:
                    raise RemoteDocumentError(f"network error: {exc}") from exc
                delay = _backoff_seconds(attempt)
            else:
                if (
                    response.status_code not in RETRYABLE_STATUS_CODES
                    or attempt >= self._max_retries
                ):
                    return response
                retry_after = _retry_after_seconds(response)
                delay = retry_after if retry_after is not None else _backoff_seconds(attempt)
            attempt += 1
            logger.debug(
                "Retrying %s in %.1fs (retry %d/%d)", path, delay, attempt, self._max_retries
            )
            self._sleep(delay)


def _parse_cloud_page(data: object) -> RemoteDocument:
    try:
        page = _CloudPage.model_validate(data)
    except ValidationError as exc:
        raise RemoteDocumentError("unexpected response format from Confluence Cloud") from exc
    return RemoteDocument(
        document_id=page.page_id,
        title=page.title,
        revision=str(page.version.number),
        last_modified=page.version.created_at.astimezone(UTC),
    )


def _parse_data_center_page(data: object) -> RemoteDocument:
    try:
        page = _DataCenterPage.model_validate(data)
    except ValidationError as exc:
        raise RemoteDocumentError("unexpected response format from Confluence") from exc
    return _to_remote_from_data_center(page)


def _to_remote_from_data_center(page: _DataCenterPage) -> RemoteDocument:
    return RemoteDocument(
        document_id=page.page_id,
        title=page.title,
        revision=str(page.version.number),
        last_modified=page.version.when.astimezone(UTC),
    )
```
Notes:
- "Retry up to 3 times" means at most 4 requests in total.
- httpx joins `base_url` paths correctly: `https://host/confluence` + `/rest/api/content/1` → `https://host/confluence/rest/api/content/1`.
- Use field aliases (`Field(alias="createdAt")`, `Field(alias="id")`) so ruff naming rules (N815) and builtin-shadowing rules (A) stay quiet.

### 8.4 `cme_exporter.py`
```python
"""Runs confluence-markdown-exporter (`cme`) as a subprocess into a staging directory."""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from docvendor.adapters.sources.confluence.settings import ConfluenceSettings, secret_value
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import StagedDocument

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 600
_OUTPUT_TAIL_CHARS = 2000


def resolve_cme_command() -> list[str]:
    """Find the `cme` executable of the running virtualenv (fallback: PATH)."""
    venv_bin = str(Path(sys.executable).parent)
    executable = shutil.which("cme", path=venv_bin) or shutil.which("cme")
    if executable is None:
        raise ConfigurationError(
            "'cme' executable not found; run 'uv sync' to install confluence-markdown-exporter"
        )
    return [executable]


@contextmanager
def cme_config_file(settings: ConfluenceSettings) -> Generator[Path]:
    """Yield the cme config path.

    If CME_CONFIG_PATH is set, that file is used as-is. Otherwise a temporary app_data.json
    (mode 0600, inside a private temp dir) is generated from our env vars and deleted afterwards.
    """
    if settings.cme_config_path is not None:
        if not settings.cme_config_path.is_file():
            raise ConfigurationError(f"CME_CONFIG_PATH does not exist: {settings.cme_config_path}")
        yield settings.cme_config_path
        return

    if settings.auth_type == "cloud":
        credentials = {
            "username": settings.username or "",
            "api_token": secret_value(settings.api_token),
        }
    else:
        credentials = {"pat": secret_value(settings.pat)}
    config = {"auth": {"confluence": {settings.base_url: credentials}}}

    with tempfile.TemporaryDirectory(prefix="docvendor-cme-") as tmp:
        path = Path(tmp) / "app_data.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        yield path


def _tail(text: str) -> str:
    return text.strip()[-_OUTPUT_TAIL_CHARS:]


class CmeExporter:
    """Exports one page with `cme pages <url>` using a predictable output layout."""

    def __init__(
        self,
        command: Sequence[str],
        config_path: Path,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._command = list(command)
        self._config_path = config_path
        self._timeout_seconds = timeout_seconds

    def export(
        self, url: str, page_id: str, staging_dir: Path, assets_prefix: PurePosixPath
    ) -> StagedDocument:
        page_template = f"{page_id}.md"
        attachment_template = (
            f"{assets_prefix.as_posix()}/{{attachment_file_id}}{{attachment_extension}}"
        )
        env = {
            **os.environ,
            "CME_CONFIG_PATH": str(self._config_path),
            "CME_EXPORT__OUTPUT_PATH": str(staging_dir),
            "CME_EXPORT__PAGE_PATH": page_template,
            "CME_EXPORT__PAGE_PATH_IF_PARENT": page_template,
            "CME_EXPORT__ATTACHMENT_PATH": attachment_template,
            "CME_EXPORT__ATTACHMENT_PATH_IF_PARENT": attachment_template,
            "CME_EXPORT__ATTACHMENT_HREF": "relative",
            "CME_EXPORT__SKIP_UNCHANGED": "false",
            "CME_EXPORT__CLEANUP_STALE": "false",
            "CME_EXPORT__ENABLE_JIRA_ENRICHMENT": "false",
        }
        command = [*self._command, "pages", url]
        logger.debug("Running: %s", " ".join(command))
        try:
            completed = subprocess.run(  # noqa: S603 - fixed executable, no shell
                command,
                env=env,
                cwd=staging_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ExportError(f"cannot run cme: {exc}") from exc

        if completed.stdout:
            logger.debug("cme stdout:\n%s", completed.stdout)
        if completed.stderr:
            logger.debug("cme stderr:\n%s", completed.stderr)
        output = completed.stderr or completed.stdout
        if completed.returncode != 0:
            raise ExportError(f"cme exited with code {completed.returncode}: {_tail(output)}")

        markdown_file = staging_dir / page_template
        if not markdown_file.is_file():
            raise ExportError(f"cme finished but did not create {page_template}: {_tail(output)}")
        assets_dir = staging_dir / assets_prefix
        return StagedDocument(
            markdown_file=markdown_file,
            assets_dir=assets_dir if assets_dir.is_dir() else None,
        )
```
Why these `CME_*` variables (`cme` reads env vars with prefix `CME_` and `__` as the nesting delimiter; env overrides its JSON config):

| Variable | Value | Reason |
|---|---|---|
| `CME_CONFIG_PATH` | temp/user file | credentials |
| `CME_EXPORT__OUTPUT_PATH` | staging dir | never write into the repo directly |
| `CME_EXPORT__PAGE_PATH(_IF_PARENT)` | `<page_id>.md` | predictable file name, even for pages with children |
| `CME_EXPORT__ATTACHMENT_PATH(_IF_PARENT)` | `<attachments_dir>/<page_id>/{attachment_file_id}{attachment_extension}` | final layout → no link rewriting |
| `CME_EXPORT__ATTACHMENT_HREF` | `relative` | links stay valid after the move |
| `CME_EXPORT__SKIP_UNCHANGED` | `false` | our tool owns change detection |
| `CME_EXPORT__CLEANUP_STALE` | `false` | nothing to clean in a fresh staging dir |
| `CME_EXPORT__ENABLE_JIRA_ENRICHMENT` | `false` | would fail without Jira credentials |

Other `CME_EXPORT__*` variables the user sets in the environment (for example `CME_EXPORT__INCLUDE_TOC=false`) are passed through unchanged. Document this in the README.

### 8.5 `source.py`
```python
"""DocumentSource implementation for Confluence (Cloud and Data Center)."""

from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from docvendor.adapters.sources.confluence.api_client import (
    ConfluenceApiClient,
    create_http_client,
)
from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import (
    ConfluenceSettings,
    load_confluence_settings,
)
from docvendor.adapters.sources.confluence.url_parser import SpaceTitleRef, parse_page_url
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import DocumentEntry, RemoteDocument, StagedDocument


class ConfluenceSource:
    """Heartbeat via REST API, export via cme."""

    def __init__(
        self, settings: ConfluenceSettings, api: ConfluenceApiClient, exporter: CmeExporter
    ) -> None:
        self._settings = settings
        self._api = api
        self._exporter = exporter

    def validate(self, entry: DocumentEntry) -> None:
        ref = parse_page_url(entry.url)  # raises ConfigurationError for unsupported URLs
        expected_host = urlsplit(self._settings.base_url).hostname
        if urlsplit(entry.url).hostname != expected_host:
            raise ConfigurationError(
                f"{entry.url} is not on the CONFLUENCE_BASE_URL host ({expected_host})"
            )
        if isinstance(ref, SpaceTitleRef) and self._settings.auth_type == "cloud":
            raise ConfigurationError(
                f"{entry.url}: '/display/' URLs are not supported on Confluence Cloud; "
                "use the '/pages/<id>/' URL instead"
            )

    def fetch_remote(self, entry: DocumentEntry) -> RemoteDocument:
        return self._api.get_page(parse_page_url(entry.url))

    def export(
        self,
        entry: DocumentEntry,
        remote: RemoteDocument,
        staging_dir: Path,
        assets_prefix: PurePosixPath,
    ) -> StagedDocument:
        return self._exporter.export(entry.url, remote.document_id, staging_dir, assets_prefix)


def create_confluence_source(stack: ExitStack) -> ConfluenceSource:
    """Factory used by the composition root. Resources are closed when `stack` closes."""
    settings = load_confluence_settings()
    command = resolve_cme_command()
    client = stack.enter_context(create_http_client(settings))
    config_path = stack.enter_context(cme_config_file(settings))
    return ConfluenceSource(
        settings, ConfluenceApiClient(client, settings.auth_type), CmeExporter(command, config_path)
    )
```
Note: `fetch_remote` parses the URL again; this is safe because `validate` already ran for every entry at start-up.

### 8.6 Test helper `tests/adapters/confluence/fake_cme.py`
```python
"""Stand-in for the real `cme` CLI used in tests. Behaviour is selected with FAKE_CME_MODE."""

import json
import os
import re
import sys
import time
from pathlib import Path


def main() -> int:
    mode = os.environ.get("FAKE_CME_MODE", "ok")
    if mode == "fail":
        sys.stderr.write("boom: page not found\n")
        return 3
    if mode == "nofile":
        return 0
    if mode == "sleep":
        time.sleep(5)
        return 0

    output = Path(os.environ["CME_EXPORT__OUTPUT_PATH"])
    match = re.search(r"/pages/(\d+)", sys.argv[-1])
    page_id = match.group(1) if match else "0"
    attachment = os.environ["CME_EXPORT__ATTACHMENT_PATH"].format(
        attachment_file_id="img", attachment_extension=".png"
    )
    (output / attachment).parent.mkdir(parents=True, exist_ok=True)
    (output / attachment).write_bytes(b"png")
    page_file = output / os.environ["CME_EXPORT__PAGE_PATH"]
    page_file.write_text(f"# Page {page_id}\n![img]({attachment})\n", encoding="utf-8")
    cme_env = {key: value for key, value in os.environ.items() if key.startswith("CME_")}
    (output / "env.json").write_text(json.dumps(cme_env), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```
In tests: `FAKE_CME = Path(__file__).with_name("fake_cme.py")` and `command = [sys.executable, str(FAKE_CME)]`. Set the mode with `monkeypatch.setenv("FAKE_CME_MODE", "fail")`; it reaches the subprocess because `os.environ` is copied.

### 8.7 Tests
`test_settings.py`: always `monkeypatch.chdir(tmp_path)` first (so a developer's `.env` isn't read) and `monkeypatch.delenv(..., raising=False)` for all six variables.
- cloud valid → fields set; `base_url` `"https://x.atlassian.net/wiki/"` becomes `"https://x.atlassian.net"`.
- datacenter valid with context path `https://h/confluence/` → `https://h/confluence`.
- cloud without token → `ConfigurationError`; set `CONFLUENCE_PAT="topsecret-value"` too and assert `"topsecret-value" not in str(err)`.
- datacenter without PAT → `ConfigurationError` mentioning `CONFLUENCE_PAT`.
- invalid `CONFLUENCE_AUTH_TYPE=foo` → `ConfigurationError`.
- `CME_CONFIG_PATH` is read into `cme_config_path`.

`test_url_parser.py` (parametrize):

| URL | Result |
|---|---|
| `https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview` | `PageIdRef("123456789")` |
| `https://company.atlassian.net/wiki/spaces/ENG/pages/123456789` | `PageIdRef("123456789")` |
| `https://confluence.example.com/pages/viewpage.action?pageId=42` | `PageIdRef("42")` |
| `https://confluence.example.com/display/ENG/Deployment+Runbook` | `SpaceTitleRef("ENG", "Deployment Runbook")` |
| `https://example.com/confluence/display/ENG/My%20Page` | `SpaceTitleRef("ENG", "My Page")` |
| `https://example.com/wiki/spaces/ENG/overview` | `ConfigurationError` |
| `https://example.com/pages/abc/Title` | `ConfigurationError` |

`test_api_client.py` (use `respx`; `BASE = "https://company.atlassian.net"`; build `httpx.Client(base_url=BASE)` and pass a recording sleep `sleeps: list[float]` → `sleep=sleeps.append`):
- Cloud by id: `GET /wiki/api/v2/pages/123` → `{"id": "123", "title": "T", "version": {"number": 14, "createdAt": "2026-12-10T14:22:11.000Z"}}` → `RemoteDocument("123", "T", "14", datetime(2026,12,10,14,22,11,tzinfo=UTC))`.
- DC by id: `GET /rest/api/content/123?expand=version` → `version.when = "2026-12-10T15:22:11.000+01:00"` → `last_modified` equals 14:22:11 UTC.
- DC by title: `GET /rest/api/content` with params → `{"results": [ … ]}`; empty results → `RemoteDocumentError("not found")`.
- Cloud + `SpaceTitleRef` → `RemoteDocumentError`.
- 404 / 401 / 403 → `RemoteDocumentError` with the code in the message, `route.call_count == 1`, `sleeps == []`.
- 503, 503, 200 (`side_effect=[httpx.Response(503), httpx.Response(503), httpx.Response(200, json=…)]`) → success, `sleeps == [1.0, 2.0]`.
- 429 with `Retry-After: 7` then 200 → `sleeps == [7.0]`.
- 500 four times → `RemoteDocumentError("HTTP 500")`, `call_count == 4`, `sleeps == [1.0, 2.0, 4.0]`.
- `side_effect=httpx.ConnectError("boom")` → `RemoteDocumentError("network error")`, `call_count == 4`.
- 200 with an unexpected JSON shape → `RemoteDocumentError("unexpected response format")`.
- `create_http_client` (cloud): the request sent through respx carries an `Authorization` header starting with `Basic `; datacenter: `Bearer <pat>`.

`test_cme_exporter.py`:
- ok mode: returned `markdown_file == staging/"123.md"`, its text contains `assets/123/img.png`, `assets_dir == staging/"assets/123"` and contains `img.png`; `env.json` shows `CME_EXPORT__SKIP_UNCHANGED == "false"`, `CME_EXPORT__ENABLE_JIRA_ENRICHMENT == "false"`, `CME_EXPORT__ATTACHMENT_HREF == "relative"`, `CME_CONFIG_PATH` equals the given path.
- fail mode → `ExportError` matching `"code 3"` and containing `"boom"`.
- nofile mode → `ExportError` matching `"did not create"`.
- non-existent command `["/nonexistent/cme"]` → `ExportError("cannot run cme")`.
- sleep mode with `timeout_seconds=1` → `ExportError`.
- `cme_config_file` (cloud settings): the yielded file has mode `0o600`, JSON equal to `{"auth": {"confluence": {BASE: {"username": …, "api_token": …}}}}`; the file is gone after the `with`. Datacenter → `{"pat": …}`. `CME_CONFIG_PATH` pointing to an existing file → yields that path unchanged; pointing to a missing file → `ConfigurationError`.
- `resolve_cme_command()` returns a path that exists (the real `cme` is installed in the venv).

`test_source.py`: build `ConfluenceSource` with settings from env, a respx-mocked client and a `CmeExporter` using the fake cme. Tests: `validate` accepts a correct URL; rejects a foreign host; rejects `/display/` on cloud; accepts `/display/` on datacenter; rejects unsupported URLs. `fetch_remote` returns the parsed remote; `export` returns a staged document.

### Phase 4 gate
```bash
uv run ruff format . && uv run ruff check . && uv run pyrefly check && uv run pytest -q
```

---

## 9. Phase 5 — Composition root and CLI

### 9.1 `src/docvendor/bootstrap.py`
```python
"""Composition root: builds adapters, registers document sources and runs the use case."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from docvendor.adapters.filesystem import LocalDocumentWriter
from docvendor.adapters.manifest_yaml import load_manifest
from docvendor.adapters.sources.confluence.source import create_confluence_source
from docvendor.adapters.state_yaml import YamlStateRepository
from docvendor.application.ports import DocumentSource
from docvendor.application.sync_service import SyncService
from docvendor.domain.models import SourceKind, SyncReport

type SourceFactory = Callable[[ExitStack], DocumentSource]

# Register document sources here: one entry per SourceKind member.
SOURCE_FACTORIES: dict[SourceKind, SourceFactory] = {
    SourceKind.CONFLUENCE: create_confluence_source,
}


@dataclass(frozen=True, slots=True)
class RunOptions:
    sources_file: Path
    metadata_file: Path
    dry_run: bool = False
    force: bool = False
    prune_metadata: bool = False


def run_sync(options: RunOptions) -> SyncReport:
    """Wire everything and run one sync. Raises ConfigurationError for user errors."""
    manifest = load_manifest(options.sources_file)
    with ExitStack() as stack:
        # Only build sources that the manifest uses (so unused sources need no credentials).
        sources = {kind: SOURCE_FACTORIES[kind](stack) for kind in sorted(manifest.source_kinds)}
        for entry in manifest.entries:
            sources[entry.source].validate(entry)
        service = SyncService(
            sources=sources,
            writer=LocalDocumentWriter(options.sources_file.resolve().parent),
            state_repository=YamlStateRepository(options.metadata_file),
        )
        return service.run(
            manifest,
            force=options.force,
            dry_run=options.dry_run,
            prune=options.prune_metadata,
        )
```

### 9.2 `src/docvendor/cli.py`
```python
"""Command-line interface (presentation layer)."""

import logging
from pathlib import Path
from typing import Annotated

import typer

from docvendor.bootstrap import RunOptions, run_sync
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import SyncReport, SyncStatus

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_CONFIG_ERROR = 2
EXIT_INTERRUPTED = 130
DEFAULT_SOURCES = Path("sources.yaml")
DEFAULT_METADATA = Path("metadata.yaml")

logger = logging.getLogger("docvendor")
app = typer.Typer(
    add_completion=False,
    help="Sync Confluence pages (and future sources) into local Markdown files.",
)


def configure_logging(*, verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        force=True,
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def format_report(report: SyncReport) -> str:
    title = "Sync summary (dry run, nothing written)" if report.dry_run else "Sync summary"
    lines = [title, f"{'STATUS':<8}  {'DESTINATION':<50}  DETAILS"]
    lines.extend(
        f"{result.status.value:<8}  {result.destination.as_posix():<50}  {result.message}"
        for result in report.results
    )
    totals = ", ".join(f"{status.value.lower()}={report.count(status)}" for status in SyncStatus)
    lines.append(f"Totals: {totals}")
    if report.stale_urls:
        action = "removed" if report.pruned else "found (use --prune-metadata to remove)"
        lines.append(f"Stale metadata entries {action}: {len(report.stale_urls)}")
    return "\n".join(lines)


@app.command()
def main(
    *,
    sources: Annotated[
        Path, typer.Option("--sources", help="Path to the input YAML manifest.")
    ] = DEFAULT_SOURCES,
    metadata: Annotated[
        Path, typer.Option("--metadata", help="Path to the sync state file.")
    ] = DEFAULT_METADATA,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report planned changes without writing files.")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Re-export every document, ignoring change detection.")
    ] = False,
    prune_metadata: Annotated[
        bool, typer.Option("--prune-metadata", help="Remove metadata entries not in the manifest.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Enable debug logging (including cme output).")
    ] = False,
) -> None:
    """Sync the documents listed in the manifest into local Markdown files."""
    configure_logging(verbose=verbose)
    options = RunOptions(
        sources_file=sources,
        metadata_file=metadata,
        dry_run=dry_run,
        force=force,
        prune_metadata=prune_metadata,
    )
    try:
        report = run_sync(options)
    except ConfigurationError as exc:
        logger.error("%s", exc)
        raise typer.Exit(EXIT_CONFIG_ERROR) from exc
    except KeyboardInterrupt:
        logger.error("Interrupted; documents completed so far were saved")
        raise typer.Exit(EXIT_INTERRUPTED) from None
    typer.echo(format_report(report))
    raise typer.Exit(EXIT_FAILURES if report.has_failures else EXIT_OK)
```
Pitfalls: use the `DEFAULT_SOURCES` constants (a `Path(...)` call in a default triggers ruff B008). Logs go to stderr; the summary goes to stdout.

### 9.3 `src/docvendor/__main__.py`
```python
"""Allow `python -m docvendor`."""

from docvendor.cli import app

if __name__ == "__main__":
    app()
```

### 9.4 `tests/test_architecture.py`
```python
"""Guards the dependency rule: inner layers never import outer layers or infrastructure."""

import ast
from pathlib import Path

import pytest

from docvendor.bootstrap import SOURCE_FACTORIES
from docvendor.domain.models import SourceKind

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "docvendor"
OUTER = ("docvendor.adapters", "docvendor.bootstrap", "docvendor.cli")
INFRASTRUCTURE = ("httpx", "yaml", "pydantic", "pydantic_settings", "typer", "subprocess")
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "domain": ("docvendor.application", *OUTER, *INFRASTRUCTURE),
    "application": (*OUTER, *INFRASTRUCTURE),
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_layer_does_not_import_outer_layers(layer: str) -> None:
    violations = [
        f"{file.relative_to(PACKAGE_ROOT)} imports {module}"
        for file in (PACKAGE_ROOT / layer).rglob("*.py")
        for module in _imported_modules(file)
        if any(module == bad or module.startswith(f"{bad}.") for bad in FORBIDDEN[layer])
    ]
    assert violations == []


def test_every_source_kind_has_a_factory() -> None:
    assert set(SOURCE_FACTORIES) == set(SourceKind)
```

### 9.5 `tests/test_cli.py`
Use `from typer.testing import CliRunner`. In every test: `monkeypatch.chdir(tmp_path)`; set env `CONFLUENCE_BASE_URL=https://company.atlassian.net`, `CONFLUENCE_AUTH_TYPE=cloud`, `CONFLUENCE_USERNAME=bot@example.com`, `CONFLUENCE_API_TOKEN=token-value`; delete `CME_CONFIG_PATH`; patch the cme command:
```python
monkeypatch.setattr(
    "docvendor.adapters.sources.confluence.source.resolve_cme_command",
    lambda: [sys.executable, str(FAKE_CME)],
)
```
(`FAKE_CME = Path(__file__).parent / "adapters" / "confluence" / "fake_cme.py"`). Mock the API with `respx.mock(base_url="https://company.atlassian.net")`. Read the summary from `result.stdout`.

| Test | Expected |
|---|---|
| first run, one page (id 123) | exit 0, stdout contains `CREATED`, `docs/a.md` and `docs/assets/123/img.png` exist, `metadata.yaml` exists with revision `'14'` |
| second run, same API answer | exit 0, `SKIPPED`, fake cme not called (check `docs/a.md` mtime unchanged, or use a counter file) |
| API returns version 15 | exit 0, `UPDATED`, metadata revision `'15'` |
| `--dry-run` on first run | exit 0, `CREATED`, "dry run" in stdout, no `docs/a.md`, no `metadata.yaml` |
| one page 404, one ok | exit 1, both `FAILED` and `CREATED` in stdout |
| manifest missing | exit 2 |
| env `CONFLUENCE_USERNAME` missing (with `CONFLUENCE_API_TOKEN="token-value"` still set) | exit 2, and `"token-value"` not in `result.output` |
| URL on another host | exit 2 |
| `run_sync` patched (`docvendor.cli.run_sync`) to raise `KeyboardInterrupt` | exit 130 |
| `format_report` unit test | contains header, rows, `Totals: created=1, updated=0, skipped=0, failed=0`, stale line when `stale_urls` is set |

### Phase 5 gate (full quality gate)
```bash
uv run ruff format --check .
uv run ruff check .
uv run pyrefly check
uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90
uv run docvendor --help        # shows all six options
uv run python -m docvendor --help
```

---

## 10. Phase 6 — Docs, examples, housekeeping

1. `sources.example.yaml`: the example from section 2.1.
2. `.env.example`:
   ```dotenv
   CONFLUENCE_BASE_URL=https://company.atlassian.net
   CONFLUENCE_AUTH_TYPE=cloud
   CONFLUENCE_USERNAME=you@company.com
   CONFLUENCE_API_TOKEN=
   # CONFLUENCE_PAT=            # datacenter only
   # CME_CONFIG_PATH=           # optional, existing cme app_data.json
   ```
3. `.gitignore` (replace whatever uv generated):
   ```gitignore
   .venv/
   __pycache__/
   *.py[cod]
   .pytest_cache/
   .ruff_cache/
   .coverage
   htmlcov/
   dist/
   build/
   .env
   .DS_Store
   ```
   Don't ignore `metadata.yaml`, `sources.yaml` or `uv.lock`.
4. `README.md` sections: Purpose · Requirements (Python 3.13, uv) · Setup (`uv sync`) · Configuration (env table 2.3, `.env`) · Manifest format (2.1) · Usage (CLI table, examples) · Exit codes (2.4) · How change detection works (rules from 5.3) · Metadata file (2.2) · CI usage (run `uv sync --locked && uv run docvendor`, then commit `docs/` + `metadata.yaml`) · Passing extra `CME_EXPORT__*` options · Known limitations (1.4) · Development (quality gate commands) · Adding a new source (summary of section 11).
5. Run the full quality gate again.

### Phase 6 gate
Full quality gate from Phase 5 passes; `uv lock --check` passes; `git status` shows no build artefacts.

---

## 11. Extension guide — adding a new document source (example: Azure DevOps repos)

The core (domain, application, state, manifest, writer, CLI) doesn't change. Steps:

1. **Domain:** add a member to `SourceKind`:
   ```python
   AZURE_DEVOPS = "azure_devops"
   ```
2. **Adapter package:** `src/docvendor/adapters/sources/azure_devops/` with
   - `settings.py`: `AzureDevOpsSettings(BaseSettings)` with `env_prefix="AZURE_DEVOPS_"` (e.g. `ORG_URL`, `PAT`) + `load_azure_devops_settings()` (same error handling as Confluence).
   - `url_parser.py`: parse `https://dev.azure.com/{org}/{project}/_git/{repo}?path=/docs/x.md&version=GBmain` into a small frozen dataclass.
   - `api_client.py`: httpx client; `fetch_remote` maps to the Items API (`GET {org}/{project}/_apis/git/repositories/{repo}/items?path=…&versionDescriptor.version=…&api-version=7.1`) → `RemoteDocument(document_id=<objectId or path>, title=<file name>, revision=<commitId/objectId>, last_modified=None or the commit date)`.
   - `source.py`: `AzureDevOpsSource` implementing `validate`, `fetch_remote`, `export` (download the file into `staging_dir`, put images under `staging_dir / assets_prefix`, rewrite links if needed) and `create_azure_devops_source(stack)`.
3. **Register** the factory in `bootstrap.SOURCE_FACTORIES`. `test_every_source_kind_has_a_factory` fails until you do.
4. **Manifest:** entries use `source: azure_devops`. No schema change is needed because `source` is validated against `SourceKind`.
5. **Tests:** mirror `tests/adapters/confluence/` (respx for HTTP, fakes for the rest).
6. **Processing:** for transformations shared by all sources (front matter, link fixing, banners), implement a `DocumentProcessor` and pass it to `SyncService(processors=[...])` in `bootstrap.run_sync`.
7. **If entries need extra per-source options** (for example a branch not in the URL), add an optional `options: dict[str, str]` field to `_Entry`/`DocumentEntry` at that point, not before (YAGNI).

---

## 12. Acceptance criteria mapping (spec section 6)

| Spec criterion | Automated test | Manual check (real Confluence, optional) |
|---|---|---|
| 1. First run exports all + creates metadata with all fields | `test_first_run_exports_and_records`, CLI first-run test | run with a real `sources.yaml`, inspect files + `metadata.yaml` |
| 2. Second run with no changes → zero cme calls, fast | `test_unchanged_document_is_skipped`, CLI second-run test | run twice; second summary shows only `SKIPPED` |
| 3. One page changed → only that page exported | `test_new_revision_is_updated`, CLI version-15 test | edit one page, rerun |
| 4. `--dry-run` writes nothing | `test_dry_run_writes_nothing`, CLI dry-run test | `git status` clean after a dry run |
| 5. Invalid URL → others still sync, exit 1 | `test_remote_error_marks_failed_and_continues`, CLI 404 test | add a bogus page id |
| 6. Unit tests cover validation, URL parsing, change detection, HTTP errors | sections 5.4, 7.5, 8.7 | — |

Manual smoke test commands (needs a `.env` with real credentials and a real `sources.yaml`):
```bash
uv run docvendor --dry-run --verbose
uv run docvendor
uv run docvendor            # second run: all SKIPPED, exit 0
```

---

## 13. Stop and ask if…

The implementer stops and reports back (instead of improvising) when:
- `uv add` cannot resolve dependencies with `exclude-newer = "P3D"`, or the resolved Python is not 3.13.x.
- `uv run cme version` fails, or `cme pages --help` no longer exists or accepts different arguments.
- With a real Confluence, `cme` ignores `CME_EXPORT__PAGE_PATH` / `CME_EXPORT__ATTACHMENT_PATH` (the exported file is not `<page_id>.md`, or attachments are elsewhere). That would invalidate decision D4.
- The Confluence API responses don't contain `version.createdAt` (Cloud v2) or `version.when` (DC).
- pyrefly reports errors in third-party library usage that can't be fixed without `# type: ignore` in more than 2 places.
- Coverage is below 90% and the missing lines are not reachable by reasonable tests.
- Any requirement in this plan contradicts another one.
