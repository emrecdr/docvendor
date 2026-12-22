---
name: record-problem
description: Records a production incident or a development lesson so that nobody repeats it. Use when production broke, data was lost or exposed, a release was rolled back, an approach was abandoned after real effort, or the same mistake was corrected twice. Also use for "postmortem", "incident report", "lessons learned" and "write down what we tried".
---

# Record a problem

## Choose the form

- Real users or production data were affected: `python3 docs/project-records/tools/records.py new incident SHORT-SLUG`
- It cost time in development only: first ask whether a test, a type or a lint rule can catch it.
  - Yes: write that check. Its failure message must say what to do instead. You need no record.
  - No, or the reason would still be lost: `python3 docs/project-records/tools/records.py new lesson SHORT-SLUG`
- The user corrected the same habit twice, and it is not tied to a path: propose a lint rule, or one line for `AGENTS.md`. You need no record.
- The work went as planned, or the lesson is general advice: write nothing.

## Write it

1. Replace every TODO. `rule` is the line that later sessions see. Make it an instruction.
2. Use evidence: logs, error text, commits, times in UTC. Link long logs. Do not paste them.
3. Name systems and steps, not people. Never include secrets, personal data or customer records.
4. For an incident, separate the trigger from the contributing factors. You may draft the impact and the timeline. Mark factors that you infer as "unconfirmed" and ask the user about them.
5. Each action needs an owner and an issue link. At least one action must prevent or detect a repeat.
6. If this class of failure must never return, propose a hard rule to the user. Do not add it yourself.
7. Run `python3 docs/project-records/tools/records.py check`. Leave `status: draft` and ask the user to review it.
