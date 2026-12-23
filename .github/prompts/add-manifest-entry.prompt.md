---
name: add-manifest-entry
description: "Add a Confluence, Azure DevOps, or local Markdown document entry to sources.yaml, validate it with --doctor, and dry-run it."
agent: agent
argument-hint: "<url-or-path> <destination>"
---

Add a new document entry to `sources.yaml` safely and verify it:

1. Read `sources.yaml` (if it is missing, ask the user to confirm `uv run docvendor init`, which writes a short one; `sources.example.yaml` shows every option).
2. Inspect the provided `<url-or-path>` and `<destination>`:
   - Infer `source` (`azure_devops` if URL matches Azure DevOps Git `/_git/`, `confluence` for `http`/`https` Confluence URLs, or `local` when a relative `.md` file path is given).
   - For remote sources (`confluence` / `azure_devops`), verify a plain `http`/`https` `url:` (reject Confluence Cloud `/display/` links if Cloud auth is used). For single local files (`source: local`), use `path:` (no `url:`) and ensure it differs from `destination`. Verify `<destination>` is a unique relative POSIX path ending in `.md`.
3. Insert the new single-document entry under `documents:` (or add bulk folder/glob imports under `collections:` with `source: local`, `source_dir`, `destination_dir`, and optional `glob`) cleanly without disturbing existing comments or unrelated entries.
4. Run `uv run docvendor --doctor` and `uv run docvendor --dry-run --only "<destination>"` to confirm validation and reachability.
5. Report the result and ask before running an actual write sync unless requested.
