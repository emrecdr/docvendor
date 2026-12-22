# Vision

<!-- One page. Written once by a human. When the purpose changes, change it here and tell the reason in STORY.md. -->

## Why this project exists

`docvendor` copies documents from Confluence, Azure DevOps and local folders into a repository as clean Markdown. AI coding agents are the main readers. It exports a document only when the source changed.

Not recorded yet: the problem behind it, who has it, and what they did before.

## What success looks like

Not recorded yet.

## What we will not build

- A server, a daemon or a webhook listener: a batch command is enough.
- Sync back to the source: the source stays the single source of truth.
- A database: `metadata.yaml` holds the state.
- Automatic Git commits: a pipeline can do them.

## Where it came from

The original specification is `docs/gemini-code-1796981350689.md`. Its working name was `confluence-sync`.

Not recorded yet: the event that started the project.
