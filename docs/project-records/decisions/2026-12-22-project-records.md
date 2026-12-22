---
title: "Keep project records in docs/project-records with one small checker"
status: accepted
date: 2026-12-22
applies_to:
  - "docs/project-records/**"
rejected:
  - "devt plugin - too heavy and too complex for this purpose"
  - "Record files spread over docs/ and scripts/ - they mix with the project's own documents and scripts"
revisit_when: "After two months of use, nobody can name a case where a record changed what an agent did"
supersedes: []
superseded_by:
---

## Context

AI agents write most of the code. A new session does not know why earlier choices were made. It can then propose a rejected option again. GitHub Copilot, Gemini and Claude must all follow the same rules.

## Decision

Vision, hard rules, story, decisions, incidents and lessons live in `docs/project-records/`. `AGENTS.md` tells every agent when to read and write them. One Python script without dependencies checks the format, and shows the records for a path or a name.

`CLAUDE.md` stays the place for commands, architecture and working rules. The records link to it and do not copy it.

## Alternatives

The `devt` plugin was used in earlier projects. It has many agents, workflows and a search database.

Files spread over `docs/` and `scripts/` were considered only.

## Consequences

Agents find earlier decisions and rejected options before they plan. Each important choice costs one short file, or two lines in a commit message. A person must read and accept each decision. If nobody reads the records, they become noise: then remove the folder.
