#!/usr/bin/env python3
"""Proves that records.py stops the failures it exists for. Each test uses a throwaway repository."""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
HOME = "docs/project-records"
TOOL = HOME + "/tools/records.py"
RULES = HOME + "/HARD_RULES.md"
GATE_PATHS = HOME + "/tools/gate-paths.txt"
FIRST = HOME + "/decisions/2026-01-01-use-postgres.md"
NEXT = HOME + "/decisions/2026-02-01-use-sqlite.md"
DECISION = """---
title: "Use Postgres"
status: accepted
date: 2026-01-01
applies_to:
  - "src/orders/**"
rejected:
  - "DynamoDB - no joins, tried in a spike"
revisit_when: "Orders need offline writes"
supersedes: []
superseded_by:
---

## Context

Orders need joins.

## Decision

We use Postgres.

## Alternatives

DynamoDB, tried.

## Consequences

One more server.
"""
HARD_RULES = """# Hard rules

## RULE-001: Webhooks are idempotent
- Rule: A repeated webhook changes nothing.
- Why: The provider sends duplicates.
- Enforced by: `tests/test_webhook.py`
"""


class DocsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        shutil.copytree(SOURCE / "templates", self.root / HOME / "tools/templates")
        self.write(TOOL, (SOURCE / "records.py").read_text(encoding="utf-8"))
        self.write(FIRST, DECISION)
        self.write(RULES, HARD_RULES)
        self.write(GATE_PATHS, "# gated\npackage.json\nmigrations/**\n")
        self.write("tests/test_webhook.py", "# guards RULE-001\n")
        self.write("src/orders/api.py", "x = 1\n")
        self.git("init", "-q", "-b", "main")
        self.commit("base")
        self.git("switch", "-q", "-c", "work")

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        # Exact bytes: Windows would turn each line end into two characters.
        file.write_bytes(text.encode("utf-8"))

    def edit(self, path, old, new):
        text = (self.root / path).read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.write(path, text.replace(old, new))

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def docs(self, *args, stdin="", **variables):
        env = dict({key: value for key, value in os.environ.items() if key != "PR_BODY"}, **variables)
        done = subprocess.run([sys.executable, TOOL, *args], cwd=self.root, input=stdin,
                              capture_output=True, encoding="utf-8", env=env)
        self.assertNotIn("Traceback", done.stderr)
        return done.returncode, done.stdout + done.stderr

    def assertCheck(self, code, text="", *args):
        got, output = self.docs("check", "--base", "main", *args)
        self.assertEqual(code, got, output)
        self.assertIn(text, output)

    def hook(self, name, session="s1", **event):
        code, output = self.docs("hook", stdin=json.dumps(dict(event, hook_event_name=name, session_id=session)))
        self.assertEqual(0, code, output)
        return json.loads(output) if output.strip() else {}

    def tool(self, event, given, session="s1", name="Edit"):
        if isinstance(given, dict):
            given = {key: value.replace("{}", str(self.root)) for key, value in given.items()}
        return self.hook(event, session, tool_name=name, tool_input=given, cwd=str(self.root))

    # --- check: records

    def test_valid_records_pass(self):
        self.assertCheck(0, "passed")

    def test_accepted_reasoning_is_frozen(self):
        self.edit(FIRST, "We use Postgres.", "We use MySQL.")
        self.assertCheck(1, "reasoning changed after acceptance")

    def test_rejected_options_are_frozen(self):
        self.edit(FIRST, "no joins, tried in a spike", "too expensive")
        self.assertCheck(1, "field 'rejected' changed after acceptance")

    def test_dated_note_and_moved_path_are_allowed(self):
        self.edit(FIRST, "One more server.\n", "One more server.\n\n## Updates\n\n2026-03-01: now v18.\n")
        self.edit(FIRST, "src/orders/**", "src/**")
        self.assertCheck(0)

    def test_finished_record_cannot_be_deleted(self):
        (self.root / FIRST).unlink()
        self.assertCheck(1, "deleted, renamed or broken")

    def test_finished_record_cannot_return_to_draft(self):
        self.edit(FIRST, "status: accepted", "status: proposed")
        self.assertCheck(1, "went back to 'proposed'")

    def test_unknown_status_is_refused(self):
        self.write(NEXT, DECISION.replace("2026-01-01", "2026-02-01").replace("accepted", "banana"))
        self.assertCheck(1, "status 'banana'")

    def test_missing_field_is_refused(self):
        self.write(NEXT, re.sub(r"rejected:\n.*\n", "", DECISION.replace("2026-01-01", "2026-02-01")))
        self.assertCheck(1, "field 'rejected' is missing")

    def test_file_without_frontmatter_is_refused(self):
        self.write(NEXT, "# notes\n")
        self.assertCheck(1, "no frontmatter block")

    def test_supersession_needs_both_sides(self):
        self.write(NEXT, DECISION.replace("2026-01-01", "2026-02-01").replace(
            "supersedes: []", "supersedes:\n  - 2026-01-01-use-postgres"))
        self.assertCheck(1, "must have status: superseded")
        self.edit(FIRST, "superseded_by:", "superseded_by: 2026-02-01-use-sqlite")
        self.assertCheck(1, "must have status: superseded")
        self.edit(FIRST, "status: accepted", "status: superseded")
        self.assertCheck(0)

    def test_new_record_is_a_valid_draft_and_cannot_be_accepted_with_todo(self):
        code, path = self.docs("new", "decision", "Use Redis")
        self.assertEqual(0, code, path)
        self.assertCheck(0)
        self.edit(path.strip(), "status: proposed", "status: accepted")
        self.assertCheck(1, "still contains TODO")

    def test_dead_path_warns_and_fails_in_strict_mode(self):
        self.edit(FIRST, "src/orders/**", "src/gone/**")
        self.assertCheck(0, "matches no file")
        self.assertCheck(1, "matches no file", "--strict")

    def test_old_draft_warns(self):
        self.write(NEXT, DECISION.replace("2026-01-01", "2026-02-01").replace("accepted", "proposed"))
        self.assertCheck(0, "still 'proposed'")

    def test_list_in_a_single_value_field_is_refused(self):
        self.edit(FIRST, "status: accepted", "status: superseded")
        self.edit(FIRST, "superseded_by:", "superseded_by:\n  - 2026-02-01-use-sqlite")
        self.assertCheck(1, "field 'superseded_by' must be one value on the same line")

    # --- check: format and size

    def test_headings_must_match_the_template(self):
        text = DECISION.replace("2026-01-01", "2026-02-01")
        for broken in (text.replace("## Context", "## Background"), text + "\n## Notes\n"):
            self.write(NEXT, broken)
            self.assertCheck(1, "headings must be exactly: Context, Decision, Alternatives, Consequences")

    def test_template_change_does_not_break_old_records(self):
        self.edit(HOME + "/tools/templates/decision.md", "## Consequences", "## Results")
        self.assertCheck(0)

    def test_record_has_a_size_limit(self):
        self.write(NEXT, DECISION.replace("2026-01-01", "2026-02-01") + "text " * 2000)
        self.assertCheck(1, "the limit is")

    def test_long_document_warns(self):
        self.write(HOME + "/ARCHITECTURE.md", "text " * 9999)
        self.assertCheck(0, "the target is")

    def test_stray_markdown_is_refused_but_existing_files_are_not(self):
        for path in ("docs/IMPLEMENTATION_SUMMARY.md", HOME + "/SUMMARY.md"):
            self.write(path, "# Summary\n")
            self.assertCheck(1, path + ": new Markdown file outside the agreed set")
        self.git("switch", "-q", "main")
        self.commit("file that predates the rule")
        self.git("switch", "-q", "work")
        self.git("merge", "-q", "main")
        self.write("src/orders/README.md", "# Orders\n")
        self.assertCheck(0)

    def test_markdown_with_a_non_ascii_name_is_refused(self):
        self.write("docs/\u00d6zet.md", "# Summary\n")
        self.assertCheck(1, "outside the agreed set")

    def test_output_is_utf8_when_the_terminal_is_not(self):
        self.edit(FIRST, "Use Postgres", "Use Postgres \u2192 orders")
        done = subprocess.run([sys.executable, TOOL, "list"], cwd=self.root, capture_output=True,
                              env=dict(os.environ, PYTHONIOENCODING="ascii", PYTHONUTF8="0"))
        self.assertIn("Postgres \u2192 orders", done.stdout.decode("utf-8"))

    def test_rejected_proposal_is_shown_as_one_and_may_name_paths_that_never_existed(self):
        self.write(NEXT, DECISION.replace("status: accepted", "status: rejected").replace("2026-01-01", "2026-02-01")
                   .replace("Use Postgres", "Use GraphQL").replace("src/orders/**", "src/graphql/**"))
        self.assertCheck(0, "passed", "--strict")
        output = self.docs("for", "src/graphql/api.py")[1]
        self.assertIn("REJECTED PROPOSAL", output)
        self.assertNotIn("DynamoDB", output)

    def test_severity_is_one_of_the_agreed_values(self):
        path = self.docs("new", "incident", "double-refund")[1].strip()
        self.assertCheck(0)
        self.edit(path, "TODO: high, medium or low", "banana")
        self.assertCheck(1, "severity 'banana'")

    def test_windows_line_endings_are_accepted(self):
        for path in (FIRST, RULES, GATE_PATHS, HOME + "/tools/templates/decision.md"):
            (self.root / path).write_bytes((self.root / path).read_bytes().replace(b"\n", b"\r\n"))
        self.assertCheck(0, "passed")
        self.assertIn("DynamoDB", self.docs("for", "src/orders/api.py")[1])

    def test_commit_hook_keeps_its_line_endings_on_windows(self):
        hook = HOME + "/tools/pre-commit"
        self.write(HOME + "/.gitattributes", (SOURCE.parent / ".gitattributes").read_text(encoding="utf-8"))
        self.write(hook, (SOURCE / "pre-commit").read_text(encoding="utf-8"))
        self.commit("add the hook")
        (self.root / hook).unlink()
        self.git("-c", "core.autocrlf=true", "checkout", "--", hook)
        self.assertNotIn(b"\r", (self.root / hook).read_bytes())

    def test_review_date_must_be_a_date(self):
        path = self.docs("new", "lesson", "cache-trap")[1].strip()
        text = (self.root / path).read_text(encoding="utf-8")
        self.write(path, re.sub(r"revisit_by: .*", "revisit_by: soon", text))
        self.assertCheck(1, "'soon' is not a date")

    def test_comment_after_a_quoted_value_is_ignored(self):
        self.edit(FIRST, '"src/orders/**"', '"src/orders/**" # the order module')
        self.assertIn("Use Postgres", self.docs("for", "src/orders/api.py")[1])

    def test_project_can_allow_more_markdown(self):
        self.write("site/guide.md", "# Guide\n")
        self.assertCheck(1, HOME + "/tools/allowed-markdown.txt")
        self.write(HOME + "/tools/allowed-markdown.txt", "# user documentation\nsite/**\n")
        self.assertCheck(0)

    def test_unfinished_living_document_warns(self):
        self.write(HOME + "/VISION.md", "# Vision\n\nTODO: the problem\n")
        self.assertCheck(0, "still contains TODO")
        self.assertCheck(1, "still contains TODO", "--strict")

    def test_story_that_falls_behind_the_project_warns(self):
        self.write(HOME + "/STORY.md", "# Project story\n\n<!--\n## 2026-01-01: an example\n-->\n")
        self.assertCheck(1, "no entry yet", "--strict")
        self.write(HOME + "/STORY.md", "# Project story\n\n## 2020-01-01: start (abc)\n")
        self.assertCheck(1, "last entry is from 2020-01-01", "--strict")
        self.write(HOME + "/STORY.md", "# Project story\n\n## {}: start (abc)\n".format(datetime.date.today()))
        self.assertCheck(0, "passed", "--strict")

    # --- check: hard rules

    def test_malformed_rule_heading_is_refused(self):
        self.write(RULES, HARD_RULES + "\n## RULE-002 - No raw SQL\n- Rule: x\n")
        self.assertCheck(1, "RULE-002 - No raw SQL")

    def test_guard_cannot_be_swapped_for_a_review(self):
        self.edit(RULES, "`tests/test_webhook.py`", "review - the team, each month")
        self.assertCheck(1, "lost its guard")
        self.write(RULES, HARD_RULES + "- Status: retired, provider removed\n")
        self.assertCheck(0)

    def test_guard_file_cannot_disappear(self):
        (self.root / "tests/test_webhook.py").unlink()
        self.assertCheck(1, "does not exist")

    def test_guard_must_name_the_hard_rule(self):
        self.write("tests/test_webhook.py", "# nothing\n")
        self.assertCheck(1, "does not mention RULE-001")

    def test_hard_rule_is_retired_not_removed(self):
        self.write(RULES, "# Hard rules\n")
        self.assertCheck(1, "was removed")
        self.write(RULES, HARD_RULES + "- Status: retired, provider removed\n")
        self.assertCheck(0)

    # --- gate

    def assertGate(self, code, **variables):
        got, output = self.docs("gate", "--base", "main", **variables)
        self.assertEqual(code, got, output)

    def test_gate_ignores_ordinary_files(self):
        self.write("src/orders/api.py", "x = 2\n")
        self.assertGate(0)

    def test_gate_needs_a_decision_and_accepts_each_form(self):
        self.write("migrations/deep/001.sql", "select 1;\n")
        self.assertGate(1)
        self.commit("Add table\n\nDecision: one table per tenant\nRejected: shared table - no row security")
        self.assertGate(0)

    def test_gate_accepts_a_decision_record(self):
        self.write("package.json", "{}\n")
        path = self.docs("new", "decision", "use-node")[1].strip()
        self.assertGate(1)
        self.edit(path, "status: proposed", "status: accepted")
        self.assertGate(0)

    def test_other_file_in_the_decisions_folder_does_not_open_the_gate(self):
        self.write("package.json", "{}\n")
        self.write(HOME + "/decisions/.gitkeep", "")
        self.assertGate(1)

    def test_note_in_an_old_decision_does_not_open_the_gate(self):
        self.write("package.json", "{}\n")
        self.write(FIRST, DECISION + "\n## Updates\n\n2026-05-01: a note\n")
        self.assertGate(1)

    def test_gate_accepts_a_stated_reason_but_not_an_empty_one(self):
        self.write("package.json", "{}\n")
        self.commit("Bump\n\nDocs-Impact:")
        self.assertGate(1)
        self.git("commit", "-q", "--amend", "-m", "Bump\n\nDocs-Impact: none, patch release")
        self.assertGate(0)

    def test_pull_request_description_replaces_commit_messages(self):
        self.write("package.json", "{}\n")
        self.commit("Bump\n\nDecision: use npm")
        self.assertGate(0)
        self.assertGate(1, PR_BODY="")
        self.assertGate(1, PR_BODY="## Decisions\r\n<!-- Example:\r\nDecision: retry five times\r\n-->\r\n")
        self.assertGate(0, PR_BODY="## Decisions\r\nDecision: use npm\r\nRejected: yarn - a second lock file\r\n")

    # --- find

    def test_find_shows_record_and_commit_decisions_for_a_path_only(self):
        self.write("src/orders/api.py", "x = 3\n")
        self.commit("Cap retries\n\nDecision:retry five times\nRejected:endless retry - blocked the queue")
        output = self.docs("for", "src/orders/api.py")[1]
        for text in ("Use Postgres", "DynamoDB - no joins", "retry five times", "blocked the queue"):
            self.assertIn(text, output)
        self.assertIn("No record governs", self.docs("for", "src/users.py")[1])

    def test_template_examples_do_not_hide_an_older_decision(self):
        self.write("src/orders/api.py", "x = 3\n")
        self.commit("Cap retries\n\nDecision: retry five times")
        for number in range(8):
            self.write("src/orders/api.py", "x = 1{}\n".format(number))
            self.commit("Change\n\n<!--\nDecision: an example from the template\n-->")
        output = self.docs("for", "src/orders/api.py")[1]
        self.assertIn("retry five times", output)
        self.assertNotIn("an example", output)

    def test_find_says_when_it_hides_older_small_decisions(self):
        for number in range(7):
            self.write("src/orders/api.py", "x = 1{}\n".format(number))
            self.commit("Change\n\nDecision: choice {}".format(number))
        for target in ("src/orders/api.py", "choice"):
            output = self.docs("for", target)[1]
            self.assertIn("choice 6", output)
            self.assertNotIn("choice 1", output)
            self.assertIn("older commits not shown: 2", output)
            self.assertIn("records.py for --all " + target, output)
            everything = self.docs("for", "--all", target)[1]
            self.assertIn("choice 0", everything)
            self.assertNotIn("not shown", everything)

    def test_find_names_a_record_that_it_cannot_read(self):
        self.write(FIRST, "# notes\n")
        for command in (("for", "src/orders/api.py"), ("for", "dynamodb"), ("list",)):
            self.assertIn("CANNOT READ " + FIRST, self.docs(*command)[1])

    def test_name_finds_a_rejected_option_from_any_folder(self):
        self.write("src/orders/api.py", "x = 2\n")
        self.commit("Retry\n\nDecision:retry twice\nRejected:Celery - needs a broker")
        self.write("src/orders/api.py", "x = 3\n")
        self.commit("Log\n\nDecision: log as JSON")
        self.assertIn("No record", self.docs("for", "src/mail/queue.py")[1])
        self.assertIn("rejected: DynamoDB", self.docs("for", "src/mail/queue.py", "dynamodb")[1])
        found = self.docs("for", "celery")[1]
        self.assertIn("Rejected: Celery", found)
        self.assertNotIn("JSON", found)
        self.assertIn("No record", self.docs("for", "ynamo")[1])

    def test_name_search_leaves_out_records_that_only_cover_every_path(self):
        self.write(NEXT, DECISION.replace("2026-01-01", "2026-02-01").replace("src/orders/**", "**")
                   .replace("Use Postgres", "Log as JSON").replace("DynamoDB", "XML"))
        self.assertIn("Log as JSON", self.docs("for", "src/mail/queue.py")[1])
        self.assertIn("No record", self.docs("for", "celery")[1])
        self.write("dynamodb/client.py", "x = 1\n")
        output = self.docs("for", "dynamodb")[1]
        self.assertIn("rejected: DynamoDB", output)
        self.assertIn("Log as JSON", output)

    def test_short_name_must_be_a_whole_word(self):
        self.edit(FIRST, "One more server.", "One good server. Vue3 shows it.")
        self.assertIn("No record", self.docs("for", "go")[1])
        self.assertIn("Use Postgres", self.docs("for", "vue")[1])
        self.assertIn("Use Postgres", self.docs("for", "postg")[1])

    def test_folder_shows_the_records_that_cover_it(self):
        self.write("src/orders/api.py", "x = 2\n")
        self.commit("Retry\n\nDecision: retry twice")
        self.assertIn("Decision: retry twice", self.docs("for", "src/orders")[1])
        self.assertIn("DynamoDB", self.docs("for", "src/orders")[1])
        self.assertIn("DynamoDB", self.docs("for", "src/orders/")[1])
        self.assertIn("No record", self.docs("for", "src/ord")[1])

    def test_folder_shows_the_records_of_a_file_in_it(self):
        self.edit(FIRST, "src/orders/**", "src/orders/api.py")
        self.assertIn("DynamoDB", self.docs("for", "src")[1])
        self.assertIn("DynamoDB", self.docs("for", "src/orders/")[1])
        self.assertIn("No record", self.docs("for", "tests")[1])
        self.edit(FIRST, "src/orders/api.py", "**/orders/**")
        self.assertIn("DynamoDB", self.docs("for", "src/orders")[1])

    def test_name_does_not_find_a_replaced_decision(self):
        self.edit(FIRST, "status: accepted", "status: deprecated")
        self.assertIn("No record", self.docs("for", "dynamodb")[1])

    def test_path_is_not_searched_as_a_name(self):
        self.write("src/mail/queue.py", "x = 1\n")
        self.edit(FIRST, "One more server.", "One more server. See src/mail/queue.py and README.md.")
        self.write("README.md", "x\n")
        self.assertIn("No record", self.docs("for", "src/mail/queue.py", "README.md")[1])

    def test_small_decisions_survive_a_rename(self):
        self.write("src/orders/api.py", "".join("line = {}\n".format(number) for number in range(20)))
        self.commit("Retry\n\nDecision: retry twice")
        (self.root / "src/web").mkdir()
        self.git("mv", "src/orders/api.py", "src/web/api.py")
        self.commit("Move")
        self.assertIn("Decision: retry twice", self.docs("for", "src/web/api.py")[1])

    def test_single_star_stays_in_its_folder(self):
        self.edit(FIRST, "src/orders/**", "src/*.py")
        self.assertIn("No record governs", self.docs("for", "src/orders/api.py")[1])

    # --- hooks

    def test_hook_shows_records_once_per_session(self):
        for given in ({"file_path": "{}/src/orders/api.py"}, {"path": "src/orders/api.py"},
                      "*** Begin Patch\n*** Update File: src/orders/api.py\n"):
            session = str(given)
            shown = self.tool("PostToolUse", given, session)
            self.assertIn("DynamoDB", shown["additionalContext"])
            self.assertIn("DynamoDB", shown["hookSpecificOutput"]["additionalContext"])
            self.assertEqual({}, self.tool("PostToolUse", given, session))
        self.assertEqual({}, self.tool("PostToolUse", {"command": "ls"}, "s2"))

    def test_hook_looks_up_each_file_once_per_session(self):
        given = {"path": "src/orders/api.py"}
        self.tool("PostToolUse", given, "s1")
        self.write(HOME + "/decisions/2026-03-01-later.md", DECISION.replace("2026-01-01", "2026-03-01"))
        self.assertEqual({}, self.tool("PostToolUse", given, "s1"))
        self.assertIn("2026-03-01-later", self.tool("PostToolUse", given, "s2")["additionalContext"])

    def test_hook_limits_its_text_and_shows_the_narrowest_records_first(self):
        for day in range(1, 21):
            self.write(HOME + "/decisions/2026-03-{:02}-broad.md".format(day),
                       DECISION.replace("2026-01-01", "2026-03-{:02}".format(day)).replace("src/orders/**", "**"))
        shown = self.tool("PostToolUse", {"path": "src/orders/api.py"})["additionalContext"]
        self.assertIn(FIRST, shown)
        self.assertIn("more: python3 docs/project-records/tools/records.py for src/orders/api.py", shown)
        self.assertLess(len(shown), 10000)

    def test_hook_without_a_session_id_remembers_for_one_day_only(self):
        event = {"hook_event_name": "PostToolUse", "tool_name": "Read", "cwd": str(self.root),
                 "tool_input": {"path": "src/orders/api.py"}}
        self.assertIn("DynamoDB", self.docs("hook", stdin=json.dumps(event))[1])
        names = os.listdir(self.root / ".git/project-records-hook")
        self.assertEqual(["seen_" + re.sub(r"\W", "_", datetime.date.today().isoformat())], names)

    def test_hook_reads_every_file_of_a_patch(self):
        patch = "*** Begin Patch\n*** Update File: src/users.py\n+x\n*** Update File: {}\n{}\n*** End Patch"
        self.assertEqual("ask", self.tool("PreToolUse", patch.format(RULES, "+x"))["permissionDecision"])
        accept = patch.format(HOME + "/decisions/2026-03-01-x.md", "-status: proposed\n+status: accepted")
        self.assertEqual("ask", self.tool("PreToolUse", accept)["permissionDecision"])
        accept = accept.replace("*** Update File: src/users.py\n+x",
                                "*** Add File: " + HOME + "/decisions/2026-03-02-y.md\n+status: proposed")
        self.assertEqual("ask", self.tool("PreToolUse", accept)["permissionDecision"])
        self.assertIn("DynamoDB", str(self.tool("PostToolUse", patch.format("src/orders/api.py", "+x"))))

    def test_hook_asks_before_every_change_of_a_final_status(self):
        for status in ('"accepted"', "'accepted'", "rejected", "superseded", "deprecated"):
            asked = self.tool("PreToolUse", {"path": NEXT, "new_str": "status: " + status})
            self.assertEqual("ask", asked.get("permissionDecision"), status)
        self.assertEqual({}, self.tool("PreToolUse", {"path": FIRST, "content": DECISION + "\n## Updates\n"}))

    def test_hook_asks_before_hard_rules_and_acceptance(self):
        for given in ({"path": RULES, "new_str": "x"}, {"path": NEXT, "file_text": "status: accepted"},
                      {"file_path": "{}/" + NEXT, "new_string": "status: accepted"}):
            asked = self.tool("PreToolUse", given)
            self.assertEqual("ask", asked["permissionDecision"])
            self.assertEqual("ask", asked["hookSpecificOutput"]["permissionDecision"])
        self.assertEqual({}, self.tool("PreToolUse", {"path": FIRST, "new_str": "status: proposed"}))
        self.assertEqual({}, self.tool("PreToolUse", {
            "path": NEXT, "old_str": "status: accepted", "new_str": "status: proposed"}))
        self.assertEqual({}, self.tool("PreToolUse", {"path": RULES}, name="Read"))

    def test_hook_asks_when_an_edit_replaces_one_word_or_holds_a_list(self):
        self.write(NEXT, DECISION.replace("status: accepted", "status: proposed"))
        word = {"old_string": "proposed", "new_string": "accepted"}
        for given in (dict(word, file_path=NEXT), {"file_path": NEXT, "edits": [word]},
                      {"replacements": [{"filePath": NEXT, "oldString": "proposed", "newString": "accepted"}]},
                      {"file_path": RULES, "edits": ["not an edit"]}):
            asked = self.hook("PreToolUse", tool_name="Edit", tool_input=given, cwd=str(self.root))
            self.assertEqual("ask", asked.get("permissionDecision"), given)
        prose = {"file_path": NEXT, "old_string": "Orders need joins", "new_string": "Orders accepted joins"}
        self.assertEqual({}, self.tool("PreToolUse", prose))

    def test_hook_works_in_a_worktree(self):
        self.git("worktree", "add", "-q", str(self.root / ".claude/worktrees/task"), "-b", "task")
        tree = str(self.root / ".claude/worktrees/task") + "/"
        for start in (str(self.root), tree):
            event = {"tool_name": "Edit", "cwd": start}
            asked = self.hook("PreToolUse", tool_input={"file_path": tree + RULES, "new_string": "x"}, **event)
            self.assertEqual("ask", asked.get("permissionDecision"), start)
            shown = self.hook("PostToolUse", start, tool_input={"file_path": tree + "src/orders/api.py"}, **event)
            self.assertIn("DynamoDB", str(shown))

    def test_hook_shows_a_subagent_what_its_parent_saw(self):
        event = {"tool_name": "Read", "cwd": str(self.root), "tool_input": {"path": "src/orders/api.py"}}
        self.assertIn("DynamoDB", str(self.hook("PostToolUse", **event)))
        self.assertIn("DynamoDB", str(self.hook("PostToolUse", agent_id="a1", **event)))
        self.assertEqual({}, self.hook("PostToolUse", agent_id="a1", **event))

    def test_hook_never_fails_on_unknown_input(self):
        for stdin in ("", "[]", "{}", '{"hook_event_name": "PreToolUse", "tool_input": null}'):
            self.assertEqual(0, self.docs("hook", stdin=stdin)[0], stdin)

    def test_stop_hook_blocks_once_and_never_loops(self):
        self.assertEqual({}, self.hook("Stop"))
        self.write("package.json", "{}\n")
        self.assertEqual({}, self.hook("Stop", stop_hook_active=True))
        self.assertEqual("block", self.hook("Stop")["decision"])
        self.write("migrations/001.sql", "select 1;\n")
        self.assertEqual({}, self.hook("Stop"))

    def test_stop_hook_ignores_decisions_of_older_work_on_develop(self):
        self.write(NEXT, DECISION)
        self.commit("Older work, not in main yet")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("update-ref", "refs/remotes/origin/develop", "HEAD")
        self.write("package.json", "{}\n")
        self.assertEqual("block", self.hook("Stop").get("decision"))


if __name__ == "__main__":
    unittest.main()
