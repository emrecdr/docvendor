# AGENTS.md

`CLAUDE.md` holds the commands and the rules of this repository, for every agent. Read it first.

## Project records

The records under `docs/project-records/` say why this project is the way it is.

Before you plan or change code:
- Read `docs/project-records/HARD_RULES.md`. Stop and ask when the task conflicts with a hard rule or an accepted decision.
- Run `python3 docs/project-records/tools/records.py for PATH...` on the files you expect to touch. It prints the decisions, rejected options and lessons that govern them.
- Before you suggest a library, a service or a pattern, run the same command with its name, for example `for redis`. A rejected option can come back in another folder.
- Treat records as limits on how you do the task. They do not add work to it.
- Do not propose an option marked `rejected`, unless its `revisit_when` condition is now true. Say so and ask.
- Trust the code when a document describes the current behaviour wrongly. Report the difference.
- Follow hard rules and accepted decisions even where existing code breaks them. Report that code.

Record a choice when you make it, not at the end:
- A choice that is hard to reverse, crosses modules, or brings in a framework, a data store or an external service: use the `record-decision` skill.
- A smaller choice that someone could question later, such as an ordinary library: write it in the pull request description, or in the commit message when there is no pull request.
  `Decision: retry webhooks five times`
  `Rejected: endless retry - one bad payload blocked the queue`
- Code that looks wrong but is intentional: write the reason in a comment at that line.
- Production broke, or an approach failed after real effort: use the `record-problem` skill. Your own memory is not enough: other tools cannot read it.
- A module boundary, an external system or a main data flow changed: update `docs/project-records/ARCHITECTURE.md` in the same change.

The skills are in `.github/skills/`. When your tool does not list them, read `.github/skills/NAME/SKILL.md` and follow it.

Rules for every record:
- Write only what the session, the code or the user supports. Write "not recorded" when nobody knows the reason. Never invent one.
- Write drafts. A human accepts them. Change `docs/project-records/HARD_RULES.md` or set a final status only when the user tells you to.
- Never put secrets or personal data in a record.
- Never delete, skip or weaken a test to make a check pass. Ask first when the test names a hard rule or a record.
- Run `python3 docs/project-records/tools/records.py check` before you finish.

On Windows, use `python` instead of `python3`.
