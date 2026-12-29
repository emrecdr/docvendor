# Design: `docvendor status`

Status: approved and built. Size: a small change. It builds on [`docvendor fetch`](2026-12-22-fetch-design.md).
The option `--files` for downloaded files came later, see the [design of `ping`](2026-12-23-ping-and-migration-design.md).
The option `--quiet` came in version 0.3.0.
Since version 0.9.0, `fetch` downloads SharePoint documents with the browser. `status` still does not check them.

## Why

Home copies a document with `fetch`, and retires the original later. In between, both exist. When somebody
changes the original, the copy in Home is out of date and nobody notices.

A second `fetch` finds such a change, but it does not fit this job. It checks one document at a time, needs the whole
result folder, and gives exit code `2` for a change and for a wrong setting.

## Goals

- One command checks all fetched documents.
- It needs only their `provenance.json` files. Home can keep these small files in git.
- A pipeline can tell a changed original from a failed check by the exit code.

## Not included

- A `diff` command. `fetch` into a new folder and `git diff --no-index` show the changed lines today. The README
  describes this.
- A check of SharePoint. docvendor has no connection to it, so `status` says that it cannot check.
- A change to the sync. See "Limits".

## This would be a failure

- `status` says "unchanged" for an original that changed, or that is in the trash.
- One broken file or one missing page hides the result of the other documents.
- `status` sends a credential to a server that a `provenance.json` file names.
- `status` writes or changes a file.

## Approaches

| Topic | Chosen | Not chosen, and why |
|---|---|---|
| Scope | A small `status` command (option A, chosen by the user). | `status` and `diff`: more code for what Git does already. Only a README section: each document needs a check by hand. |
| Input | Files and folders on the command line. | A list file such as `migration/sources.yaml`. It repeats the URL and the revision that `provenance.json` has. |
| Deleted and archived pages | Read the page state in the answer of Confluence, and treat HTTP 404 as "not found". | Only HTTP 404. The documentation of Confluence Cloud names no default state, so a page in the trash could come back as a normal page. |

## What the user sees

```text
docvendor status <file or folder>... [--format table|json|markdown] [--use-system-ca] [--verbose]
```

```text
$ docvendor status migration/
Status of the originals
STATUS       FILE                                 DETAILS
UNCHANGED    migration/MIG-001/provenance.json    Deployment guide
CHANGED      migration/MIG-002/provenance.json    Release steps: changed at source (revision 7 -> 9)
INACTIVE     migration/MIG-003/provenance.json    Old runbook: the page is archived
NOT_FOUND    migration/MIG-004/provenance.json    On-call: HTTP 404: page not found (deleted, moved or no access)
NOT_CHECKED  migration/MIG-005/provenance.json    Release guideline: a downloaded file; download it again, and name its folder with --files
```

| Status | Meaning | Exit code |
|---|---|---|
| `UNCHANGED` | The original has the recorded revision. | `0` |
| `NOT_CHECKED` | The document came from a downloaded file, and `--files` is not set. | `0` |
| `CHANGED` | The original has another revision. | `3` |
| `INACTIVE` | Confluence says that the page is not current, for example archived or in the trash. | `3` |
| `NOT_FOUND` | The server answered HTTP 404. It gives the same answer for no access. | `3` |
| `FAILED` | The check did not work: network, login, a broken file, or a URL on another server. | `1` |

`1` comes before `3`, as in the sync. A wrong setting, or a path without any `provenance.json`, gives `2`.
`NOT_CHECKED` gives `0`, because a pipeline with one SharePoint document would otherwise never pass.

## Behaviour

- A folder is searched for files with the name `provenance.json`, also in its subfolders. A file can have any name.
- Folders that start with `.docvendor-` belong to a `fetch` that stopped half way. They are skipped. When only such a
  folder has the record, the document is `FAILED`, so that it is not left out.
- Each document needs one request. `status` reads no content.
- `INACTIVE` comes before `CHANGED`, because it matters more.
- When the settings of a needed source are missing, `status` stops with `2` before the first request. For Azure DevOps,
  `AZURE_DEVOPS_ORG_URL` is needed, as for `fetch`.
- A reviewed change stays `CHANGED` until Home replaces the old `provenance.json` with the one of the new `fetch`.

### Safety

A `provenance.json` file can come from a pull request, so its URL is not trusted. It passes the same checks as the URL
of `fetch`: only the configured Confluence server or Azure DevOps organization, and no user name, password or access
key. A URL that fails a check gives `FAILED`, and no request is sent.

The title in the file is not trusted either. The output has no line breaks or terminal codes from it, so a record cannot
hide or fake another row.

## How it fits the code

- `bootstrap.py`: `run_status`, with the results in a `StatusReport`. It uses the existing `SOURCE_FACTORIES`,
  `ProvenanceRepository` and `_url_entry`.
- `domain/change_detection.py`: `source_change()`, the part of `decide()` that compares a record with its source.
  `status` and a second `fetch` use it alone.
- `domain/errors.py`: `DocumentNotFoundError`, a kind of `RemoteDocumentError`. The sync handles it as before.
- `domain/models.py`: `RemoteDocument` gains `inactive_state`, empty for a normal page. Confluence fills it from the field
  `status`. An answer without the field counts as a normal page.
- `cli.py`: the subcommand, its output and its exit codes.
- No new package, and no change to `sources.yaml`, `metadata.yaml` or `provenance.json`.

## Tests

All tests stay offline.

- Each row of the status table, for Confluence Cloud, Confluence Data Center and Azure DevOps where it applies.
- A folder with one broken file, one missing page and one unchanged page gives three results.
- A URL on another server, or in another Azure DevOps organization, gives `FAILED` and no request.
- The exit codes, also when `CHANGED` and `FAILED` come together.
- The files on disk are the same before and after a run.
- The sync still reports a missing page as `FAILED`.

## Limits

- A new image alone does not change the revision of a Confluence page or of an Azure DevOps file. Such a change
  stays unnoticed. The same is true for comments.
- An Azure DevOps URL with a commit or a tag names a fixed version, so `status` cannot see a later change. The README
  must say: fetch from the URL of the branch.
- Confluence Cloud returns an archived page with HTTP 200 and the state `archived` (checked on public Cloud sites). The
  sync therefore warns about such a page and names the state in the result. The state alone is not an error, because a
  team can archive a page and still need its text.
- Confluence Cloud answers HTTP 404 for the attachments of an archived page (checked on the same sites, without a login).
  A new export of such a page with images is therefore `FAILED` in the sync. `fetch` keeps the text and lists the images.
- Not verified on a real site: the answer of Confluence Cloud for a page in the trash. It needs a login. The Data Center
  documentation says that it returns only current pages by default.

## Done when

- The quality gate passes on Linux and Windows.
- README, `CLAUDE.md`, the Copilot instructions and `ARCHITECTURE.md` describe the command.
