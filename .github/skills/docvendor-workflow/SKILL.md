---
name: docvendor-workflow
description: "Run, validate, troubleshoot, or dry-run documentation syncs using docvendor. Use when syncing Confluence, Azure DevOps, or local Markdown docs, running --doctor pre-flight checks, checking CI drift with --check, deleting the files of removed documents with --prune-files, saving one document, also from SharePoint, or a Word, PowerPoint, Excel or PDF file with fetch, checking saved documents with status, trying a connection with ping, or diagnosing sync failures."
argument-hint: "[--doctor | --dry-run | --check [--offline] | --prune-files | --only <glob> | --source <kind>]"
user-invocable: true
---

# Documentation Sync Workflow

Follow this safe, ordered procedure when operating `docvendor`:

1. **Inspect configuration safely:**
   - Read `sources.yaml` (or `--sources` path) to verify entries and destination paths. If there is none, `uv run docvendor init` writes a short one.
   - Check whether `.env` or environment variables are configured without reading or printing secret values.
2. **Run pre-flight checks first:**
   ```bash
   uv run docvendor ping
   ```
   `ping` tries the sign-in of Confluence and Azure DevOps. It needs no `sources.yaml` and reads no document. Exit code `1` means that a connection failed. `NOT_SET` is no problem for a source that the user does not use.
   ```bash
   uv run docvendor --doctor
   ```
   If `--doctor` exits `2`, fix the reported manifest, `collections`, metadata, credential (`az login` / `.env`), `local_files`, or tooling (`cme` / `az`) issue before syncing.
3. **Preview changes (`--dry-run` or `--check`):**
   ```bash
   uv run docvendor --dry-run
   ```
   Pass `--source <confluence|azure_devops|local>` or `--only "<glob>"` when targeting a subset. `--check --offline` finds only local edits and missing files, but it needs no credentials.
4. **Execute sync when requested/confirmed:**
   ```bash
   uv run docvendor
   ```
   docvendor shows its steps on stderr, and says every 10 seconds that a slow step still runs. `--quiet` shows only the result, warnings and errors.
   Note: Never pass `--force` unless the user explicitly approves overwriting locally drifted files. Never pass `--prune-files` before the user has seen the files that `--dry-run --prune-files` lists and has approved their deletion.
5. **Report results clearly:**
   - Name each document whose result has points to check in the conversion.
   - Summarize `CREATED`, `UPDATED`, `SKIPPED`, `DRIFTED`, and `FAILED` counts, exit code (`0`, `1`, `2`, `3`, `130`), and whether `metadata.yaml`, `llms.txt`, or `llms-full.txt` changed.

## Save One Document

Use `fetch` to migrate a single document. It needs no `sources.yaml`:

```bash
uv run docvendor fetch <url> --out <dir>
uv run docvendor fetch <file.docx|.pptx|.xlsx|.pdf> --source-url <address of the original> --out <dir>
```

- Always pass `--out`. Without it, `fetch` asks a question that you cannot answer, and stops with exit code `2`.
- For a SharePoint document, `fetch <url>` downloads it with the browser and the sign-in that the user saved earlier. You cannot sign in. When the document is `FAILED` because a person must sign in, ask the user to run the same command once in a terminal window.
- An Excel file can have hidden sheets. You get no question, and they are included. Name them to the user, because they can be private. When the user does not want them, fetch again with `--skip-hidden-sheets --force`.
- Read `conversion-report.md` in the folder, and give the user each point under "Check by hand".
- Never pass `--force` unless the user explicitly approves: it replaces edits in `source.md`.

## Check Saved Documents Later

Use `status` to find out if the originals of fetched documents changed. It reads their `provenance.json` files and writes nothing:

```bash
uv run docvendor status <file-or-dir>... [--files <folder with new downloads>]
```

- Exit code `3` means that an original changed, is gone or is not current any more. Exit code `1` means that a check failed.
- Give the user each document that is not `UNCHANGED`. A downloaded file is `NOT_CHECKED` without `--files`: ask the user to download it again into a new, empty folder, and name the folder.
- `status` does not check SharePoint. For a document that `fetch` downloaded from there, run the same `fetch` again for the same folder, without `--force`: `SKIPPED` means unchanged, and it stops with exit code `2` when the document changed.
