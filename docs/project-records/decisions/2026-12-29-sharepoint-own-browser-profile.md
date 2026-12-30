---
title: "Download SharePoint files with the installed Edge or Chrome, in a browser profile that only docvendor uses"
status: accepted
date: 2026-12-29
applies_to:
  - "src/docvendor/adapters/sources/local/browser.py"
  - "src/docvendor/adapters/sources/local/run_browser.py"
  - "src/docvendor/adapters/sources/local/sharepoint.py"
rejected:
  - "Microsoft Graph with an own registered app - Microsoft's default rule lets no user approve Files.Read.All or Sites.Read.All, and the user wants no help from the IT department"
  - "Azure CLI token (az) - it has no permission for files or sites"
  - "AllSites.Read permission of SharePoint - it is not on Microsoft's block list, but it goes around the purpose of that rule"
  - "App identity of a Microsoft program, or a copy of the browser cookies - attackers do the same, and it goes around the protection of the company"
  - "Normal browser and the Downloads folder - docvendor must guess which file is the right one, and an agent cannot use it"
  - "Synchronized OneDrive folder found from the address - many links hide the path, and the registry data about the folders is not reliable"
  - "Playwright - a new dependency; the browser needs only a settings file and one option to save a file without a window"
revisit_when: "The company registers an app for docvendor that can read SharePoint files, or Edge stops saving files with --headless=new"
supersedes: []
superseded_by:
---

## Context

The user migrates documents from SharePoint and has access to them in the browser. No other department shall be involved. SharePoint has no personal access tokens. The decision `2026-12-22-optional-markitdown` rejected a connector with Microsoft Graph, and that stays so.

RULE-002 says that credentials go only to the configured host. Here docvendor has no credential: the browser holds the sign-in and sends it only to its own site.

## Decision

`docvendor fetch <SharePoint URL>` starts the installed Edge, or Chrome, with its own profile folder and its own download folder. The first time, the browser has a window, and the person signs in. Later it runs without a window. The downloaded file is then converted like every other downloaded file, so the format of the records does not change.

docvendor builds the address of the download itself and refuses every address that is not one document. It never reads the sign-in. `docvendor sign-out` deletes the profile.

## Alternatives

All options were considered only, except these:

- Synchronized folder: tried with a simulated folder. `fetch <file> --source-url` and `status --files` already work with it, so it needs no new code.
- Own profile: tried with the installed Edge and Chrome on macOS and a local server with a sign-in. The file came without a window after one sign-in. In one of the first runs, Edge forgot the sign-in after it was closed within a few seconds.

## Consequences

The profile folder contains a sign-in, so it needs the same care as the normal browser profile. Only the user can read it.

Microsoft does not document the form of the download addresses. When one changes, the window opens and the person clicks Download.

The company can block downloads, a second profile or a browser without a window. docvendor then reports the failure and does not go around it.

On 2026-12-29, the user opened a document with a second Edge profile on the Windows computer of the company, signed in, and downloaded it by hand. Not tested on a real SharePoint: the download addresses that docvendor builds. Several guides use the same addresses for a file and for the Office viewer. The sources disagree if a sharing link starts a download.

## Updates

- 2026-12-29: On Windows, the installed Edge was tried on the computers of GitHub, with a window and a local server. When docvendor stopped it after 10 seconds, Edge forgot the sign-in in one of three rounds. With 40 seconds, it kept the sign-in in all eight rounds. A second request to close did not make Edge faster.
- 2026-12-29: On the computer of the user, version 0.9.0 stopped with "Edge saved no file". The cause there is likely, but not confirmed. On three Windows computers of GitHub, Edge started itself again in each of 12 tries when `__COMPAT_LAYER` was set, as Windows can do for a program that is new on the computer. With the option `--edge-skip-compat-layer-relaunch`, it did not in 12 tries. With the policy `DownloadDirectory`, Edge saved the file in the folder of the policy, and docvendor did not find it.
- 2026-12-30: On the computer of the user, version 0.9.1 opened Edge, and Edge saved the document from the real SharePoint in the Downloads folder. docvendor reported an error, because it looked only in its own folder. The likely reason is the policy `DownloadDirectory`, which has priority over the settings of a profile. A second profile, which a sign-in can add in the same folder, is also possible: docvendor gave its settings only to the first one, and now gives them to each. docvendor now also reads the place of the file from the record of downloads in its own profile (`History`), and copies the file. This is not the rejected option "Normal browser and the Downloads folder": docvendor does not guess, and the profile stays its own. The record contains no sign-in. The file in the other folder stays there, because the folder belongs to the user. Tried with this policy on two Windows computers of GitHub, with Edge and Chrome, with and without a window, and with the policy `SavingBrowserHistoryDisabled` for Edge: docvendor found the file in all 48 tries. Edge recorded a complete download within 3 seconds, and Chrome within about 11. When docvendor closed a browser without a window earlier, the record stayed empty (measured on macOS), so a second look after that finds nothing. A download that still runs is not in the record, so without a window docvendor waits only 30 seconds for it.
