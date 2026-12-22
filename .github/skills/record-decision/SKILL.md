---
name: record-decision
description: Records a technical decision and the alternatives that lost. Use after choosing between real alternatives when the choice is hard to reverse, crosses modules, brings in a framework, a data store or an external service, or changes a schema, a public interface, security or infrastructure. Also use when the user says "record this decision", "write an ADR" or "why did we reject this".
---

# Record a decision

Write a record only when all of this is true:
- It names one specific choice, and a reader knows what to do.
- It will still matter in three months.
- The code or the framework documentation does not already show it.

If not, write `Decision:` and `Rejected:` lines in the pull request or the commit message, or nothing.

1. Run `python3 docs/project-records/tools/records.py for PATH... NAME...` on the affected paths and the names of the options. If an accepted decision already covers the choice, stop: follow it, or supersede it in step 5.
2. Run `python3 docs/project-records/tools/records.py new decision SHORT-SLUG`. It prints the new file.
3. Replace every TODO.
   - `applies_to`: the narrowest paths that the decision governs. It controls who sees the record.
   - `rejected`: one line for each option, as `option - reason`. This line is what later sessions see, so put the concrete reason here. Use the common name of the option, because later sessions search for it.
   - `revisit_when`: a fact that someone can check, not "if needs change". When a limit of a tool decided the choice, name the tool and its version.
   - For each alternative, say "tried" or "considered only". For a tried one, give the error, the measurement or the commit.
4. Take reasons only from this session, the code, or the user. Look in the code and the existing records before you ask. Ask one question at a time, and give your recommendation with it. If nobody knows, write "not recorded".
5. To replace an accepted decision, list the old file name without `.md` under `supersedes`. When the user accepts the new one, set the old one to `status: superseded` and fill `superseded_by`. Do not touch its reasoning.
6. If a test or a lint rule can enforce the decision, add it, and name the record in its failure message.
7. Keep the record under one page. Run `python3 docs/project-records/tools/records.py check`.
8. Leave `status: proposed`. Show the user the decision, the rejected options, the worst consequence and the strongest argument against the decision in a few lines, and ask them to accept or reject it. Use everyday words that make sense without opening a file. Change the status only after they answer. If nobody can answer now, put these points in the pull request description.
