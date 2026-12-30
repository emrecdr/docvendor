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

## 2026-12-23: the first releases (v0.1.0 and v0.1.1)
- Where we stood: a sync did not see a deleted attachment, and it did not report what a conversion lost.
- What we set out to do: prove that each copy equals its source, and give teams a version that they can install.
- What happened: the sync now compares attachments and settings, reports losses, checks without a network, and deletes old files on request. Both releases have the MIT licence.
- What changed our mind: a test with public pages of real servers found broken links that the offline tests did not show. See decisions `2026-12-23-metadata-attachments-settings` and `2026-12-23-mit-licence`.
- Where we stand now: a real sign-in, Confluence Cloud and linked pages of an Azure DevOps wiki are not tested yet.

## 2026-12-23: ready for the first migration (v0.2.0)
- Where we stood: nobody could try a sign-in without a manifest. A copy of an Azure DevOps file had no images.
- What we set out to do: build the requests of the first migration that have a clear benefit now.
- What happened: `docvendor ping`, titles from the document, images of Azure DevOps files, sensitivity labels, and `status --files`. The [design](../superpowers/specs/2026-12-23-ping-and-migration-design.md) says what waits.
- What changed our mind: a public Azure DevOps organization accepts a wrong token for `connectionData`, so `ping` lists the repositories.
- Where we stand now: a successful sign-in with a real account is not tested yet.

## 2026-12-23: company certificates and visible steps (v0.3.0)
- Where we stood: on a computer with a company certificate, `docvendor fetch` ran for minutes without a message.
- What we set out to do: make Confluence work there without an option, and show what docvendor does.
- What happened: docvendor and `cme` trust the certificates of the computer by default. Each step is visible, and `--quiet` hides it.
- What changed our mind: `--use-system-ca` never reached `cme`, and the library of `cme` tries again for ever when it does not trust a certificate. `run_cme.py` now starts `cme` with a limit.
- Where we stand now: it is tested with a local HTTPS server, not yet on the computer that had the problem.

## 2026-12-24: one bad document no longer stops a sync (v0.4.0)
- Where we stood: an impossible date in one document stopped the complete sync without the name of the file.
- What we set out to do: build the most important points of a read-only audit of the code and the product.
- What happened: an unexpected error fails only its document, and a locked file is tried again. docvendor warns about HTML comments, which only an agent sees.
- What changed our mind: own rules for what is code missed hidden comments in three ways, so a real Markdown parser counts them now.
- Where we stand now: the company certificate, a real sign-in and Confluence Cloud are still not tested.

## 2026-12-24: Excel files (v0.5.0)
- Where we stood: `docvendor fetch` refused an Excel file, and MarkItDown writes `NaN` for each empty cell.
- What we set out to do: convert `.xlsx` files without a silent loss and without a new package.
- What happened: an own small reader, tested with public files against the export of LibreOffice. The report names what a table cannot show.
- What changed our mind: the public files hardly use formats such as `0.0,,"M"`. The code review found those faults by reading the rules, not by comparing files. A check of its fixes showed that the cleanup of invisible characters could undo an escape, also in Word, PowerPoint and PDF files. That is corrected too.
- Where we stand now: it is not tested yet on Windows by hand, or with files of the migration.

## 2026-12-29: typed text stays text (v0.5.1)
- Where we stood: Word saves one sentence in several pieces. `![a]` and `(address)` in two pieces became a live image, and a `|` moved values into a wrong column.
- What we set out to do: keep every typed mark of a Word, PowerPoint or PDF file as text.
- What happened: each typed mark gets a stand-in before the conversion, and the escape sees the final text. The converter of Word files gets only the parts that docvendor repaired. The exporter `cme` 5.10.1 works on Confluence Cloud sites without the old API.
- What changed our mind: an escape before the conversion must guess what will stand between two texts. Each check found one more special case, so the mechanism was replaced instead of extended.
- Where we stand now: code between two typed lines of three backticks still shows some backslashes. Windows is tested only by the automatic tests.

## 2026-12-29: a conversion says what it lost (v0.6.0)
- Where we stood: a review of the project found losses without a message. A formula lost a backslash, white text became normal text, and a PDF had only a fixed note.
- What we set out to do: repair what has a clear correct result, and name the rest in the report.
- What happened: the report compares numbers, headings, tables and links too, and it compares a PDF with a second program. It names text that only an AI agent sees. The sync names images that were not saved, and files that agents follow as instructions.
- What changed our mind: public files decided each rule. The first rule for white text in a PDF warned about normal files, because 1 means full ink in some colour spaces. The review before the release then found ways to hide text from each check, so each one has a test now.
- Where we stand now: it is not tested yet with files of the migration.

## 2026-12-29: Python 3.14 and a longer waiting time (v0.7.0)
- Where we stood: docvendor used Python 3.13, and new packages had a waiting time of three days.
- What we set out to do: use Python 3.14, and give others more time to find a harmful package version.
- What happened: Python 3.14 is the minimum, and new packages wait 12 days. Only the style of the code changed.
- What changed our mind: the waiting time blocks the exporter `cme` 5.10.1 until 4 January 2027, so 5.9.0 is the minimum again. New installations take 5.10.1 by themselves after that day.
- Where we stand now: after the release, the waiting time became 10 days, which allows 5.10.1 from 2 January 2027. Until then, a page from a Confluence Cloud site without the old API is `FAILED`. The test on Windows with a company certificate is still open.

## 2026-12-29: a folder for a quick fetch, and a clear error (v0.8.0)
- Where we stood: `docvendor fetch` stopped without `--out`. A page that `cme` could not read gave an error without a reason.
- What we set out to do: make a quick fetch possible without a folder name, and name the cause of a failed export.
- What happened: without `--out`, docvendor suggests a folder in the data folder of the user and asks. An error now has the HTTP answer that `cme` hides, and HTTP 410 gives advice.
- What changed our mind: showing more text of `cme` was not enough, because it prints the same words for each HTTP error. So `run_cme.py` writes the answer.
- Where we stand now: an AI agent or a pipeline cannot answer a question, so it still needs `--out`. The test on Windows with a company certificate is still open.

## 2026-12-29: documents from SharePoint, and hidden Excel sheets (v0.9.0)
- Where we stood: a SharePoint document needed a download by hand. Hidden sheets of an Excel file were in the result without a question.
- What we set out to do: download from SharePoint with the access that the user already has, without the IT department. Ask before private sheets get into a Markdown file.
- What happened: Edge downloads the file in a profile that only docvendor uses, after one sign-in in a window. `fetch` names the hidden sheets and asks, and it marks them in the result.
- What changed our mind: each kind of token needs an approval by an administrator, so the browser is the only way that needs nobody else. The review before the release found an address that opened another website in the signed-in browser. It also found that a killed docvendor left the browser open, which blocked each later download. A test with the real Edge on Windows then showed that it forgot a new sign-in when docvendor stopped it too early.
- Where we stand now: the profile, the sign-in and a download by hand work on the Windows computer of the user. The download addresses are not tested on a real SharePoint yet.

## 2026-12-29: Edge that starts itself again (v0.9.1)
- Where we stood: on the first use with a real SharePoint, docvendor stopped with "Edge saved no file".
- What we set out to do: find the cause without access to the computer of the user.
- What happened: Windows can mark a program that is new on the computer. Edge then starts itself again without the mark, and docvendor watched the old process. On Windows computers of GitHub, this gave the same error. One option of Edge stops this. The error now names which of three things happened.
- What changed our mind: the test with the real Edge passed on the computers of GitHub, because the Windows service that sets the mark does not run there. The test sets the mark itself now.
- Where we stand now: a setting of the company can still send each download to another folder. docvendor says so, and the user gives the file to `fetch`. The user has not confirmed the cause or a complete download from a real SharePoint yet.

## 2026-12-30: the first real SharePoint document (v0.9.2)
- Where we stood: version 0.9.1 downloaded a document from the SharePoint of the user, but reported `FAILED`. The file was in the Downloads folder.
- What we set out to do: find such a file, without a search in a folder that belongs to the user.
- What happened: Edge records where it saves each download. docvendor now reads this record in its own profile, and uses a copy of the file. On Windows computers of GitHub with the setting of a company, it found each file.
- What changed our mind: the record gives the exact place, so docvendor does not guess. See the updates of decision `2026-12-29-sharepoint-own-browser-profile`.
- Where we stand now: the user has not tried this version yet. Each `fetch` leaves one more file in the folder that the company selects.
