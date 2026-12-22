---
name: audit-records
description: Compares the project records with the code and adds the milestone entry to the project story. Use at the end of a milestone or release, once a month, or when the user asks whether the documentation is still true. Run it in a new session, not in the session that wrote the code.
---

# Audit the records

Report problems with evidence. Do not rewrite documents to look current.

1. Run `python3 docs/project-records/tools/records.py check --strict`. Each warning is a finding.
2. Find the last entry in `docs/project-records/STORY.md`. Read `git log --stat` from its commit to now.
3. For `docs/project-records/ARCHITECTURE.md`, check each claim against the code. Quote the file that proves or disproves it.
4. For each accepted decision, check three things. Does the code still follow it? Is its `revisit_when` condition now true? Is `applies_to` so wide that the decision appears for files it does not govern?
5. For each active lesson, choose one: keep it, replace it with a test or a lint rule and retire it, or retire it because it no longer applies.
6. For each hard rule marked `review`, look for one real violation and ask whether a check is now possible.
7. Look for large changes in the log that have no decision. List them. Ask the user for the reasons. Do not guess them.
8. Draft one entry for `docs/project-records/STORY.md` in the format shown at the top of that file.
9. Give the user a table with the document, the problem, the evidence and the proposed fix. Apply only the fixes they approve, in a separate pull request or commit.
