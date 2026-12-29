# Architecture

<!-- The system as it is now, not how it got here. Change it in the pull request that changes a boundary.
Stop at the container level. Do not describe classes, functions or columns: the code does that better.
Does a design document exist already? Link to it, and delete each section below that it covers. -->

`CLAUDE.md`, section "Architecture & Shared Helpers", describes the layers, the sync pipeline and the shared helpers. This file does not repeat it.

## Context

```mermaid
flowchart LR
    sources["Confluence, Azure DevOps, local folders"] -->|"changed documents"| tool["docvendor"]
    person(["Developer or pipeline"]) -->|"sources.yaml"| tool
    tool -->|"Markdown and metadata.yaml"| repo[("Repository")]
    repo --> agent["Coding agents"]
    person -->|"docvendor fetch: one URL or one downloaded Office or PDF file"| tool
    tool -->|"Markdown, conversion report and provenance.json"| folder[("Folder of one migration")]
    sharepoint["SharePoint"] -->|"one file"| browser["Edge or Chrome, in a profile of its own"]
    person -->|"signs in once"| browser
    browser -->|"downloaded file"| tool
    folder -->|"docvendor status: provenance.json, to check the original again"| tool
```
