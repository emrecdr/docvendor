---
title: "metadata.yaml records a hash of the attachments and the settings of each document"
status: accepted
date: 2026-12-23
applies_to:
  - "src/docvendor/adapters/state_yaml.py"
  - "src/docvendor/domain/change_detection.py"
rejected:
  - "version 2 of metadata.yaml with a migration - more code, and an older docvendor stops in the same way"
  - "one hash for the text and the attachments in content_sha256 - every document of an older version would look edited"
  - "accept unknown fields in metadata.yaml - an older docvendor would drop the new fields when it saves the file"
revisit_when: "metadata.yaml needs a change that an optional field cannot hold"
supersedes: []
superseded_by:
---

## Context

`docvendor --check` must prove that every copy equals its source. In a test it reported success after an image was deleted or changed, and after `provenance_frontmatter` or `attachments_export` changed in `sources.yaml`.

## Decision

Each record has two more optional fields. `assets_sha256` is one hash of the names and the content of all attachments. `settings` is a readable text with the settings that change the output.

The sync compares them only when the record has them. A record of an older version gets them at its next export. A local edit comes before every other reason to export, because RULE-003 lets only a change at the source replace an edit.

## Alternatives

All three were considered only.

## Consequences

An older docvendor stops with exit code 2 when it reads the new fields. This was tried with the commit before this change. So a team must update docvendor on every computer and pipeline that uses the same `metadata.yaml`. The error names the fields, but not the reason.

A check now reads all attachments of a document. A text attachment, such as an SVG file, counts as edited when Git changes its line endings on Windows. The README gives the `.gitattributes` line that stops this.
