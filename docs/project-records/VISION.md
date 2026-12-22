# Vision

<!-- One page. Written once by a human. When the purpose changes, change it here and tell the reason in STORY.md. -->

## Why this project exists

`docvendor` copies documents from Confluence, Azure DevOps and local folders into a repository as clean Markdown. AI coding agents are the main readers. It exports a document only when the source changed.

The problem: the documents of a team are spread over Confluence pages, Azure DevOps repositories and local folders. A copy in the repository goes out of date quickly.

Who has it: teams whose engineers and coding assistants work in one repository.

What they did before: they kept the copies up to date by hand, which causes errors.

Sources: the original specification, section 1.1, and `README.md`, section "Why Use docvendor".

## What success looks like

- Every copy in a repository equals its source. `docvendor --check` proves it in a pipeline.
- No conversion loses content silently. It reports everything that it lost or changed.

## What we will not build

- A server, a daemon or a webhook listener: a batch command is enough.
- Sync back to the source: the source stays the single source of truth.
- A database: `metadata.yaml` holds the state.
- Automatic Git commits: a pipeline can do them.

## Where it came from

The original specification is `docs/gemini-code-1796981350689.md`. Its working name was `confluence-sync`.

Not recorded yet: the event that started the project.
