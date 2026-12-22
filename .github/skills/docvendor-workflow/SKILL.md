---
name: docvendor-workflow
description: "Run, validate, troubleshoot, or dry-run documentation syncs using docvendor. Use when syncing Confluence, Azure DevOps, or local Markdown docs, running --doctor pre-flight checks, checking CI drift with --check, saving one document or a Word, PowerPoint or PDF file with fetch, or diagnosing sync failures."
argument-hint: "[--doctor | --dry-run | --check | --only <glob> | --source <kind>]"
user-invocable: true
---

# Documentation Sync Workflow

Follow this safe, ordered procedure when operating `docvendor`:

1. **Inspect configuration safely:**
   - Read `sources.yaml` (or `--sources` path) to verify entries and destination paths.
   - Check whether `.env` or environment variables are configured without reading or printing secret values.
2. **Run pre-flight checks first:**
   ```bash
   uv run docvendor --doctor
   ```
   If `--doctor` exits `2`, fix the reported manifest, `collections`, metadata, credential (`az login` / `.env`), `local_files`, or tooling (`cme` / `az`) issue before syncing.
3. **Preview changes (`--dry-run` or `--check`):**
   ```bash
   uv run docvendor --dry-run
   ```
   Pass `--source <confluence|azure_devops|local>` or `--only "<glob>"` when targeting a subset.
4. **Execute sync when requested/confirmed:**
   ```bash
   uv run docvendor
   ```
   Note: Never pass `--force` unless the user explicitly approves overwriting locally drifted files.
5. **Report results clearly:**
   - Summarize `CREATED`, `UPDATED`, `SKIPPED`, `DRIFTED`, and `FAILED` counts, exit code (`0`, `1`, `2`, `3`, `130`), and whether `metadata.yaml`, `llms.txt`, or `llms-full.txt` changed.

## Save One Document

Use `fetch` to migrate a single document. It needs no `sources.yaml`:

```bash
uv run docvendor fetch <url> --out <dir>
uv run docvendor fetch <file.docx|.pptx|.pdf> --source-url <address of the original> --out <dir>
```

- Read `conversion-report.md` in the folder, and give the user each point under "Check by hand".
- Never pass `--force` unless the user explicitly approves: it replaces edits in `source.md`.
