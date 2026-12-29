---
name: "Manifests, Documentation & CI Workflows"
description: "Keep sources.yaml manifests, README/docs, and CI example workflows accurate and valid."
applyTo: "sources*.yaml,docs/**/*.md,README.md,examples/ci/*.yml"
---

# Manifests, Documentation & CI Guidelines

- **Manifest schema (`sources.yaml`):** Requires `version: 1`, non-empty `documents` or `collections`, known keys only (`extra="forbid"`), case-insensitively unique relative POSIX `.md` destinations (no `..`), distinct `outputs.llms_txt` / `outputs.llms_full_txt` paths not colliding with destinations, and no duplicate logical documents. Remote entries (`confluence`, `azure_devops`) require plain absolute `http`/`https` `url:` values (never Markdown `[label](url)` links) and forbid `path:`. Local entries (`source: local`) require a relative POSIX `.md` `path:` (or `collections:` with `source: local` and non-overlapping `source_dir` and `destination_dir`), resolve against `sources.yaml` or `LOCAL_DOCS_ROOT`, and forbid `url:`.
- **Source URL rules:** Confluence entries must use `/pages/<id>/...` or `?pageId=<id>` (Data Center also accepts `/display/<SPACE>/<Title>`; Cloud rejects `/display/`; `/x/` short links and `/pages/edit-v2/` editor URLs are rejected) and match `CONFLUENCE_BASE_URL`'s origin and base path; Azure DevOps entries must use `dev.azure.com`, `*.visualstudio.com`, or a server matching `AZURE_DEVOPS_ORG_URL`.
- **Documentation hygiene:** Keep all links inside `README.md` and `docs/*.md` repository-relative (portable across machines). Ensure documented CLI options, exit codes, and env vars in `README.md`, `.env.example`, and `sources.example.yaml` stay synchronized with `src/docvendor/cli.py`, the source `settings.py` modules, and `adapters/http.py` (`SSL_CERT_FILE`, `DOCVENDOR_USE_SYSTEM_CA`).
- **Install commands:** `uv tool install` reads neither `uv.lock` nor `[tool.uv]` of this project. Every install command in `README.md` and `examples/ci/` therefore names the current release tag, `--python 3.14` and `--exclude-newer "10 days"` (enforced by `tests/test_release.py`). The steps are in `README.md`, section "Publish a Release".
- **Immutable spec:** Never edit `docs/gemini-code-1796981350689.md`.
