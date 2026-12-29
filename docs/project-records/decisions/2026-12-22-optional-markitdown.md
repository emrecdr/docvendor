---
title: "Convert downloaded Office and PDF files locally with MarkItDown, as the optional extra docvendor[office]"
status: accepted
date: 2026-12-22
applies_to:
  - "src/docvendor/adapters/sources/local/office*.py"
  - "src/docvendor/adapters/sources/local/powerpoint_checks.py"
  - "src/docvendor/adapters/sources/local/word_*.py"
  - "pyproject.toml"
rejected:
  - "MarkItDown as a normal dependency - it adds 20 packages and about 140 MB, and a sync does not use them"
  - "Plain MarkItDown without a repair of the Word file - merged cells move values into the wrong column"
  - "SharePoint connector with Microsoft Graph - it needs an app registration and admin approval, for about 12 documents"
revisit_when: "MarkItDown (0.1.10 now) keeps merged Word cells in the right column, or stops loading ONNX Runtime"
supersedes: []
superseded_by:
---

## Context

Documents move from SharePoint to a repository. They are Word, PowerPoint and PDF files. A conversion that loses content without a message is the worst result.

## Decision

`docvendor fetch` converts a downloaded file on the computer of the user. `--source-url` records the address of the original. docvendor repairs the Word file first, converts it with MarkItDown, and compares the words of the file with the result. The report lists what was lost.

MarkItDown is an optional extra. Without it, `fetch` says how to install it.

MarkItDown loads ONNX Runtime, which sends usage data to Microsoft by default. docvendor sets `ORT_DISABLE_TELEMETRY=1` before it loads. Then ONNX Runtime created no device id and no event database in a test with an empty home folder.

## Alternatives

A normal dependency was considered only. The numbers come from `uv export` and the installed files on macOS.

Plain MarkItDown was tried on public test files. It also drops the text of fields, such as figure numbers, and spaces in bold.

The connector was considered only. Other converters were not compared.

## Consequences

Nobody needs access rights for SharePoint in docvendor. A person downloads each file by hand. The Word repair is our own code, and a new MarkItDown version can change what it needs. The tests convert real files, so they show such a change. The word check does not cover PDF files.

## Updates

- 2026-12-29: Since version 0.6.0, the word check covers PDF files too: a second program reads their text. Since version 0.9.0, the browser of the user can download the file from SharePoint, see decision `2026-12-29-sharepoint-own-browser-profile`. The connector with Microsoft Graph stays rejected.
