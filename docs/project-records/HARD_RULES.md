# Hard rules

<!--
Rules that must never break. Only a human changes this file.
Start with three to five. A preference is not a hard rule.
Other texts call them invariants.
"Enforced by" names a file in backticks, and that file must contain the ID. If no check is possible, write: review - who checks it, and when.
Never delete an entry. Add "- Status: retired, REASON" to it.

Example:
  RULE-001: Webhooks are idempotent
  - Rule: A repeated webhook MUST change nothing.
  - Why: The payment provider sends duplicates. See docs/project-records/incidents/2026-03-02-double-refund.md.
  - Enforced by: `tests/test_webhook.py`
Write the ID line as a level-two heading.
-->

## RULE-001: Inner layers never import outer layers
- Rule: `domain/` and `application/` MUST NOT import adapters, the command line or infrastructure packages.
- Why: The rules must be testable without a network, and a new source must not change them.
- Enforced by: `tests/test_architecture.py`

## RULE-002: Credentials go only to the configured host
- Rule: docvendor MUST refuse a URL on another host before it sends a credential.
- Why: A manifest or an agent can name any URL. A token for our organization must not reach another server.
- Enforced by: `tests/test_cli.py`

## RULE-003: A local change is never overwritten without a decision
- Rule: A sync MUST report a file that was edited by hand as drift. Only `--force` or a change at the source may replace it.
- Why: Generated files live next to hand-written work, and lost edits cannot be found again.
- Enforced by: `tests/domain/test_change_detection.py`

## RULE-004: Every change works on Windows and Linux
- Rule: The full test suite MUST pass on Windows and on Linux.
- Why: The engineers who use it work on Windows, and the pipelines run on Linux.
- Enforced by: `.github/workflows/ci.yml`
