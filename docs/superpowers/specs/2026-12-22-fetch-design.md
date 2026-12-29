# Design: `docvendor fetch`

Status: approved and built. Size: a project. Build it after
[Windows support and an honest `--doctor`](2026-12-22-windows-and-doctor-design.md).
Since version 0.8.0, `--out` is optional: docvendor suggests a folder and asks.

## Why

Home moves documents from Confluence, Azure DevOps and SharePoint into its own repository, and later retires
the originals. Step 2 of Home's `/migrate-doc` needs a manual export today. `fetch` replaces that export. It
gives the migration one folder with the content, proof of where it came from, and a list of what to check.

Home stays the single source of truth. `fetch` is a one-off import, not a sync.

## Goals

- One command fetches one document into a folder. No `sources.yaml` or `metadata.yaml` is needed.
- The person who migrates sees everything that conversion lost or changed.
- `provenance.json` holds enough data to detect a later change at the source.
- Home can call the same feature as a Python function when it runs the Python version of docvendor. The command works without that.

## Not included

- A SharePoint connector. SharePoint files are downloaded by hand first (option A, chosen by the user). Later, the browser of the user downloads them, see [the decision](../../project-records/decisions/2026-12-29-sharepoint-own-browser-profile.md).
- `status`. It has [its own design](2026-12-22-status-design.md), which also says why there is no `diff` command.
- Home frontmatter, `repos.yaml`, secret scanning and the "Restricted" policy. Home owns these.
- Folder fetches. A local clone with `collections` already covers them.

## This would be a failure

- Conversion changes the meaning of a document and the report does not say so.
- `fetch` overwrites somebody's work.
- The existing sync command or its options stop working.

## Approaches

| Topic | Chosen | Not chosen, and why |
|---|---|---|
| Engine | Reuse `SyncService` with one document. `provenance.json` replaces `metadata.yaml` behind the existing `StateRepository` interface. | A separate fetch pipeline. It would repeat change detection, staging and safe writes. |
| SharePoint | Convert a downloaded file and record its SharePoint URL. | A Microsoft Graph connector. It needs an app registration and admin approval, and saves little for about 12 documents. |
| Word conversion | Repair the Word file first, then use MarkItDown's public functions. | Plain MarkItDown moves values into the wrong column when cells are merged. |
| Command | A `fetch` subcommand next to the current options. | A second program. It would be harder to find and document. |

Prototypes tested the engine, the Word repair and the subcommand. The prototypes were thrown away.

## What the user sees

```text
docvendor fetch <url> --out <folder>
docvendor fetch <file.docx|.pptx|.pdf> --source-url <url> --out <folder>
```

Other options: `--force`, `--format`, `--use-system-ca` and `--verbose`, with the same meaning as today.
`--quiet` came later, in version 0.3.0, and `.xlsx` files in version 0.5.0. `--skip-hidden-sheets` and the question about hidden Excel sheets came in version 0.9.0.

```text
.local/migration/MIG-001/
  source.md
  provenance.json
  conversion-report.md
  attachments/<document id>/...
```

Example report:

```markdown
# Conversion report

Source: https://contoso.sharepoint.com/.../Release%20guideline.docx

## Check by hand
- [ ] Page header or footer text is not in source.md: "Restricted"
- [ ] Formulas: 3 in the file, 0 in source.md
- [ ] Embedded objects not converted: 1 chart

## Changed during conversion
- Merged cells: 2. The value is repeated down merged rows. Cells merged across columns are padded with empty cells.
- Hidden text removed: 1 passage

## Totals
Tables: 4. Images: 6.
```

## Behaviour

### Choosing the source

- An existing file with a supported extension is converted. Any other file type is refused.
- A URL that contains `/_git/` uses Azure DevOps. Any other URL uses Confluence.
- `--source-url` is required for a file and refused for a URL. The record must always name the original.
- `fetch` needs `AZURE_DEVOPS_ORG_URL` for Azure DevOps URLs. An AI agent may pass the URL, so the access
  token must only go to our own organization. Confluence already has this check.

### Running it again

`.local/` is not in git, so an overwritten file cannot be recovered. A second run therefore never replaces
anything without `--force`.

| Folder content | Result |
|---|---|
| The same document, unchanged at the source | `SKIPPED`. Nothing is written, even when files were edited by hand. |
| The same document, changed at the source | Stops. The message shows the old and the new revision. |
| An incomplete earlier result, for example no report | Stops. The message names the missing file. |
| Output files without `provenance.json` | Stops. |
| Another document | Always stops, also with `--force`. The message shows the recorded URL. |

- `--force` replaces the whole result: `source.md`, `attachments/`, the report and `provenance.json`.
- To keep an old version for comparison, fetch the new version into a new folder.
- "The same document" means the same `canonical_key` for Confluence and Azure DevOps. One page can have several
  URLs. The recorded URL is kept. For a file, `--source-url` must equal the recorded URL. Two links to one
  document in SharePoint count as equal since version 0.9.0, and the new record has the new address.

### Errors

- A stop raises `ConfigurationError` in Python and gives exit code `2`. `--format json` prints the existing
  error object.
- A document that cannot be read or converted gives `FAILED` and exit code `1`.
- Success and `SKIPPED` give `0`. An interruption gives `130`.
- An attachment that cannot be downloaded does not stop `fetch`. The report names it under "Check by hand".
  Sync keeps its current behaviour and fails the page.

### Processing

- `AgentMarkdownProcessor` runs, as in a sync.
- `CrossLinkProcessor` does not run, because there is no manifest to link to.
- `ProvenanceProcessor` does not run. Its "edit upstream" banner would be wrong after migration.

### `provenance.json`

```json
{
  "version": 1,
  "url": "https://…",
  "source": "confluence | azure_devops | local",
  "document_id": "…",
  "title": "…",
  "revision": "…",
  "last_modified": "… or null",
  "fetched_at": "…",
  "file": "source.md",
  "sha256": "…",
  "size_bytes": 0,
  "input_file": "Release guideline.docx or null",
  "tools": { "docvendor": "…", "markitdown": "…" }
}
```

A converted file has source `local`. Its revision is the SHA-256 of the file. No new `SourceKind` is needed.
The file is validated with Pydantic and `extra="forbid"`, like the other files that docvendor owns.

### File conversion

- MarkItDown runs with plugins off, through `convert_stream` only. That function reads no URLs.
- Turn off the usage data of ONNX Runtime, which MarkItDown loads.
- Images are saved as files under `attachments/`.
- **Word:** before conversion, repeat merged row values, pad merged columns, mark the first table row as the
  header, and remove hidden text. Keep headings of a company style, superscript and subscript, and
  text that looks like a tag. Repair footnotes and endnotes in the same way.
- **PDF:** a file without readable text fails with a clear message, because it is probably a scan.
- Limit the unpacked size of a Word or PowerPoint file, and read its XML without external entities.
- MarkItDown is an optional install: `docvendor[office]`. Without it, `fetch` explains how to add it.

### Conversion report

| Source | Report |
|---|---|
| All | Tables, images, image links without a local file, relative links |
| Word | Merged cells, removed hidden text, header and footer text, comments, tracked changes, embedded objects, imported documents, automatic numbers that are missing or different, formula count in the file and in `source.md`, words of the file that `source.md` does not have |
| PowerPoint | Merged cells, superscript and subscript text, charts and other objects without text, hidden slides, comments, slide master text, speaker notes that were included, words of the file that `source.md` does not have |
| PDF | A fixed note that headings and images are not kept, pages without text, unreadable characters |
| Confluence | Every macro by name and count, except a short list known to convert well; merged cells; words of the page that `source.md` does not have; number of comments; names of attachments that the page does not use or that failed to download; links that still point to Confluence |
| Azure DevOps | Images that were not downloaded |

- The Confluence list must flag an unknown macro. A false alarm costs a minute, and a silent loss costs content.
- docvendor's own API client reads the stored page (`body.storage`), the comment count and the attachment list.
  `cme` does not save the stored page, and its other raw copy is often empty on Data Center.
- These extra requests run only for `fetch`. If one fails, the report says which check is missing.
- Comments and unused attachments are counted or named, not copied. The reviewer decides what to keep.

## How it fits the code

- `bootstrap.py`: `FetchOptions`, `FetchReport` and `run_fetch`. The README names these as the supported Python
  entry point for Home. There is no extra wrapper module.
- `domain/models.py`: `StagedDocument` gains `findings`, empty by default. `Manifest` gains a flag that asks a
  source for conversion details. Sync leaves it off.
- New adapters: the `provenance.json` repository, the office file source with the Word repair, and the report
  writer.
- `confluence/api_client.py`: read-only requests for the stored page, comments and attachments, on Cloud and Data
  Center.
- `cme_exporter.py`: in fetch mode, return missing attachments as findings instead of raising an error.
- The report processor collects findings for one document. `fetch` always runs with concurrency 1, so the rule
  against shared state in parallel runs still holds.
- `cli.py`: the current command becomes the root callback. A sync option placed before `fetch` gives a usage
  error. Without this check, Typer ignores the option silently.
- `INFRASTRUCTURE` in `tests/test_architecture.py` gains the new third-party packages.

## Tests

All tests stay offline.

- Every row of the "Running it again" table, and each error case.
- A Confluence macro that is only in the stored page and not in the rendered page. The fake server returns an empty
  `editor2`, as Data Center does.
- Each source type from command to files, with a local HTTP server or existing fakes.
- Word: merged rows, merged columns, both together, nested tables, images, formulas, one unreadable formula,
  hidden text, header text.
- PowerPoint images with equal names, and a PDF without text.
- Existing sync commands and options stay unchanged.

## Done when

- One real document per source type is migrated with `fetch`, and the report lists every loss that the reviewer
  finds. This needs access to the real systems, so a Home engineer must run it.
- `README.md`, `.env.example`, `CLAUDE.md` and the Copilot instructions describe `fetch`.

## Left to the builder

File names, function names, message texts, the unpacked size limit, and the first list of safe macros.

## Order of work

1. The engine, `provenance.json`, the command and Azure DevOps.
2. Confluence with its report.
3. Word, PowerPoint and PDF.

Each step can be used on its own.

## Installing it

Until docvendor is on Nexus, install it from its Git repository with `uv tool install`. uv then gives docvendor its
own Python, so Home's Python version does not matter for the command.

## Confirmed assumption

Home's `SECURITY.md` allows MarkItDown for local conversion. The user confirmed it on 2026-12-22.
