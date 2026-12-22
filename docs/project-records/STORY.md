# Project story

<!--
How the project got here. Add one entry when a milestone closes, the direction changes or a phase is abandoned.
Not for each pull request. At most ten lines for each entry. Newest entry last. Link to records, do not repeat them.

Format:
  YYYY-MM-DD: milestone name (commit)       <- write this line as a level-two heading
  - Where we stood:
  - What we set out to do:
  - What happened:
  - What changed our mind:                  <- link the decisions, incidents and lessons
  - Where we stand now:
-->

## 2026-12-22: project records added
- Where we stood: the project works, and its history is in Git and in `CLAUDE.md`.
- What we set out to do: keep decisions, rejected options and lessons where every coding agent finds them.
- What happened: the records system was added. See decision `2026-12-22-project-records`.
- Where we stand now: the path up to today is not recorded yet.

## 2026-12-22: one document at a time
- Where we stood: a sync copied whole sets of documents. Nobody saw what a conversion lost.
- What we set out to do: save one document with its origin and a report, for the migration of documents to a repository.
- What happened: docvendor runs on Windows too. `docvendor fetch` reads Confluence, Azure DevOps, and Word, PowerPoint and PDF files.
- What changed our mind: SharePoint gets no connector. See decision `2026-12-22-optional-markitdown`.
- Where we stand now: it is tested with public documents and pages, not yet with a real migration.
