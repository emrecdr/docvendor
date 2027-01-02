# docvendor

Sync documentation from **Confluence** (Cloud & Data Center), **Azure DevOps Git repositories**, and **local Markdown files** into repository-local, **AI-agent-friendly Markdown** files — with incremental change detection, SHA-256 drift checks, atomic writes, and clean Git diffs.

`Python 3.14` · `Confluence Cloud & Data Center` · `Azure DevOps Git` · `Local Markdown Import` · `AI-Ready Markdown & llms.txt` · `No Local Database`

---

## Table of Contents

- [Why Use docvendor](#why-use-docvendor)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Manifest Reference](#manifest-reference)
- [CLI Reference](#cli-reference)
- [How Change Detection Works](#how-change-detection-works)
- [CI/CD &amp; Corporate TLS](#cicd--corporate-tls)
- [Troubleshooting &amp; Limitations](#troubleshooting--limitations)
- [Development &amp; Extending](#development--extending)
- [License](#license)

---

## Why Use docvendor

Teams keep architecture docs, runbooks, and service guides scattered across Confluence wikis, Azure Repos, and local Markdown folders, while coding assistants and engineers work in a single repository:

- **One declarative manifest:** Map remote Confluence pages, Azure DevOps Git Markdown files, and local `.md` files into predictable local `.md` paths in `sources.yaml`.
- **Fast, zero-noise incremental syncs:** Checks lightweight remote metadata ("heartbeat") or content/asset SHA-256 hashes first and skips unchanged pages without re-exporting. `metadata.yaml` is only rewritten when something actually changes.
- **Built for AI coding agents:** Strips Confluence chrome and noise (breadcrumbs, review comments, TOC/empty-anchor tags, `<font>`, `<mark>`, base64 image blobs, duplicate frontmatter properties, space-padded tables), normalizes Unicode whitespace and Azure DevOps macros (`[[_TOC_]]`, `::: mermaid`), rewrites internal cross-links to relative local `.md` paths, and optionally emits provenance frontmatter, `llms.txt`, and `llms-full.txt`.
- **Safe by default:** Atomic file and asset installs, SHA-256 local-edit drift detection for documents and their attachments, origin/path-traversal guards, `docvendor ping` to try the sign-in first, `--doctor` pre-flight validation, and `--check` CI gates, also without secrets (`--offline`).
- **No silent loss:** Each export of a Confluence page is compared with the stored page. The run names macros, merged cells and words that the Markdown file does not have.
- **Traceable migrations:** `docvendor fetch` saves one Confluence page, Azure DevOps file, SharePoint document, or downloaded Word, PowerPoint, Excel or PDF file, with its origin and a report of what the conversion lost. `docvendor status` later tells you if an original changed.
- **Frictionless Azure DevOps auth:** Uses your existing Azure CLI login (`az login`) by default locally or workload identity federation (`AzureCLI@2`) in pipelines—no PAT required unless you want one.

### How It Works

```text
  sources.yaml     ──▶ Check Source State    ──▶ Decide (EXPORT / SKIP / DRIFT)
  (URL / path -> .md)  (Confluence / ADO / Local)       │
                                                        ▼ (when changed)
  docs/*.md + assets/ + metadata.yaml ◀── Atomic Install ◀── Export + Normalize + Cross-Link
  (+ optional llms.txt / llms-full.txt)                      (cme / Git Blobs / Local)
```

---

## Quick Start

Go from zero to synced local documentation in 5 steps.

### Prerequisites

- **Python 3.14**
- **uv** (`>= 0.12`) — [install uv](https://docs.astral.sh/uv/getting-started/installation/) (`confluence-markdown-exporter` / `cme` is installed automatically with `uv sync`; no manual Confluence CLI setup required)
- **Windows, macOS or Linux** — on Windows, also see [Windows checkouts](#windows-checkouts)
- **Azure CLI (`az`)** — *only if syncing Azure DevOps URLs without a PAT* (`az login`)
- **Microsoft Edge or Google Chrome** — *only to fetch [SharePoint documents](#sharepoint-documents)*

### 1. Install

- **Option A — Run inside this repository:**
  ```bash
  uv sync
  ```

  Run commands below with `uv run docvendor ...`.
- **Option B — Run in any other repository (your own project):**
  ```bash
  # Install a release once as a global uv CLI tool:
  uv tool install --python 3.14 --exclude-newer "10 days" "git+https://github.com/emrecdr/docvendor@v0.9.2"
  docvendor --version

  # Or from a local copy of this repository:
  uv tool install --python 3.14 --exclude-newer "10 days" /path/to/docvendor

  # Or run directly without global install:
  uv run --project /path/to/docvendor docvendor --sources ./sources.yaml --doctor
  ```

  `--exclude-newer "10 days"` skips dependencies that are younger than 10 days, so that others can find a harmful version first. `uv` saves the option and uses it for upgrades too.

  To convert Word, PowerPoint, Excel and PDF files with `docvendor fetch`, also from SharePoint, install the optional packages too:
  ```bash
  uv tool install --python 3.14 --exclude-newer "10 days" "docvendor[office] @ git+https://github.com/emrecdr/docvendor@v0.9.2"
  ```

### 2. Configure credentials (for the source(s) you use)

- **Confluence Cloud:** copy `.env.example` to `.env` (`cp .env.example .env`) and set `CONFLUENCE_BASE_URL`, `CONFLUENCE_AUTH_TYPE=cloud`, `CONFLUENCE_USERNAME`, and `CONFLUENCE_API_TOKEN` (create a token at [Atlassian API tokens](https://id.atlassian.com/manage-profile/security/api-tokens) with **Create API token**, not with **Create API token with scopes**: a token with scopes works only at another address, which docvendor does not support).
- **Confluence Data Center:** copy `.env.example` to `.env` and set `CONFLUENCE_BASE_URL`, `CONFLUENCE_AUTH_TYPE=datacenter`, and `CONFLUENCE_PAT` (create in Confluence **Profile → Personal Access Tokens**).
- **Azure DevOps Git:** run `az login` once (**no `.env` file needed**); or set `AZURE_DEVOPS_PAT` in `.env` / CI with **`Code (Read)`** scope. Create the token for one organization: tokens for all organizations [stop working on January 27, 2027](https://devblogs.microsoft.com/devops/retirement-of-global-personal-access-tokens-in-azure-devops).
- **Local Markdown files:** zero credentials required. Paths resolve relative to `sources.yaml` (or `LOCAL_DOCS_ROOT` when set).

Then [try the connection](#try-the-connections) with `docvendor ping`. It needs no `sources.yaml` and reads no document.

> **Note:** Sources initialize lazily from your active manifest entries—if your manifest only lists `azure_devops` URLs, no Confluence credentials are required (and vice versa).

### 3. Create `sources.yaml`

Run `docvendor init`. It writes a short `sources.yaml` to start from and prints the next steps. It never replaces a file.

For a manifest with every option, copy [sources.example.yaml](sources.example.yaml) instead. It includes commented examples for Confluence Cloud/DC, Azure DevOps branches/tags/commits/on-prem, local files, and `collections:`. Uncomment `provenance_frontmatter:` and set it to `true`, and uncomment `outputs:` with `llms_txt: "llms.txt"` (or `llms_full_txt: "llms-full.txt"`) if you want AI frontmatter, an index, or a single-file bundle generated:

```yaml
version: 1
defaults:
  attachments_dir: "assets"
  provenance_frontmatter: true
outputs:
  llms_txt: "llms.txt"
documents:
  - url: "https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview"
    destination: "docs/architecture/overview.md"
  - source: azure_devops
    url: "https://dev.azure.com/myorg/MyProject/_git/my-repo?path=/docs/guide.md&version=GBmain"
    destination: "docs/services/guide.md"
```

**Where to copy URLs from:**

- **Confluence:** open the page in **view mode** (avoid `/pages/edit-v2/...` editor URLs and short `/x/...` "Copy link" URLs) and copy the browser URL.
- **Azure DevOps:** open the `.md` file in **Repos → Files** and copy the browser URL directly (it already has `?path=...&version=GB<branch>`).

### 4. Validate configuration with `--doctor`

Run read-only checks on your manifest, collections, metadata, credentials, CLI tooling (`cme` / `az`), and local source files. No document is fetched, but with Azure CLI auth it requests one access token, so an expired `az login` shows up here:

```bash
uv run docvendor --doctor
```

Example output:

```text
Pre-flight doctor report
STATUS    CHECK                DETAILS
OK        manifest             2 entries valid
OK        metadata             not created yet
OK        source:azure_devops  configuration and tooling ready (run 'docvendor ping' to try the sign-in)
OK        source:confluence    configuration and tooling ready (run 'docvendor ping' to try the sign-in)
OK        entries              all URLs valid and unique
```

### 5. Preview, sync, and commit

Run `--dry-run` first to verify live remote access and planned actions without writing files, then run `docvendor`:

```bash
uv run docvendor --dry-run
uv run docvendor
```

Example sync summary:

```text
Sync summary
STATUS    DESTINATION                    DETAILS
CREATED   docs/architecture/overview.md  not synced before
CREATED   docs/services/guide.md         not synced before
Totals: created=2, updated=0, skipped=0, drifted=0, failed=0 (2.14s)
```

With `outputs.llms_txt: "llms.txt"`, the run also generates a compact index for AI assistants (auto-grouped by subdirectory when multiple folders exist):

```markdown
# Documentation Index

> Synced technical documentation index generated by docvendor.

## Architecture

- [Architecture Overview](docs/architecture/overview.md): (confluence, 2026-12-10, ~1.0k tokens) Core system overview. Sections: Services, Data Flow
```

**What goes into Git?**

| Path                           | Role                                              | Commit to Git?                                      |
| ------------------------------ | ------------------------------------------------- | --------------------------------------------------- |
| `sources.yaml`               | Team manifest mapping URLs to `.md` paths       | **Yes**                                       |
| `docs/**/*.md` & `assets/` | Synced Markdown docs and attachments              | **Yes**                                       |
| `metadata.yaml`              | Sync revisions, UTC timestamps, SHA-256 checksums | **Yes** *(prevents unnecessary re-exports)* |
| `llms.txt` / `llms-full.txt` | Optional AI navigation index / single-file bundle | **Yes** *(when configured)*                 |
| `.env`                       | Local API tokens / PATs                           | **Never** *(ignored via `.gitignore`)*    |

---

## Configuration

Settings load from environment variables or a local `.env` file in your working directory (never commit `.env`). `.env` only feeds the settings listed in this section; `CME_*` overrides for `cme` (see [Corporate Proxies & Custom CAs](#corporate-proxies--custom-cas)) must be set in the real process environment.

### Confluence Source (`source: confluence`, default)

| Variable                 | Required   | Description                                                                                                                     |
| ------------------------ | ---------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `CONFLUENCE_BASE_URL`  | yes        | Base instance URL, e.g. `https://company.atlassian.net` (Cloud) or `https://confluence.company.com[/context]` (Data Center) |
| `CONFLUENCE_AUTH_TYPE` | yes        | `cloud` (Basic auth with email + API token) or `datacenter` (Bearer PAT)                                                    |
| `CONFLUENCE_USERNAME`  | cloud      | Atlassian account email                                                                                                         |
| `CONFLUENCE_API_TOKEN` | cloud      | Atlassian API token without scopes                                                                                              |
| `CONFLUENCE_PAT`       | datacenter | Personal Access Token                                                                                                           |
| `CME_CONFIG_PATH`      | no         | Path to a pre-existing `cme` `app_data.json` (otherwise a temporary `0600` config is created and deleted after the run); the `CONFLUENCE_*` credentials above are still required for metadata checks |

**Supported Confluence URLs:**

- `https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Page+Title`
- `https://confluence.company.com/pages/viewpage.action?pageId=123456789`
- `https://confluence.company.com/display/SPACE/Page+Title` *(Data Center only; rejected on Cloud)*

### Azure DevOps Git Source (`source: azure_devops`)

By default, Azure DevOps authenticates with your **Azure CLI** session (`az login` → `az account get-access-token`). For CI or non-interactive environments, you can set a PAT instead (`AZURE_DEVOPS_PAT` or `AZURE_DEVOPS_EXT_PAT`).

| Variable                   | Required | Description                                                                                                            |
| -------------------------- | -------- | ---------------------------------------------------------------------------------------------------------------------- |
| `AZURE_DEVOPS_AUTH_TYPE` | no       | `az_cli` (default) or `pat` (auto-selected when a PAT env var is set)                                              |
| `AZURE_DEVOPS_PAT`       | no       | Optional Personal Access Token (`AZURE_DEVOPS_EXT_PAT` is also accepted)                                             |
| `AZURE_DEVOPS_ORG_URL`   | no       | Address of your organization, without a project, e.g. `https://dev.azure.com/myorg`. Limits all URLs to it. Required for `fetch`, `ping` and your own servers, e.g. `https://tfs.corp/tfs/DefaultCollection` |
| `AZURE_DEVOPS_TENANT`    | no       | Optional Entra ID tenant ID/domain passed to `az account get-access-token --tenant`                                  |

**Supported Azure DevOps Git URLs:**

- `https://dev.azure.com/{org}/{project}/_git/{repo}?path=/docs/guide.md&version=GBmain` (`GB` branch, `GT` tag, `GC` commit)
- `https://dev.azure.com/{org}/_git/{project}?path=/docs/guide.md` (without `version`, the repository's default branch is read)
- `https://{org}.visualstudio.com/{project}/_git/{repo}?path=/docs/guide.md`
- `https://dev.azure.com/{org}/{project}/_git/{project}.wiki?path=/Page-title.md` for a page of the project wiki
- Self-hosted Azure DevOps Server URLs matching `AZURE_DEVOPS_ORG_URL`

A wiki is a Git repository. The address that the browser shows for a wiki page (`/_wiki/wikis/...`) does not name its file, so docvendor cannot use it. The name of the file is the title of the page, with a hyphen for each space ([rules for the names](https://learn.microsoft.com/en-us/azure/devops/project/wiki/wiki-file-structure)). To find it, open the menu (**...**) of the wiki, copy the address of **Clone wiki**, and open that address in the browser.

Downloads are pinned to the inspected Git `objectId` via the Blobs API (`resolveLfs=true`).

docvendor also saves the images that a file shows from the same repository, such as `![Flow](img/flow.png)` and `<img src="/.attachments/flow.png">`, in `<dest_dir>/<attachments_dir>/<document_id>/`. A missing image is reported and keeps its address in the repository. When an image cannot be read for another reason, the document is reported `FAILED` and keeps its previous copy. With `defaults.attachments_export: disabled`, the images link to the repository.

### Local Markdown Source (`source: local`)

Import and keep formatting/tracking in sync for existing local `.md` files (legacy docs, exported notes, or external vaults) without any credentials:

| Variable          | Required | Description                                                                                 |
| ----------------- | -------- | ------------------------------------------------------------------------------------------- |
| `LOCAL_DOCS_ROOT` | no       | Optional root directory for `source: local` `path:` & `collections:` (supports `~`; defaults to `sources.yaml` dir) |

- In `sources.yaml`, specify `source: local` with `path:` instead of `url:`, or use `collections:` (`source: local`, `source_dir`, `destination_dir`, optional `glob: "**/*.md"`) to bulk-import an entire folder tree. The run warns when a folder has a file such as `CLAUDE.md` or `AGENTS.md`, because an AI agent follows the copy as instructions. Change the `glob`, or give the file another name in its folder.
- Both `path:` and `source_dir:` require **relative POSIX paths** (no leading `/` or `..`; `source_dir: "."` is allowed) and must differ from / not overlap destinations. To import from an external folder elsewhere on disk, set `LOCAL_DOCS_ROOT=/abs/path/to/folder` in `.env` and pair it with `source_dir: "."`.
- Checked offline by `--doctor` (`collections` expansion + `local_files` existence) so typos or missing local files are caught before syncing.
- Tracked via dual SHA-256 hashes in `metadata.yaml`: `revision` hashes source Markdown bytes plus referenced local assets (ignoring `mtime`-only touches), while `content_sha256` hashes the migrated output file to detect accidental direct edits (`DRIFTED`).
- When `defaults.attachments_export: referenced` (default), local images and document attachments (`.png`, `.svg`, `.pdf`, `.drawio`, etc.) referenced in the file (including `<path with spaces.png>` destinations and labels such as `![[ADR-1] Flow](...)`) are staged into `<dest_dir>/<attachments_dir>/<doc_id>/` and links rewritten automatically; `disabled` replaces them with `[Image omitted: ...]` / `[Attachment omitted: ...]`. Code/Markdown links remain untouched for `CrossLinkProcessor`.

---

## Manifest Reference

See [sources.example.yaml](sources.example.yaml) for a ready-to-copy template:

```yaml
version: 1
defaults:
  attachments_dir: "assets"        # relative to each destination file's directory
  # attachments_export: referenced # optional: "referenced" (default) or "disabled"
  # provenance_frontmatter: false  # optional: inject lean YAML metadata + edit banner
  # max_doc_size_bytes: 65536      # optional: warn when doc size exceeds bytes (0 disables)
# outputs:
#   llms_txt: "llms.txt"           # optional: generate deterministic AI docs index
#   llms_full_txt: "llms-full.txt" # optional: concatenate all synced Markdown docs into one bundle
#   title: "Payments Platform"     # optional: H1 of both files (default "Documentation Index" / "Documentation Bundle")
#   description: "Architecture and runbooks for the payments team."  # optional: their "> summary" line
documents:
  - url: "https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview"
    destination: "docs/architecture/overview.md"
  - source: confluence             # optional, default "confluence"
    url: "https://company.atlassian.net/wiki/spaces/ENG/pages/987654321/Deployment+Runbook"
    destination: "docs/operations/deployment-runbook.md"
  # - source: azure_devops
  #   url: "https://dev.azure.com/myorg/MyProject/_git/my-repo?path=/docs/guide.md&version=GBmain"
  #   destination: "docs/services/guide.md"
  # - source: local                  # path is relative to this manifest (or LOCAL_DOCS_ROOT)
  #   path: "raw-docs/notes.md"
  #   destination: "docs/imported/notes.md"
# collections:                       # optional: bulk-import a folder/glob (currently supports source: local)
#   - source: local
#     source_dir: "raw-docs"
#     destination_dir: "docs/imported"
#     glob: "**/*.md"
```

### AI-Ready & Validation Features

- **`defaults.attachments_export`**: `referenced` (default) downloads/stages attachments referenced by Confluence pages or local `.md` files, and the images of Azure DevOps files, under `<dest_dir>/<attachments_dir>/<document_id>/` (a Confluence page with an attachment that `cme` tried but failed to download is reported `FAILED`, keeps its previous synced copy, and is retried on the next run); `disabled` omits binary attachments for text-only agent repositories and replaces dead local attachment links/images with `[Image omitted: ...]` / `[Attachment omitted: ...]` placeholders (images of Azure DevOps files link to the repository).
- **`defaults.provenance_frontmatter`**: when `true`, injects or merges lean YAML frontmatter (`title`, `source`, `source_url`, `revision`, `last_modified`) plus an `<!-- Generated by docvendor; edit upstream at <url> -->` HTML banner (`cme` emits page properties in a single Markdown table to avoid duplicate frontmatter).
- **Changed settings**: `metadata.yaml` records the values of `attachments_export` and `provenance_frontmatter` for each document. After you change one of them, the next run exports the documents again. A document that you edited by hand stays as it is and is reported as `DRIFTED`.
- **`defaults.max_doc_size_bytes`**: logs a context-budget warning (with estimated tokens) whenever a synced document exceeds the byte limit (`65536` default; `0` disables).
- **`outputs.llms_txt` & `outputs.llms_full_txt`**: `llms_txt` generates an [`llms.txt`](https://llmstxt.org/) index containing titles, `%20`-safe relative links, source, modification date, approximate tokens, clean plain-text summary prose (skipping HTML containers and macros), and `##` headings (auto-grouped by subdirectory). `llms_full_txt` optionally bundles all synced Markdown bodies with clean `Document` / `Source` / `Upstream` / `Updated` headers into a single file for whole-corpus agent ingestion. Both only rewrite when content changes. Optional single-line `outputs.title` and `outputs.description` replace the generic `# Documentation Index` / `# Documentation Bundle` heading and `>` summary line so agents see whose documentation it is (the `llms.txt` format expects the project name as the H1).
- **Markdown normalization (`AgentMarkdownProcessor`)**: normalizes line endings (including Unicode `\u2028`/`\u2029`) and Unicode spaces/invisible formatters while preserving frontmatter, fenced and indented code, hard line breaks, and ZWJ emojis; removes invisible Unicode tag characters, which can hide instructions for an AI agent, and warns about them and about characters that change the text direction; warns about other invisible characters when they can carry a message, also in code; warns about comments, such as `<!-- text -->` and `[//]: # (text)`, and about HTML elements with `hidden` or `display:none`, which only an agent sees, and keeps them; strips empty HTML anchors (`<a id="..."></a>`) and trailing `#` closing hashes; drops Azure DevOps `[[_TOC_]]` / `[[_TOSP_]]` directives; converts `::: mermaid` blocks into ```` ```mermaid ```` fences; converts Setext headings to ATX, compacts space-padded GFM pipe tables, standardizes `---` rules and `-` bullets, ensures single blank lines around top-level headings/fences, and warns on missing H1s or skipped heading levels.
- **Cross-link rewriting (`CrossLinkProcessor`)**: Confluence exports preserve upstream page URLs across pages so both inline links and reference definitions (`[ref]: url`)—plus exact URLs, origin-scoped Confluence refs, full/repo-relative Azure DevOps links, and relative `source: local` Markdown links—resolve to relative local `.md` paths. Unsynced Confluence links stay valid upstream URLs, and relative links of an Azure DevOps file that point to an unsynced file become the address of that file in the repository. Its images are saved. A link to a page of an Azure DevOps wiki gets the missing `.md`. Links in indented code change only when they point to a synced document. A link with a broken address stays as it is.
- **Startup validation**: rejects mismatched origins/context paths, Cloud `/display/` links, untrusted non-hosted Azure DevOps URLs, self-overwriting local source/destination pairs, path traversal, case-insensitive duplicate destinations, and duplicate logical documents. The manifest also needs at least one `documents` or `collections` entry; every `destination` must end in `.md`; `url` must be a plain absolute `http`/`https` URL (not a pasted `[text](url)` link); `attachments_dir`, `outputs.llms_txt`, and `outputs.llms_full_txt` must be relative paths inside the project (`attachments_dir` without `{` / `}`), and the two outputs must differ from each other and from every destination; each `collections` item needs an explicit `source: local`. Destinations resolve relative to the directory containing `sources.yaml`.

### Using the Synced Docs with AI Coding Agents

Coding agents read files in your repository, so a short pointer in their instruction file is enough. With `outputs.llms_txt: "llms.txt"`, add a section like this to `AGENTS.md`, `CLAUDE.md`, or `.github/copilot-instructions.md` (adjust `docs/` to your destinations):

```markdown
## Project documentation

Synced documentation lives in `docs/` and is indexed in `llms.txt` (title, summary, size, and sections of each document).
Read `llms.txt` first, then open only the documents relevant to the task.
Do not edit synced files: change them upstream, because local edits are overwritten when the upstream document changes.
```

- **Claude Code** can also load the index at the start of every session with an import line in `CLAUDE.md`: `@llms.txt`. The whole file is then added to each session's context, so use this only while the index stays small.
- **An agent that reads files needs no server.** For other MCP clients, such as Claude Desktop, the official [filesystem server](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem) can offer the folder with your documents. Start it with `--read-only`.
- **`llms-full.txt`** is for an upload to a chat. It repeats all documents, so an agent that reads files should open the single documents instead.

---

## CLI Reference

Invoke the CLI as `uv run docvendor` or `uv run python -m docvendor`:

| Option               | Default                         | Description                                                                                                           |
| -------------------- | ------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `--sources PATH`   | `sources.yaml`                | Path to the input YAML manifest                                                                                       |
| `--metadata PATH`  | `<sources dir>/metadata.yaml` | Path to the sync state file                                                                                           |
| `--source SOURCE`  | `None`                        | Sync only entries from one source kind (`confluence`, `azure_devops`, or `local`); `llms.txt` / `llms-full.txt` are not regenerated when this excludes the manifest's `collections` |
| `--only GLOB`      | `None`                        | Sync only destination paths matching this glob pattern (repeatable), matched against the whole destination path (`*` stays within one folder, `**` spans folders) |
| `--concurrency N`  | `1`                           | Max concurrent workers for metadata checks and exports (`>= 1`)                                                     |
| `--use-system-ca`  | `False`                       | Not needed: docvendor trusts the [certificates of the computer](#corporate-proxies--custom-cas) by default. The option does the same as `DOCVENDOR_USE_SYSTEM_CA=true` |
| `--doctor`         | `False`                       | Validate manifest, collections, metadata, credentials, tooling, and local source files without syncing                |
| `--dry-run`        | `False`                       | Report planned changes without writing files or updating metadata                                                     |
| `--check`          | `False`                       | Dry-run CI gate; exits `3` if any document would change or has local drift                                          |
| `--offline`        | `False`                       | With `--check` or `--dry-run`: compare the files with `metadata.yaml` only. Needs no network and no credentials, and does not see changes at the source |
| `--force`          | `False`                       | Re-export every document, ignoring change detection and overwriting local edits                                       |
| `--prune-metadata` | `False`                       | Remove metadata entries no longer in the manifest (ignored when filtered)                                             |
| `--prune-files`    | `False`                       | [Delete the files](#delete-old-files) of documents that left the manifest or moved, with their metadata entries |
| `--format FORMAT`  | `table`                       | Summary output format: `table`, `json`, or `markdown` (`json` also formats exit `2`/`130` errors cleanly) |
| `--quiet`, `-q`    | `False`                       | Show only the result, warnings and errors, and no progress messages                                                   |
| `--verbose`        | `False`                       | Enable debug logging (including source adapter details)                                                               |
| `--version`        |                                 | Print the version and exit                                                                                            |

`docvendor init [--sources PATH]` creates a manifest to start from. The other commands are [`ping`](#try-the-connections), [`fetch`](#fetch-one-document), [`status`](#check-the-originals-later) and [`sign-out`](#sharepoint-documents).

Table output is colored on a terminal; set `NO_COLOR=1` to disable it.

docvendor shows on stderr what it does, and a step that takes longer says every 10 seconds that it still runs:

```text
Starting the Confluence exporter
Checking https://wiki.example.com/pages/viewpage.action?pageId=123
Fetching "Release steps"
Fetching "Release steps" (still running, 10 s)
Reformatting "Release steps"
Saving "Release steps"
```

The result goes to stdout. `--quiet` hides the progress messages, and `--format json` does so too, unless you add `--verbose`. On a terminal, a sync also shows one line for each finished document.

### Common Commands

```bash
# Try the sign-in, without reading a document
uv run docvendor ping

# Pre-flight validation before syncing
uv run docvendor --doctor

# Check for pull requests: find files that somebody edited by hand, without secrets
uv run docvendor --check --offline --format markdown

# The same, and also find changes at the source
uv run docvendor --check --format markdown

# Show which old files would be deleted, then delete them
uv run docvendor --dry-run --prune-files
uv run docvendor --prune-files

# Concurrent sync with custom manifest/metadata locations
uv run docvendor --sources docs/sources.yaml --concurrency 4

# Sync only one subset without triggering stale-entry warnings
uv run docvendor --source azure_devops --only "docs/services/*.md"

# Machine-readable JSON output for automation
uv run docvendor --format json
```

### Try the Connections

`docvendor ping` signs in to Confluence and Azure DevOps with your settings. It needs no `sources.yaml`, reads no document and writes nothing:

```text
Connections
STATUS    CONNECTION    DETAILS
OK        azure_devops  signed in, repositories that you can read: 12
FAILED    confluence    HTTP 401: authentication failed (check credentials); Confluence Cloud needs an API token without scopes
```

| Status      | Meaning                                                                                         | Exit code |
| ----------- | ----------------------------------------------------------------------------------------------- | --------- |
| `OK`      | The server accepted your credentials                                                            | `0`     |
| `NOT_SET` | `CONFLUENCE_BASE_URL` or `AZURE_DEVOPS_ORG_URL` has no value, so this source is not checked | `0`     |
| `FAILED`  | A wrong or missing setting, a wrong address, a network problem, or refused credentials          | `1`     |

- When no source has an address, the exit code is `2`. Azure DevOps needs `AZURE_DEVOPS_ORG_URL` here, also when your sync works without it.
- Some servers with public pages accept a wrong token, and then answer as for a visitor. `ping` reports this as `FAILED`. `--dry-run` cannot see it.
- `OK` does not mean that you can read each page or file. `--dry-run` shows that.
- `cme`, which exports the Confluence pages, has its own connection. `ping` does not test it, but `cme` trusts the same [certificates](#corporate-proxies--custom-cas).
- The command accepts `--format`, `--use-system-ca`, `--quiet` and `--verbose`.

From Python, call `run_ping()` from `docvendor.bootstrap`.

### Lost Content

After each export of a Confluence page, the sync reads the stored page with one more request and compares it with the Markdown file. It reports:

- macros that may not convert well, by name and count
- words of the page that are not in the Markdown file, such as an image caption

The document is still saved. Its result says `N point(s) to check in the conversion`, the log names each point, and `--format json` has them as `check_by_hand` and `changed`. `--format markdown` lists them under the table. An unchanged page is not compared again.

### Delete Old Files

When you remove a document from `sources.yaml` or change its `destination`, the old files stay. `--prune-files` deletes the old file and its attachments, and removes the metadata entry.

- Run it with `--dry-run` first: the summary lists the files.
- It deletes only what docvendor wrote. An edited file or attachment stays with its metadata entry, also with `--prune-metadata`, and a warning names it.
- When a new document fails, the files of removed documents stay until a later run. The new document can be a removed one with a new URL.
- It stops with exit code `2` when a `collections` rule matches no file any more, for example because a Git submodule is not checked out or `glob` has a typing error. Otherwise it would delete all copies.
- For a moved document, use `--prune-files` in the run that moves it. A later run does not know the old file any more.
- When a destination changes only in its upper and lower case letters, the old file stays, and a warning names it. On Windows and macOS it is the same file as the new one.
- A document that an older version synced has no hash of its attachments. If it has attachments, they stay with a warning. Export the document once with `--force` before you remove it.
- It deletes nothing with `--source` or `--only`, except the old files of the documents that match and moved.
- It does not know which files other local entries read. If a synced file is also the `path` of another entry, keep its own entry in the manifest.
- After a change of `attachments_dir`, delete the old attachment folders by hand. docvendor does not record the earlier name.

### Fetch One Document

`docvendor fetch` saves one document in a folder, with its origin and a list of what to check by hand. Use it to migrate a document: it needs no `sources.yaml` and does not change `metadata.yaml`.

```bash
docvendor fetch "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md" --out .local/migration/guide

# A SharePoint document: Edge opens, and you sign in once
docvendor fetch "https://contoso.sharepoint.com/sites/home/Shared%20Documents/Plan.docx" --out .local/migration/plan

# A downloaded file: --source-url records where the original is
docvendor fetch "Release guideline.docx" --source-url "https://contoso.sharepoint.com/sites/home/Release%20guideline.docx" --out .local/migration/release
```

| File                     | Content                                                                                     |
| ------------------------ | ------------------------------------------------------------------------------------------- |
| `source.md`            | The document as Markdown                                                                    |
| `attachments/`         | The images of the document, and the files that a Confluence page uses                       |
| `conversion-report.md` | What to check by hand, such as images that were not saved and links to other documents      |
| `provenance.json`      | The URL, the title, the revision, the time, the SHA-256 of `source.md` and the versions of the tools |

`fetch` reads Confluence pages and Azure DevOps Git files, with the [credentials](#2-configure-credentials-for-the-sources-you-use) of the sync. For Azure DevOps, set `AZURE_DEVOPS_ORG_URL` first: `fetch` sends your token only to that organization.

The title in `provenance.json` is the title of the Confluence page, the `title` or first heading of an Azure DevOps file, or the first line of a Word file when it is a heading. In all other cases it is the name of the file.

For every document, the report lists what can mislead an AI agent: a missing main title, skipped heading levels, embedded base64 images, characters that can hide text, and comments and hidden HTML elements, which only an agent sees. `fetch` removes invisible tag characters. From an Office or PDF file, it also removes other invisible characters, and reports them when they can carry a message. It keeps the comments and hidden elements, because they can be useful, and the headings, because a wrong guess would change the structure of the document.

For a Confluence page, the report also lists:

- macros that may not convert well, by name and count
- merged table cells
- words of the page that are not in `source.md`, such as an image caption or the text of a link to a deleted page
- attachments that were not saved, or that `source.md` does not link
- the number of comments, which are not copied
- links that still point to Confluence

Unlike the sync, `fetch` keeps the page when an attachment cannot be downloaded.

| Option              | Description                                                                        |
| ------------------- | ---------------------------------------------------------------------------------- |
| `--out DIR`       | Folder for the result. Without it, docvendor suggests a folder and asks            |
| `--force`         | Replace an earlier result of the same document                                     |
| `--source-url URL` | Address of the original of a downloaded file; refused for a URL                   |
| `--skip-hidden-sheets` | Leave out the [hidden sheets](#word-powerpoint-excel-and-pdf-files) of an Excel file without a question; refused for other files |
| `--use-system-ca` | Not needed, see [Corporate Proxies](#corporate-proxies--custom-cas)                |
| `--format FORMAT` | Summary output format: `table`, `json`, or `markdown`                          |
| `--quiet`, `-q`   | Show only the result, warnings and errors                                          |
| `--verbose`       | Enable debug logging                                                               |

Put these options after `fetch`. Options before it belong to the sync and are refused.

Without `--out`, `fetch` shows a folder and asks if you agree. With `n`, it stops with exit code `2` and writes nothing. The folder is in the data folder of your user account:

| System  | Folder                                                          |
| ------- | --------------------------------------------------------------- |
| Windows | `%LOCALAPPDATA%\docvendor\fetched\<name>`                       |
| macOS   | `~/Library/Application Support/docvendor/fetched/<name>`      |
| Linux   | `~/.local/share/docvendor/fetched/<name>`, or in `XDG_DATA_HOME` |

The name is the title or the file name in the address, and a short code, for example `Architecture-Overview-3f2a91c07b`. The code stands for the document, so a second `fetch` finds the first result, also when the downloaded file has a new name or the page has a new title. One exception: an address such as `/display/<SPACE>/<Title>` has no page id, so a page with a new title gets a new folder.

An AI agent, a pipeline and some terminals, such as Git Bash on Windows, cannot answer a question. There, `fetch` stops with exit code `2` and names the folder that you can give to `--out`.

When you run it again for the same folder:

| Situation                                      | Without `--force`                       | With `--force`     |
| ---------------------------------------------- | ----------------------------------------- | -------------------- |
| The document did not change at the source      | `SKIPPED`; your edits stay              | Replaces the result  |
| The document changed at the source             | Stops with exit code `2`                | Replaces the result  |
| A file of the result is missing                | Stops with exit code `2`                | Replaces the result  |
| The folder holds another document              | Stops with exit code `2`                | Stops too            |

Other files in the folder always stay. A failed fetch keeps the earlier result. When it cannot move the earlier files back, the error names the folder in `--out` that holds them.

From Python, call `run_fetch(FetchOptions(target, out))` from `docvendor.bootstrap`. It asks no question. It opens no browser window without `open_window=True`.

#### See What Changed at the Source

Fetch the document again into a new folder, and let Git compare both versions:

```bash
docvendor fetch "https://dev.azure.com/myorg/myproj/_git/myrepo?path=/docs/guide.md" --out .local/migration/guide-new
git diff --no-index .local/migration/guide/source.md .local/migration/guide-new/source.md
```

For a downloaded file, download it again first and use the same `--source-url`. Keep the first `source.md` as it is and edit a copy, or the comparison also shows your own edits. A newer version of docvendor can convert the same content differently; `provenance.json` names the versions that were used.

#### SharePoint Documents

`fetch` downloads a Word, PowerPoint, Excel or PDF file from SharePoint or OneDrive for work with Microsoft Edge. Without Edge, it uses Google Chrome. You need no token and no registered app: the browser uses your own access. The conversion needs the optional packages of `docvendor[office]`, see [Install](#1-install).

1. The first time, a browser window opens. Sign in as usual, and select **Yes** at "Stay signed in?".
2. The download starts, and docvendor closes the window. If the download does not start, open the document in that window and download it yourself. In Word, Excel and PowerPoint, select **File**, **Create a Copy**, **Download a Copy**. docvendor waits up to 10 minutes for the file.
3. Later downloads need no window, until the sign-in ends. Then the window opens again.

After the first download on a computer, Edge can need up to 40 seconds to close. docvendor waits for it, or Edge would forget the sign-in.

- A setting of your company can send each download to another folder, such as Downloads. docvendor then finds the file there by itself and uses a copy. It never deletes the file, so each `fetch` leaves one more file in that folder. docvendor sees such a file only when it is complete. Without a window, it waits about 30 seconds for that. A longer download needs the window, so run the command in a terminal window.
- Put the address in quotes, because it can contain `&`. These addresses work: the address of the file, a link from **Copy link**, the address of the Office viewer, and the address of the preview in a library. Folders and SharePoint pages do not work.
- The browser has its own profile for docvendor, so your normal windows, tabs and settings do not change. docvendor does not read your password or your sign-in.
- The profile contains your sign-in: `browser` in the data folder of docvendor, for example `%LOCALAPPDATA%\docvendor\browser`. Do not copy it. `docvendor sign-out` deletes it.
- An AI agent can use the saved sign-in. When a person must sign in or click, the document is `FAILED`, and the message says so. Run the same command once in a terminal window.
- Run `fetch` for the same address and folder again to see if the document changed. `status` does not start the browser: it says `NOT_CHECKED`, or compares the files in `--files`.
- A sharing link, such as `/:w:/s/...`, goes into `provenance.json`, and some of these links open the document for everyone. `fetch` warns about it. Prefer the address of the file, above all before you commit the record.
- When the downloaded file does not have the name in the address, the report says so. Check then that it is the right document.
- docvendor does not go around the rules of your company. When it blocks downloads or a second browser profile, download the file yourself and use `--source-url`.
- On Windows, use a normal PowerShell window. `fetch` refuses one with administrator rights, because the browser starts again there, outside the control of docvendor.

#### Word, PowerPoint, Excel and PDF Files

`fetch` converts a downloaded `.docx`, `.pptx`, `.xlsx` or `.pdf` file on your computer. It sends nothing to a server and does not open links in the file. It also turns off the usage data that ONNX Runtime, a package that MarkItDown needs, sends to Microsoft by default. The conversion needs the optional packages of `docvendor[office]`, see [Install](#1-install).

`fetch` repairs a Word file before the conversion: it repeats the value of merged rows, adds empty cells for merged columns, removes hidden text and accepts tracked changes. It keeps the headings of a company template when their style is based on a built-in heading or has an outline level. Text such as `<service>` stays visible, because `fetch` writes it as `\<service>`. Footnotes and endnotes become Markdown notes, such as `[^1]`. A link to a place in the same document becomes text.

An Excel file becomes one table for each sheet, below a heading with the name of the sheet:

- A cell has the text that Excel shows, such as `25%`. Dates have the form `2026-03-01`. A formula has its saved result.
- A line with only one value above the table becomes a paragraph, because it is mostly a title.
- The value of a merged cell is repeated in the rows below it. Web links, struck text and line breaks stay. A link to another place in the same file becomes text. Empty columns are left out.
- When the file has hidden sheets, `fetch` names them and asks if you want to include them. An included sheet has the line *This sheet is hidden in the Excel file.* below its heading. The report names the sheets that are included or left out.
- An AI agent or a pipeline cannot answer. Hidden sheets are then included. `--skip-hidden-sheets` leaves them out without a question.
- docvendor does not remember your answer. An unchanged file stays `SKIPPED`, also with `--skip-hidden-sheets`: add `--force` to convert it again.
- Hidden rows and columns are always included, and the report gives their number. Check them before you share the result.
- The report does not name the colour of a cell that has a value. When a colour has a meaning, write it down by hand.
- Only `.xlsx` works. Save an `.xls`, `.xlsb` or `.xlsm` file as `.xlsx` in Excel first.

| File       | The report lists                                                                                                          |
| ---------- | ------------------------------------------------------------------------------------------------------------------------- |
| Word       | The sensitivity label, merged cells, tables inside a cell, hidden text, tracked changes, comments, page header and footer text, automatic numbers that are missing or different, formulas, charts, diagrams, embedded files, imported documents, audio and video files, images that were not saved, text that is hard to see, text and table cells with a colour, links to a place in the document, headings, tables and links that `source.md` does not have |
| PowerPoint | The sensitivity label, merged cells, superscript and subscript text, hidden slides, speaker notes, comments, text of the slide master, charts, diagrams, embedded files, audio and video files, formulas, text that is hard to see |
| Excel      | The sensitivity label, page header and footer text, hidden sheets, rows and columns, formulas without a saved result, links that a formula builds, links of text boxes, pictures and empty cells, formats that are not supported, pictures in a cell, comments, cells that have only a colour, merged cells, text boxes, charts, images, and a result that is too large for an AI agent to read at once |
| PDF        | A fixed note, because headings, lists and images are not kept; the sensitivity label; pages without text; characters that cannot be read; text that is hard to see |

Text is hard to see when it is white, very small, or outside the page or slide. A person does not read it, but an AI agent does. It stays in `source.md`, so check it. White text on a PDF page with a colour gradient is not reported, because docvendor cannot tell what is behind it.

For each file, the report also names words and numbers that are missing in `source.md`. For a PDF, a second program reads the text for this comparison. A long list means that words run together or that a page is turned: compare this PDF by hand. A PDF without text fails, because it is probably a scan. A file with a password fails too: save a copy without the password first.

### Check the Originals Later

After a migration, the original often stays online for some time. `docvendor status` finds out if somebody changed it since. It needs only the `provenance.json` files, so you can keep these small files in Git and leave the rest out:

```bash
docvendor status migration/                    # every provenance.json in this folder and below
docvendor status migration/MIG-001.json        # one file, with any name
docvendor status migration/ --files new-downloads/ # also compare downloaded files with new copies in this folder
```

```text
Status of the originals
STATUS       FILE                               DETAILS
UNCHANGED    migration/MIG-001/provenance.json  Deployment guide
CHANGED      migration/MIG-002/provenance.json  Release steps: changed at source (revision 7 -> 9)
NOT_CHECKED  migration/MIG-003/provenance.json  Release guideline: a downloaded file; download it again, and name its folder with --files
```

| Status          | Meaning                                                                                  | Exit code |
| --------------- | ---------------------------------------------------------------------------------------- | --------- |
| `UNCHANGED`   | The original has the recorded revision                                                   | `0`     |
| `NOT_CHECKED` | The document came from SharePoint or from a downloaded file, and `--files` is not set | `0`     |
| `CHANGED`     | The original has another revision; see [what changed](#see-what-changed-at-the-source)     | `3`     |
| `INACTIVE`    | Confluence says that the page is not current, for example archived or in the trash       | `3`     |
| `NOT_FOUND`   | The page or file was deleted or moved, or you have no access: the servers do not say which. With `--files`: the folder has no file with this name | `3`     |
| `FAILED`      | The check did not work: network, login, a broken file, an unfinished `fetch`, or a URL on another server | `1`     |

- A failed check (`1`) comes before a change (`3`). One problem does not hide the results of the other documents.
- The command writes nothing. It accepts `--format`, `--use-system-ca`, `--quiet` and `--verbose`, and needs the same settings as `fetch`.
- A document stays `CHANGED` until you replace its `provenance.json` with the one of a new `fetch`.
- `--files DIR` finds a downloaded file by its name, in the folder and its subfolders, and compares the SHA-256 with the file that you converted. It also finds `guide (1).docx`, the name that a browser gives to a second download. The folder can hold new downloads, or be a synced SharePoint library. The result names the files that it compared: when one of them has other content, the document is `CHANGED`, so an old copy cannot hide a new one. Use a new, empty folder for the downloads, because `status` cannot know that a file is an old download. SharePoint can write a changed property into the file, so a file can be `CHANGED` when its text is the same.
- A change to only an image or a comment stays unnoticed. An Azure DevOps URL with a commit or a tag names a fixed version and shows no later change: fetch from the URL of the branch.

From Python, call `run_status(StatusOptions((path,)))` from `docvendor.bootstrap`.

### Exit Codes

| Code    | Meaning                                                                                                             |
| ------- | ------------------------------------------------------------------------------------------------------------------- |
| `0`   | No document failed: all were created, updated, skipped, or drifted (`DRIFTED` changes the exit code only under `--check`), or `--doctor` passed |
| `1`   | At least one document `FAILED` (also under `--dry-run` / `--check`, and in `status`), or a connection `FAILED` in `ping`; takes precedence over an index write failure (`2`) and over `3` |
| `2`   | Configuration or pre-flight error (manifest, environment, metadata, missing `cme`/`az`, failed `--doctor`, or no entry matched `--source` / `--only`), `fetch` stopped instead of replacing a result or got no folder for it, `status` found no `provenance.json`, `ping` found no address, or documents synced but `llms.txt`/`llms-full.txt` could not be written (the summary is still printed) |
| `3`   | `--check` detected upstream changes or local file drift, or `status` found an original that changed or is gone    |
| `130` | Interrupted with `Ctrl+C` / `SIGTERM` (already-completed documents are saved)                                   |

---

## How Change Detection Works

For each manifest entry, `decide()` evaluates rules in this exact order:

1. `--force` is set -> `EXPORT`
2. No record exists in `metadata.yaml` -> `EXPORT` *(warns if this overwrites a file or attachments whose content is not recorded)*
3. The source did not change, and the local file differs from the stored `content_sha256` or the attachments differ from the stored `assets_sha256` -> `DRIFT` *(logged as warning; `--check` exits `3`; use `--force` to restore)*
4. Configured `destination` differs from stored `destination` -> `EXPORT` *(same warning as rule 2)*
5. Local destination file does not exist -> `EXPORT`
6. Remote `revision` differs (or UTC `last_modified` differs for non-content-addressed sources such as Confluence) -> `EXPORT`
7. The attachments folder is gone -> `EXPORT`
8. The recorded `settings` differ from the manifest -> `EXPORT`
9. Otherwise -> `SKIP`

An `EXPORT` because of rules 4 to 6 warns before it overwrites local edits. Rule 3 also keeps edited attachments when you move the document inside its folder or delete only its Markdown file.

Rules 3, 7 and 8 skip a value that the record does not have. Records of older versions get `assets_sha256` and `settings` at their next export; run `docvendor --force` once to add them to all documents.

### State File (`metadata.yaml`)

Managed automatically by the tool and flushed atomically after each exported document (or when pruning). When nothing changes, `metadata.yaml` is left untouched to avoid noisy Git diffs:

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
    content_sha256: e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
    size_bytes: 4096
    assets_sha256: 5df6e0e2761359d30a8275058e299fcc0381534545f55cf43e41983f5d4c9456
    settings: attachments=referenced, provenance=on
```

An older version of docvendor stops with exit code `2` when it reads `assets_sha256` or `settings`. Update docvendor on every computer and pipeline that uses the same `metadata.yaml`.

---

## CI/CD & Corporate TLS

Ready-to-use workflow templates live in [examples/ci/](examples/ci/):

- [examples/ci/github-actions-sync.yml](examples/ci/github-actions-sync.yml) — check of pull requests without secrets (`--check --offline`) + weekday scheduled PR creation. GitHub does not start the checks of that pull request by itself: select **Approve workflows to run** in it, or give the action the token of a GitHub App
- [examples/ci/azure-pipelines.yml](examples/ci/azure-pipelines.yml) — scheduled sync using `AzureCLI@2` workload identity federation (zero Azure DevOps PATs) that pushes the result directly to `main`

Minimal CI steps:

```bash
uv tool install --python 3.14 --exclude-newer "10 days" "git+https://github.com/emrecdr/docvendor@v0.9.2"
docvendor --check --offline --format markdown   # in checks of pull requests
docvendor --format markdown                     # in scheduled sync jobs
```

- Install a release tag, or a full commit hash when your rules need a version that nobody can move. A branch name would run new code without a review.
- Keep `--exclude-newer "10 days"`. `uv tool install` does not read the lock file of docvendor. Without the option, it can install a dependency that is only minutes old.
- Exit code `1` means that some documents failed. The others are complete, so both examples publish them first and fail in their last step.
- `--check` without `--offline` also finds changes at the source. It needs the credentials, and a changed page then stops pull requests that have nothing to do with it.

### Windows checkouts

docvendor writes `\n` line endings on every system. Git for Windows can change them to `\r\n` at checkout, and `--check` then reports `DRIFTED`. Add a rule for your destination folders to `.gitattributes`:

```text
docs/**/*.md text eol=lf
docs/**/assets/** -text
```

The second line is for attachments: Git then never changes a text file such as an `.svg` or `.csv`.

### Corporate Proxies & Custom CAs

docvendor trusts the certificates of the computer by default, for all connections to Confluence and Azure DevOps. This includes `cme`, the program that exports the Confluence pages. A certificate that your company installed on the computer therefore works without a setting. The usual public certificates count too, because a small container can have none.

| Variable (shell or `.env`)       | Meaning                                                                                                  |
| -------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `SSL_CERT_FILE`                  | Absolute path of a PEM file with more certificates to trust, when the one of your company is not installed on the computer. It replaces the usual public certificates |
| `DOCVENDOR_USE_SYSTEM_CA=false`  | Do not trust the certificates of the computer: only `SSL_CERT_FILE`, or else the usual public certificates |
| `DOCVENDOR_USE_SYSTEM_CA=true`   | Trust the certificates of the computer and `SSL_CERT_FILE`, but not the usual public certificates. Use it when your company removed a public certificate from its computers |

- The rules of Windows and macOS are stricter than those for a file. For example, macOS refuses a server certificate that is valid for more than 825 days, also when `SSL_CERT_FILE` has the right certificate. `DOCVENDOR_USE_SYSTEM_CA=false` then helps.
- A firewall must allow two hosts for Confluence Cloud: your own, such as `company.atlassian.net`, and `api.atlassian.com`. `cme` exports the pages through the second one, so `docvendor ping` can work while an export fails.
- `CME_CONNECTION_CONFIG__CA_BUNDLE` replaces `SSL_CERT_FILE` for `cme` only.
- The Azure CLI (`az`) has its own certificate settings, such as `REQUESTS_CA_BUNDLE`.
- A certificate that is not trusted gives an error after some seconds. In version 0.2.0 and older, `cme` tried again for 10 minutes without a message.

<details>
<summary>Advanced: Extra <code>CME_EXPORT__*</code> options & environment isolation</summary>

By default, `docvendor` passes AI-friendly `cme` defaults:

- `CME_EXPORT__PAGE_BREADCRUMBS=false`
- `CME_EXPORT__INCLUDE_TOC=false`
- `CME_EXPORT__INCLUDE_DOCUMENT_TITLE=true`
- `CME_EXPORT__COMMENTS_EXPORT=none`
- `CME_EXPORT__PAGE_METADATA_IN_FRONTMATTER=false`
- `CME_EXPORT__CONFLUENCE_URL_IN_FRONTMATTER=none`
- `CME_EXPORT__PAGE_PROPERTIES_FORMAT=table`
- `CME_EXPORT__PAGE_PROPERTIES_REPORT_FORMAT=frozen`
- `CME_EXPORT__CONVERT_FONT_COLORS=false`
- `CME_EXPORT__CONVERT_STATUS_BADGES=false`
- `CME_EXPORT__CONVERT_TEXT_HIGHLIGHTS=false`
- `CME_EXPORT__TABLE_FORMAT=markdown`
- `CME_EXPORT__TABLE_COLUMN_WIDTH=compact`
- `CME_EXPORT__INCLUDE_MACRO=inline`
- `CME_CONNECTION_CONFIG__MAX_WORKERS=4`

Explicit `CME_EXPORT__*` and `CME_CONNECTION_CONFIG__*` variables in your process environment (not `.env`) override these defaults, **except** layout, page-link resolution, change-detection, cleanup, Jira-enrichment, image-embedding, and attachment-mode settings (`OUTPUT_PATH`, `PAGE_PATH*`, `PAGE_HREF`, `PAGE_HREF_RELATIVE_ONLY_IF_ANCESTOR_OF`, `ATTACHMENT_PATH*`, `ATTACHMENT_HREF`, `SKIP_UNCHANGED`, `CLEANUP_STALE`, `LOCKFILE_NAME`, `ENABLE_JIRA_ENRICHMENT`, `EMBED_IMAGES=false`, and `ATTACHMENTS_EXPORT` from `defaults.attachments_export`), which are owned by `docvendor`. All `CONFLUENCE_*` and `AZURE_DEVOPS_*` variables are scrubbed from the `cme` subprocess environment. To give `cme` a custom CA from `.env`, set `SSL_CERT_FILE`.

</details>

---

## Troubleshooting & Limitations

### Common Errors

| Symptom                                                      | Cause                                                                | Fix                                                                                           |
| ------------------------------------------------------------ | -------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `'/display/' URLs are not supported on Confluence Cloud`   | Cloud URLs need numeric page IDs                                     | Copy the `/wiki/spaces/.../pages/<id>/...` URL instead                                      |
| `Unsupported Confluence editor URL ('/pages/edit-v2/...')` | Pasted Confluence editor URL instead of view URL                     | Remove `edit-v2/` so the URL uses `/pages/<id>/...`                                       |
| `Unsupported Confluence short link ('/x/...')`             | Pasted a short "Copy link" URL                                       | Open the link in a browser and copy the full `/pages/<id>/...` (or `?pageId=<id>`) URL     |
| `HTTP 401` from Confluence Cloud                           | A wrong or expired API token, or a token with scopes                 | Create an [API token](https://id.atlassian.com/manage-profile/security/api-tokens) without scopes |
| `cannot write <destination>: [WinError 5]` or `[WinError 32]` | Another program, such as an editor or a virus scanner, uses the file. docvendor tried again for about one second | Close the program that uses the file, and run docvendor again |
| `unexpected error ...` for one document                   | A fault of docvendor. The other documents are complete               | Run it again with `--verbose --only <destination>`, and report the details                    |
| `HTTP 203`, `Unexpected HTTP redirect (302)` or `Azure CLI authentication failed` | Expired/missing `az login` session or PAT                          | Run `az login` locally, or set `AZURE_DEVOPS_PAT`                                         |
| `Untrusted Azure DevOps host`                              | Self-hosted Azure DevOps Server URL without `AZURE_DEVOPS_ORG_URL` | Set `AZURE_DEVOPS_ORG_URL` to your server collection URL                                    |
| `must be the address of the organization`                  | `AZURE_DEVOPS_ORG_URL` contains a project                            | Remove the project: `https://dev.azure.com/myorg`                                           |
| `Local source path cannot equal destination` / overlapping `collections` | `source: local` `path` or `collections` `source_dir` collides with destination | Write migrated docs to a non-overlapping path or move raw files under a separate folder / `LOCAL_DOCS_ROOT` |
| Exit code `3` / `DRIFTED` status on `--check`          | Upstream changed, an entry was never synced, its files are missing or moved, a setting changed, or the local `.md` or an attachment was edited (`DRIFTED`) | Run `docvendor` and commit the result; for `DRIFTED`, inspect with `git diff`, then revert the file or run `docvendor --force --only <destination>` |
| `cme ... uses an address that Confluence removed (HTTP 410 ...)`. In version 0.7.0: `cme finished but did not create <id>.md:` | Atlassian removed an old API on some Confluence Cloud sites, and exporter 5.9.0 needs it | From 2 January 2027, run `uv tool upgrade docvendor`. It then installs exporter 5.10.1, which works without this API |
| `cme cannot start (...)`                                  | `cme` is installed but does not run, for example because one of its packages is damaged | Delete `.venv` and run `uv sync`, or reinstall docvendor |
| `DRIFTED` for every document on Windows only              | Git changed the line endings at checkout                             | Add the rule from [Windows checkouts](#windows-checkouts), then check out the files again |
| `this computer does not trust the certificate of the server` | The certificate of your company is not installed on this computer, or the operating system refuses the certificate of the server | Follow the advice in the message, see [Corporate Proxies](#corporate-proxies--custom-cas) |
| `The Edge of docvendor is still open`                       | An Edge that an earlier `fetch` started uses the profile of docvendor. It can run without a window | Close its window. If there is no window, sign out of Windows and sign in again |
| `Edge saved no file where docvendor looks` or `Edge was closed before docvendor found a file` | The download did not start, or it was not complete. Or Edge saved the file in another folder and did not record that | Look in your Downloads folder. Convert the file with `docvendor fetch <file> --source-url <SharePoint URL>` |
| `Invalid SSL_CERT_FILE`                                    | The file does not exist, or is not a PEM file                        | Correct the path in `SSL_CERT_FILE`                                                       |

### Known Limitations

- Moving a document's `destination` in `sources.yaml` exports to the new path and logs a warning, leaving the old file in place. [`--prune-files`](#delete-old-files) deletes it.
- Deleting a Confluence page, Azure DevOps file, or local source file reports `FAILED`; any previously synced destination file stays untouched.
- For an archived Confluence page, the run logs a warning, and the result of the document says that the page is archived. An unchanged page stays `SKIPPED`, and your file stays as it is. Confluence Cloud refuses to send the attachments of an archived page, so a new or forced export of a page with images reports `FAILED`. Restore the page in Confluence first, or use `docvendor fetch`, which keeps the text and lists the missing images. Where Atlassian removed the old API of Confluence Cloud, `fetch` fails too: the exporter then finds a page only through the search, which leaves out archived pages.
- Confluence does not change a page's version when only an attachment changes (for example a new version of an embedded image or PDF), so the sync treats the page as unchanged until its text is edited. Run `docvendor --force --only <destination>` to refresh it sooner.
- Links between synced documents are rewritten only when a document is exported. After you add an entry to `sources.yaml`, documents that were already synced keep the upstream link to it until they change upstream; run `docvendor --force` (optionally with `--only`) to rewrite them. The same applies after an upgrade that changes Markdown processing: unchanged documents are not re-exported.
- `--prune-metadata` cleans stale records in `metadata.yaml` only. Use [`--prune-files`](#delete-old-files) to delete the files too.
- `azure_devops` saves a Markdown file and its images. A link to another file, such as a PDF, points to the repository, so a reader needs access to it. A new version of only an image does not change the revision of the document: run `docvendor --force --only <destination>` to get it. Documents that version 0.1.1 or older synced get their images at the next export, or with `--force`.
- In a file of an Azure DevOps wiki, docvendor reads a page name such as `Node.js` as the name of a file. The address of a link to this page then has no `.md`.
- When an image is itself a link, as in `[![logo](logo.png)](other/page.md)`, docvendor does not change the outer address.
- `--check --offline` does not see a new file in a folder of `collections`, because it reads only `metadata.yaml`.
- Just after an edit, the exporter can still read the old text of a Confluence page. The page is then `FAILED`, your file stays as it is, and the next run tries again.
- The sync warns when a page has an image that was not saved. The image then still points to Confluence, and a reader needs access to it.
- An `http://` address sends your token without encryption. docvendor refuses it for Confluence Cloud and warns for Confluence Data Center and Azure DevOps Server.
- A link to another Confluence Data Center page becomes a local link only when docvendor knows the address form that the page uses. Newer versions, such as 9.2, write the page id (`/spaces/SPACE/pages/<id>/Title`): configure the target with its page id (`?pageId=`), or run `docvendor --force` once after the first sync. Older versions write `/display/SPACE/Title`: configure the target with that URL. In all other cases, the link keeps the address in Confluence.
- With `--concurrency` above 1, `SIGTERM` (for example a cancelled CI job) stops new work, but the process exits only after exports already running have finished (a `cme` export can take up to 10 minutes). Those documents are written without being recorded in `metadata.yaml`, so the next run checks them again (use `--force` if one shows as `DRIFTED`). `Ctrl+C` in a terminal also stops running `cme` exports, because the terminal signals the whole process group.

---

## Development & Extending

### Quality Gate

```bash
uv run ruff format --check .
uv run ruff check .
uv run pyrefly check
uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90
uv lock --check
```

[.github/workflows/ci.yml](.github/workflows/ci.yml) runs the same checks on Linux and Windows for every push. Some tests start the installed Edge or Chrome without a window, and are skipped when there is none. [.github/workflows/install.yml](.github/workflows/install.yml) runs the install command of the users, and then all tests with the newest packages that the waiting time allows, each week and after each change of the packages. [.github/workflows/dependency-audit.yml](.github/workflows/dependency-audit.yml) looks for known vulnerabilities in the packages of `uv.lock`, each week and after each change of that file.

### Publish a Release

1. Change `version` in [pyproject.toml](pyproject.toml), and run `uv lock`.
2. Change the version in the install commands of this README and of [examples/ci/](examples/ci/). [tests/test_release.py](tests/test_release.py) fails until they are equal. It also compares the Python version and the waiting time with [pyproject.toml](pyproject.toml).
3. Merge to `main`, and wait until the CI passes.
4. Run `gh release create v<version> --target main --title "docvendor <version>" --notes-file <file>`. Name changes that need an action, such as a new `metadata.yaml` field.

### Adding a New Source

1. Add a member to `SourceKind` in [src/docvendor/domain/models.py](src/docvendor/domain/models.py).
2. Create an adapter package under `src/docvendor/adapters/sources/<name>/` implementing the `DocumentSource` protocol (`validate`, `canonical_key`, `fetch_remote`, `export`) in [src/docvendor/application/ports.py](src/docvendor/application/ports.py) and a factory matching `SourceFactory`: `(stack: ExitStack, manifest: Manifest, *, sources_root: Path | None = None, use_system_ca: bool = False) -> DocumentSource`. `export` must place assets under `staging_dir / assets_prefix` and link them with relative paths starting with `assets_prefix`; set `RemoteDocument.content_addressed=True` when `revision` hashes exact content (Git/local) so change detection ignores `last_modified`.
3. Register the factory in `SOURCE_FACTORIES`, and for a source with a sign-in its check for `ping` in `CONNECTION_CHECKS`, in [src/docvendor/bootstrap.py](src/docvendor/bootstrap.py) (enforced by [tests/test_architecture.py](tests/test_architecture.py)).
4. If the source reads secrets from environment variables, add their prefix to `_SECRET_ENV_PREFIXES` in [src/docvendor/adapters/validation.py](src/docvendor/adapters/validation.py) so `cme` / `az` subprocesses never see them; add any new third-party dependency to `INFRASTRUCTURE` in [tests/test_architecture.py](tests/test_architecture.py).
5. Add offline unit tests under `tests/adapters/<name>/` and update `.env.example`, `sources.example.yaml`, and this README.
6. Optionally implement `DocumentProcessor` and wire it in `bootstrap.py`.

### IDE & AI Coding Assistants (VS Code, GitHub Copilot & Claude Code)

This repository includes workspace settings ([.vscode/](.vscode/)), GitHub Copilot customizations (`Chat: Open Customizations`), and Claude Code project memory:

- **Copilot Instructions:** [.github/copilot-instructions.md](.github/copilot-instructions.md) and path-scoped rules under [.github/instructions/](.github/instructions/)
- **Custom Agents:** [.github/agents/](.github/agents/) (`Docs Sync Operator`, read-only `Architecture Reviewer`, `Source Implementer`)
- **Skills & Prompts:** [.github/skills/](.github/skills/) (`/docvendor-workflow`, `/add-document-source`, `/quality-gate`, `/record-decision`, `/record-problem`, `/audit-records`) and [.github/prompts/](.github/prompts/) (`/add-manifest-entry`)
- **Claude Code:** [CLAUDE.md](CLAUDE.md) *(with `CLAUDE.local.md` gitignored for personal overrides)*

Further design & planning docs:

- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)
- [docs/IMPROVEMENTS_AND_HARDENING.md](docs/IMPROVEMENTS_AND_HARDENING.md)
- [docs/ARCHITECTURE_AND_PRODUCT_AUDIT.md](docs/ARCHITECTURE_AND_PRODUCT_AUDIT.md)
- [docs/superpowers/](docs/superpowers/) — the designs and plans of Windows support, `docvendor fetch`, `docvendor status` and `docvendor ping`
- [docs/project-records/](docs/project-records/README.md) — why the project is the way it is: hard rules, decisions and rejected options

---

## License

[MIT](LICENSE). The packages that docvendor installs have their own licenses.
