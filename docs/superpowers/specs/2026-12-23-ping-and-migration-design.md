# Design: `docvendor ping`, and four improvements for a migration

Status: approved and built. Size: five small changes. They build on [`docvendor fetch`](2026-12-22-fetch-design.md)
and [`docvendor status`](2026-12-22-status-design.md).
Excel files came later, in version 0.5.0, and SharePoint documents in version 0.9.0.

## Why

The team of the Home repository plans to migrate documents with docvendor. It sent a list of requests, and asked for a
way to try a connection before the first document. Each request was checked against the code, real files and the
servers. This design has the parts with a clear benefit now.

## 1. `docvendor ping`: try the connections

`--doctor` checks settings without a request, and it needs a `sources.yaml`. `--dry-run` reads documents, and a server
with public pages answers it also with a wrong token. So nothing showed whether the sign-in works.

`ping` signs in to each configured source. It needs no manifest, reads no document and does not start `cme`.

| Source       | Request                              | It fails when                                              |
| ------------ | ------------------------------------ | ---------------------------------------------------------- |
| Confluence   | The current user                     | The server answers as for a visitor (`type: anonymous`)    |
| Azure DevOps | The list of repositories             | The server refuses, or the account can read no repository  |

- One row for each source: `OK`, `FAILED`, or `NOT_SET` when its address has no value. So nothing is left out silently.
- Exit code `1` for a failed connection, `2` when no source has an address, otherwise `0`.
- A problem with one source does not hide the result of the other one.
- `AZURE_DEVOPS_ORG_URL` with a project is refused. Azure DevOps lists repositories below a project too, so `ping` would
  say `OK`, and every document would fail later.

Approaches for Azure DevOps:

- **List of repositories (chosen).** It needs the permission that a sync needs. It refuses a wrong token, also in a
  public organization.
- `connectionData`, which names the user. In a public organization, it answers a wrong token with HTTP 200. Its
  documentation names no permission.

Approach not chosen for the command: more checks in `--doctor`. It needs a manifest, and a user wants to try the
connection before there is one.

## 2. Titles from the document

`provenance.json` had the name of the file as the title. Now the title is the one that the document gives itself:

- Azure DevOps: `title` in the frontmatter, or else the first heading of level 1.
- Word: the first line, when it is a heading. A later heading is mostly a chapter.
- PowerPoint and PDF: still the name of the file.

This was tested with public documents from GitHub. The title property of a file is not used, because it was mostly a
default such as "PowerPoint Presentation", or the title of another document.

## 3. Images of Azure DevOps files

A sync and `fetch` now save the images that a file shows, like the images of other sources. Before, a copy pointed to
the repository, or to nothing.

- Text in code stays as it is, also in indented code and in a `::: mermaid` diagram. A footnote that starts with the name of an image is text too.
- Only images are saved. A link to another file still gets the address in the repository.
- A missing image is reported, and its address stays. Another error fails the document: its revision stays the same, so
  no later run would add the image.
- `attachments_export: disabled` keeps the links to the repository.
- The recorded `document_id` is now a short name with a hash, and not the path in the repository. It is the name of the
  folder with the images: a path is too long for Windows, and two versions of a file would share one folder.

Limit: a new version of only an image does not change the revision of the document.

## 4. Sensitivity labels

The conversion report names the sensitivity label of a Word or PowerPoint file, because `source.md` cannot have it. A
newer file can hold only the ID of its label. The report then shows the ID. A damaged label does not stop the
conversion, and the report says so. docvendor does not decide what may be
migrated.

## 5. Check downloaded files

`docvendor status --files <folder>` compares downloaded files with new copies in a folder, for example new downloads
from SharePoint. It finds a copy by its name in the folder and its subfolders, and compares the SHA-256.

- A browser names a second download `guide (1).docx`. `status` compares it too.
- One copy with other content gives `CHANGED`, so an old copy cannot hide a new one. Files of other documents with the
  same name can then give a false `CHANGED`. That is better than a false `UNCHANGED`. The result names the files.
- A folder that cannot be read gives `FAILED`, not `NOT_FOUND`.
- The name in a `provenance.json` is not trusted. It is compared with the names in the folder and never opened.
- Without `--files`, the result stays `NOT_CHECKED` with exit code `0`.

## Not included

- Addresses of Azure DevOps wiki pages, Excel and HTML files, many documents in one command, a check before an original
  is deleted, and a SharePoint connection. They wait for the numbers of a real migration.
- A `diff` command and a scan for secrets. The [fetch design](2026-12-22-fetch-design.md) gives the reasons.
