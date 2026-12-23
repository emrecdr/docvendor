---
title: "Publish docvendor under the MIT licence"
status: accepted
date: 2026-12-23
applies_to:
  - "LICENSE"
  - "pyproject.toml"
rejected:
  - "Apache-2.0 - its patent clause has no use that anybody named, and its text and rules are longer"
  - "No licence - the repository is public, but others have no clear right to use the code"
revisit_when: "Somebody outside the project contributes code, or a user needs a patent clause"
supersedes: []
superseded_by:
---

## Context

The repository on GitHub is public. Without a licence, nobody else has a clear right to use, change or share the code. All commits have one author. docvendor contains no code of another project, and it installs its dependencies as separate packages. Their licences allow this use.

## Decision

docvendor uses the MIT licence from version 0.1.0. It is short and well known, and many of the dependencies use it too.

## Alternatives

Apache-2.0 was considered only. It gives users a patent licence, and it asks them to mark the files that they changed.

No licence was the state before.

## Consequences

Everybody can use, change and sell the code when they keep the licence text. Nobody gets a warranty. A later change of the licence covers only new versions: who has a copy under MIT keeps the rights to it.
