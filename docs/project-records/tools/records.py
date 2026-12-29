#!/usr/bin/env python3
"""Create, find and check the project records.

  records.py new decision|incident|lesson SLUG   create a record from its template
  records.py for [--all] PATH|NAME...            show what governs a path, or what mentions a name
  records.py list                                show every record that is in force
  records.py check [--base REF] [--strict]       validate format, size, links and history
  records.py gate --base REF                     fail if a decision is missing or not yet accepted
  records.py hook                                agent hook for Copilot and Claude Code (JSON on stdin)

Standard library only, so it runs on a developer machine and in CI with no install step.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = next((folder for folder in TOOLS.parents if (folder / ".git").exists()), TOOLS.parents[2])
HOME = TOOLS.parent.relative_to(ROOT).as_posix()
COMMAND = "python3 {}/tools/records.py".format(HOME)
HARD_RULES = HOME + "/HARD_RULES.md"
STORY = HOME + "/STORY.md"
GATE_PATHS = HOME + "/tools/gate-paths.txt"
MARKDOWN_PATHS = HOME + "/tools/allowed-markdown.txt"
LESSON_REVIEW_DAYS = 180
DRAFT_DAYS = 14
STORY_DAYS = 90
COMMIT_DECISIONS_SHOWN = 5
SHORT_NAME = 3
# An agent gets the narrowest records only: Claude Code cuts hook text at 10,000 characters.
HOOK_RECORDS_SHOWN = 8
SEVERITIES = ("high", "medium", "low")

# Size budget in characters. A record over its limit fails. A living document over its limit warns.
RECORD_LIMIT = {"decision": 6000, "incident": 8000, "lesson": 3000}
DOCUMENT_LIMIT = {"AGENTS.md": 10000, HOME + "/VISION.md": 5000, HARD_RULES: 12000,
                  HOME + "/ARCHITECTURE.md": 20000, STORY: 30000}
# Any other new Markdown file fails the check. A project lists its own extra paths in tools/allowed-markdown.txt.
ALLOWED_MARKDOWN = (
    "**/README.md", "**/AGENTS.md", "**/CLAUDE.md", "**/GEMINI.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "SECURITY.md", "LICENSE.md", "CODE_OF_CONDUCT.md", ".agents/skills/**", ".claude/**", ".github/**",
    HOME + "/tools/templates/*.md", HOME + "/decisions/*.md", HOME + "/incidents/*.md", HOME + "/lessons/*.md",
) + tuple(DOCUMENT_LIMIT)

# "open" statuses are drafts: free to edit or delete. Every other status is history.
KINDS = {
    "decision": {
        "statuses": ("proposed", "accepted", "rejected", "deprecated", "superseded"),
        "open": ("proposed",),
        "in_force": ("proposed", "accepted", "rejected"),
        "required": ("title", "status", "date", "applies_to", "rejected", "revisit_when"),
    },
    "incident": {
        "statuses": ("draft", "reviewed"),
        "open": ("draft",),
        "in_force": ("draft", "reviewed"),
        "required": ("title", "status", "date", "applies_to", "severity", "owner", "rule"),
    },
    "lesson": {
        "statuses": ("draft", "active", "retired"),
        "open": ("draft",),
        "in_force": ("draft", "active"),
        "required": ("title", "status", "date", "applies_to", "rule", "revisit_by"),
    },
}
# These may change after acceptance: files move, and decisions get replaced.
MUTABLE_FIELDS = ("status", "superseded_by", "applies_to", "revisit_when", "revisit_by")
LIST_FIELDS = ("applies_to", "rejected", "supersedes")
UPDATES_HEADING = "\n## Updates"
DECISION_LINE = re.compile(r"^(Decision|Rejected|Docs-Impact): *(\S.*)$", re.M)

Record = namedtuple("Record", "kind id path meta body")


def git(*args, check=True):
    command = ["git", "-C", str(ROOT), "-c", "core.quotePath=false", *args]
    done = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    if check and done.returncode:
        raise SystemExit("git {}: {}".format(" ".join(args), done.stderr.strip()))
    return done.stdout if done.returncode == 0 else ""


def folder(kind):
    return "{}/{}s".format(HOME, kind)


def listed(path):
    """Read a file with one glob on each line. A missing file means an empty list."""
    file = ROOT / path
    lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def parse(text):
    """Split a record into (fields, body). Reads `key: value` and `- item` lists only."""
    found = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not found:
        raise ValueError("no frontmatter block")
    meta, key = {}, None
    for line in found.group(1).split("\n"):
        item = re.match(r"\s*- +(.*)", line)
        pair = re.match(r"([a-z_]+):(?: +(.*))?$", line.rstrip())
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if item and isinstance(meta.get(key), list):
            meta[key].append(scalar(item.group(1)))
        elif pair:
            key, value = pair.group(1), scalar(pair.group(2) or "")
            meta[key] = value if value and value != "[]" else []
        else:
            raise ValueError("cannot read frontmatter line, keep each value on one line: " + line.strip())
    return meta, found.group(2)


def scalar(text):
    text = text.strip()
    quoted = re.match(r"(?:\"(.*?)\"|'(.*?)')(?:\s+#.*)?$", text)
    if quoted:
        return quoted.group(1) if quoted.group(1) is not None else quoted.group(2)
    return re.sub(r"\s+#.*$", "", text)


def matches(path, pattern):
    """Glob match where * stays inside a folder, ** crosses folders, and a folder covers its content."""
    regex = ""
    for part in re.split(r"(\*\*/|\*\*|\*|\?)", pattern.rstrip("/")):
        regex += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part))
    return re.fullmatch(regex + "(?:/.*)?", path) is not None


def load():
    records, errors = [], []
    for kind in KINDS:
        for file in sorted((ROOT / folder(kind)).glob("*.md")):
            path = file.relative_to(ROOT).as_posix()
            try:
                meta, body = parse(file.read_text(encoding="utf-8"))
                records.append(Record(kind, file.stem, path, meta, body))
            except ValueError as problem:
                errors.append("{}: {}".format(path, problem))
    return records, errors


def project_files():
    return git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()


def decision_lines(text):
    """Read `Decision:`, `Rejected:` and `Docs-Impact:` lines, but not the examples in HTML comments."""
    return DECISION_LINE.findall(re.sub(r"<!--.*?-->", "", text.replace("\r", ""), flags=re.S))


def merge_base(ref):
    # GitHub sends an all-zero commit id for the first push of a branch.
    return git("merge-base", ref if ref.strip("0") else "HEAD", "HEAD").strip()


# --- check -----------------------------------------------------------------------------------------


def days_since(day):
    try:
        return (datetime.date.today() - datetime.datetime.strptime(str(day), "%Y-%m-%d").date()).days
    except ValueError:
        return None


def check_record(record, by_id, files, errors, warnings):
    spec, meta, path = KINDS[record.kind], record.meta, record.path
    status, day = meta.get("status"), meta.get("date")

    def bad(text):
        errors.append("{}: {}".format(path, text))

    for field in spec["required"]:
        if not meta.get(field):
            bad("field '{}' is missing or empty".format(field))
    if status and status not in spec["statuses"]:
        bad("status '{}' is not one of {}".format(status, ", ".join(spec["statuses"])))
    name = re.fullmatch(r"(\d{4}-\d{2}-\d{2})-[a-z0-9]+(?:-[a-z0-9]+)*", record.id)
    if not name:
        bad("file name must be YYYY-MM-DD-short-slug.md")
    elif day != name.group(1):
        bad("date '{}' differs from the date in the file name".format(day))
    for field, value in meta.items():
        if value and isinstance(value, list) != (field in LIST_FIELDS):
            form = "a list with one '- item' on each line" if field in LIST_FIELDS else "one value on the same line"
            bad("field '{}' must be {}".format(field, form))
            return
    for field in ("date", "revisit_by"):
        if meta.get(field) and days_since(meta[field]) is None:
            bad("'{}' is not a date like 2026-01-31".format(meta[field]))
            return
    severity = str(meta.get("severity"))
    if record.kind == "incident" and severity not in SEVERITIES and not severity.startswith("TODO"):
        bad("severity '{}' is not one of {}".format(severity, ", ".join(SEVERITIES)))
    if status not in spec["open"] and "TODO" in json.dumps(meta) + record.body:
        bad("a '{}' record still contains TODO".format(status))

    for old in meta.get("supersedes") or []:
        if old not in by_id:
            bad("supersedes unknown record '{}'".format(old))
        elif status == "accepted" and [by_id[old].meta.get(field) for field in ("status", "superseded_by")] != [
                "superseded", record.id]:
            bad("'{}' must have status: superseded and superseded_by: {}".format(old, record.id))
    if status == "superseded":
        new = by_id.get(meta.get("superseded_by") or "")
        if not new or record.id not in (new.meta.get("supersedes") or []):
            bad("superseded_by must name a decision that lists this one under supersedes")

    if status in spec["open"] and day and days_since(day) > DRAFT_DAYS:
        warnings.append("{}: still '{}'; accept it, reject it or delete it".format(path, status))
    # A rejected proposal may name a path that was never built.
    if status in spec["in_force"] and status not in spec["open"] and status != "rejected":
        for pattern in meta.get("applies_to") or []:
            if not any(matches(file, pattern) for file in files):
                warnings.append("{}: applies_to '{}' matches no file".format(path, pattern))
        due = meta.get("revisit_by")
        if due and days_since(due) > 0:
            warnings.append("{}: revisit_by {} has passed".format(path, due))


def headings(text):
    return re.findall(r"^## +(.+?) *$", text, re.M)


def check_format(record, errors):
    """Hold a new record to its template. Older records keep the format they were written in."""
    template = headings((TOOLS / "templates" / (record.kind + ".md")).read_text(encoding="utf-8"))
    actual = [heading for heading in headings(record.body) if heading != UPDATES_HEADING.strip("\n# ")]
    if actual != template:
        errors.append("{}: headings must be exactly: {}".format(record.path, ", ".join(template)))
    size, limit = len((ROOT / record.path).read_text(encoding="utf-8")), RECORD_LIMIT[record.kind]
    if size > limit:
        errors.append("{}: {} characters, the limit is {}; cut it, or link to the evidence".format(
            record.path, size, limit))


def check_sprawl(files, start, errors, warnings):
    before = set(git("ls-tree", "-r", "--name-only", start).splitlines()) if start else set(files)
    allowed = ALLOWED_MARKDOWN + tuple(listed(MARKDOWN_PATHS))
    for path in files:
        if path.endswith(".md") and path not in before and (ROOT / path).exists():
            if not any(matches(path, pattern) for pattern in allowed):
                errors.append("{}: new Markdown file outside the agreed set; put the content in an existing document, "
                              "a record or the pull request, or ask the user to add the path to {}".format(
                                  path, MARKDOWN_PATHS))
    for path, limit in DOCUMENT_LIMIT.items():
        file = ROOT / path
        text = file.read_text(encoding="utf-8") if file.exists() else ""
        if re.search(r"TODO:|`TODO`", text):
            warnings.append("{}: still contains TODO".format(path))
        size = len(text)
        if size > limit:
            warnings.append("{}: {} characters, the target is {}".format(path, size, limit))


def check_story(warnings):
    """No gate asks for the story, so warn when it falls behind the last commit."""
    file = ROOT / STORY
    if not file.exists():
        return
    text = re.sub(r"<!--.*?-->", "", file.read_text(encoding="utf-8"), flags=re.S)
    entries = re.findall(r"^## (\d{4}-\d{2}-\d{2})", text, re.M)
    last_commit = git("log", "-1", "--format=%cs", check=False).strip()
    if not entries:
        warnings.append(STORY + ": no entry yet; write where the project starts")
    elif (days_since(max(entries)) or 0) - (days_since(last_commit) or 0) > STORY_DAYS:
        warnings.append("{}: last entry is from {}; use the audit-records skill".format(STORY, max(entries)))


def hard_rules(text):
    """Return an (id, section text) pair for each `## RULE-000: title` section."""
    parts = re.split(r"^## (RULE-\d+): ", text, flags=re.M)[1:]
    return list(zip(parts[::2], parts[1::2]))


def retired(section):
    return re.search(r"^- Status: retired\b.{5,}", section, re.M) is not None


def reviewed_only(section):
    return re.search(r"^- Enforced by: *review", section, re.M) is not None


def check_hard_rules(errors):
    file = ROOT / HARD_RULES
    if not file.exists():
        errors.append(HARD_RULES + ": file is missing")
        return
    text, seen = file.read_text(encoding="utf-8"), set()
    for line in re.findall(r"^#+ .*\brule[- _]?\d.*$", text, re.M | re.I):
        if not re.match(r"## RULE-\d+: \S", line):
            errors.append("{}: write the heading as '## RULE-001: title', not '{}'".format(HARD_RULES, line))
    for key, section in hard_rules(text):
        label = "{} {}".format(HARD_RULES, key)
        if key in seen:
            errors.append(label + ": id is used twice")
        seen.add(key)
        if retired(section):
            continue
        for field in ("Rule", "Why", "Enforced by"):
            if not re.search(r"^- {}: *\S".format(field), section, re.M):
                errors.append("{}: line '- {}:' is missing".format(label, field))
        enforced = re.search(r"^- Enforced by: *(.*)$", section, re.M)
        if not enforced or reviewed_only(section):
            continue
        guards = re.findall(r"`([^`]+)`", enforced.group(1))
        if not guards:
            errors.append(label + ": name the guard file in backticks, or write 'review' and the reason")
        for guard in guards:
            target = ROOT / guard
            if not target.is_file():
                errors.append("{}: guard '{}' does not exist".format(label, guard))
            elif key not in target.read_text(encoding="utf-8", errors="replace"):
                errors.append("{}: guard '{}' does not mention {}".format(label, guard, key))


def check_history(base, by_path, errors):
    """Compare with an earlier commit: finished records stay, and decision reasoning is frozen.

    Return the paths that were already finished then.
    """
    finished = set()
    for kind, spec in KINDS.items():
        for path in git("ls-tree", "-r", "--name-only", base, "--", folder(kind)).splitlines():
            if not path.endswith(".md"):
                continue
            try:
                meta, body = parse(git("show", "{}:{}".format(base, path)))
            except ValueError:
                continue
            if meta.get("status") in spec["open"]:
                continue
            finished.add(path)
            now = by_path.get(path)
            if not now:
                errors.append("{}: a finished record was deleted, renamed or broken".format(path))
                continue
            if now.meta.get("status") in spec["open"]:
                errors.append("{}: a finished record went back to '{}'".format(path, now.meta["status"]))
            if kind != "decision":
                continue
            if body.split(UPDATES_HEADING)[0].strip() != now.body.split(UPDATES_HEADING)[0].strip():
                errors.append("{}: reasoning changed after acceptance; supersede it, or add a dated "
                              "note under '## Updates'".format(path))
            for field in sorted(set(meta) | set(now.meta)):
                if field not in MUTABLE_FIELDS and meta.get(field) != now.meta.get(field):
                    errors.append("{}: field '{}' changed after acceptance".format(path, field))
    before = dict(hard_rules(git("show", "{}:{}".format(base, HARD_RULES), check=False)))
    file = ROOT / HARD_RULES
    after = dict(hard_rules(file.read_text(encoding="utf-8"))) if file.exists() else {}
    for key in sorted(set(before) - set(after)):
        errors.append("{} {}: was removed; keep it and add '- Status: retired, reason'".format(HARD_RULES, key))
    for key in sorted(set(before) & set(after)):
        if reviewed_only(after[key]) and not reviewed_only(before[key]) and not retired(after[key]):
            errors.append("{} {}: lost its guard; restore the check, or retire the rule and add a new one".format(
                HARD_RULES, key))
    return finished


def check(base, strict):
    records, errors = load()
    warnings, by_id = [], {}
    for record in records:
        if record.id in by_id:
            errors.append("{}: same file name as {}".format(record.path, by_id[record.id].path))
        by_id[record.id] = record
    files = project_files()
    for record in records:
        check_record(record, by_id, files, errors, warnings)
    check_hard_rules(errors)
    check_story(warnings)
    start = merge_base(base) if git("rev-parse", "--verify", "--quiet", "HEAD", check=False) else None
    finished = check_history(start, {record.path: record for record in records}, errors) if start else set()
    for record in records:
        if record.path not in finished:
            check_format(record, errors)
    check_sprawl(files, start, errors, warnings)
    for text in errors:
        print("ERROR   " + text)
    for text in warnings:
        print("WARNING " + text)
    failed = bool(errors or (strict and warnings))
    print("records check: {}".format("FAILED" if failed else "passed"))
    return 1 if failed else 0


# --- gate ------------------------------------------------------------------------------------------


def changed_files(start, *options):
    changed = git("diff", "--name-only", *options, start) + git("ls-files", "--others", "--exclude-standard")
    return set(changed.splitlines())


def ungoverned_changes(base):
    """Return gated files changed since base, or [] when a decision covers them."""
    start = merge_base(base)
    gated = sorted(path for path in changed_files(start)
                   if any(matches(path, pattern) for pattern in listed(GATE_PATHS)))
    # Only a new decision counts. A note in an old one says nothing about this change.
    covered = any(matches(path, folder("decision") + "/*.md") for path in changed_files(start, "--diff-filter=A"))
    # A squash merge keeps the pull request description, so in CI only the description counts.
    text = os.environ.get("PR_BODY")
    if text is None:
        text = git("log", "--format=%B", "{}..HEAD".format(start))
    covered = covered or any(name != "Rejected" for name, _ in decision_lines(text))
    return [] if covered else gated


GATE_HELP = """These files usually change because of a decision, and no decision is recorded:
{files}
Do one of these:
  - Hard to reverse, or a real alternative was rejected: {command} new decision SLUG
  - Small decision: write 'Decision: ...' and 'Rejected: ...' lines in the pull request description
  - No decision at all: write 'Docs-Impact: none, REASON' in the pull request description
Without a pull request, write the lines in the commit message."""


def gate(base):
    gated = ungoverned_changes(base)
    if gated:
        print(GATE_HELP.format(command=COMMAND, files="\n".join("  " + path for path in gated)))
    changed = changed_files(merge_base(base))
    waiting = [record.path for record in load()[0]
               if record.kind == "decision" and record.meta.get("status") == "proposed" and record.path in changed]
    for path in waiting:
        print("{}: still 'proposed'. A human sets it to 'accepted' or 'rejected' before the merge.".format(path))
    if not gated and not waiting:
        print("records gate: passed")
    return 1 if gated or waiting else 0


# --- find ------------------------------------------------------------------------------------------


def describe(record):
    meta = record.meta
    if record.kind == "decision" and meta.get("status") == "rejected":
        return "REJECTED PROPOSAL {}: {}\n  reopen when: {}".format(
            record.path, meta.get("title"), meta.get("revisit_when"))
    lines = ["{} {} [{}] {}".format(record.kind.upper(), record.path, meta.get("status"), meta.get("title"))]
    if record.kind == "decision":
        lines += ["  rejected: " + option for option in meta.get("rejected") or []]
    else:
        lines.append("  rule: {}".format(meta.get("rule")))
    return "\n".join(lines)


def in_force():
    return [record for record in load()[0] if record.meta.get("status") in KINDS[record.kind]["in_force"]]


def governing(path):
    """Return the records in force for this path, or for a file in this folder, the narrowest `applies_to` first."""
    found = []
    for record in in_force():
        patterns = record.meta.get("applies_to")
        if isinstance(patterns, list):
            # The slash lets a folder match `folder/**`.
            hits = [len(pattern) for pattern in patterns
                    if matches(path + "/", pattern) or pattern.startswith(path + "/")]
            found += [(-max(hits), record.path, record)] if hits else []
    return [record for _, _, record in sorted(found, key=lambda item: item[:2])]


def mentions(text, name):
    """True when a word in the text starts with this name, in upper or lower case."""
    # `postgres` must find PostgreSQL, but `go` must not find "good".
    end = r"(?![^\W\d_])" if len(name) <= SHORT_NAME else ""
    return re.search(r"(?<!\w)" + re.escape(name) + end, text, re.I) is not None


def commit_decisions(target, *scope, name="", every=False):
    """Small decisions live in the git log; return the recent ones in this scope that mention this name.

    Say when older ones are left out, or an agent takes a rejected option for a new idea.
    """
    log = git("log", "--format=%h%x00%B%x01", *scope, check=False)
    commits = []
    for entry in log.split("\x01"):
        commit, _, message = entry.strip().partition("\x00")
        lines = ["COMMIT {} {}: {}".format(commit, key, text)
                 for key, text in decision_lines(message) if key != "Docs-Impact"]
        if lines and (not name or mentions("\n".join(lines), name)):
            commits.append(lines)
    shown = commits if every else commits[:COMMIT_DECISIONS_SHOWN]
    hidden = len(commits) - len(shown)
    lines = [line for commit in shown for line in commit]
    if hidden:
        lines.append("(older commits not shown: {}. See them: {} for --all {})".format(hidden, COMMAND, target))
    return lines


def relative(path, start="."):
    try:
        return (Path(start) / path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return None


def notes_for(paths, every=False):
    """Return the text of each record and each small decision for these paths, without repeats."""
    notes = []
    for path in paths:
        # Do not add --grep: git then skips the commit that renamed the file, and loses all older ones.
        notes += [describe(record) for record in governing(path)]
        notes += commit_decisions(path, "--follow", "--", path, every=every)
    return list(dict.fromkeys(notes))


def notes_about(name, every=False):
    """A rejected option can come back in a folder that its decision does not govern, so search everywhere."""
    found = [record for record in in_force() if mentions((ROOT / record.path).read_text(encoding="utf-8"), name)]
    return list(map(describe, found)) + commit_decisions(
        name, "-E", "--grep=^(Decision|Rejected):", name=name, every=every)


def unreadable():
    return ["CANNOT READ {}. It can still apply.".format(error) for error in load()[1]]


def show_for(targets, every=False):
    words = [target for target in targets if not re.search(r"[/\\]", target) and not Path(target).is_file()]
    # A word that is also a folder counts as both, so a rejected option never stays hidden.
    paths = [target for target in targets if target not in words or Path(target).is_dir()]
    notes = notes_for(filter(None, map(relative, paths)), every)
    for name in words:
        notes += notes_about(name, every)
    print("\n".join(dict.fromkeys(notes + unreadable())) or "No record governs these paths or mentions these names.")
    return 0


def show_all():
    print("\n".join([*map(describe, in_force()), *unreadable()]) or "No records yet.")
    return 0


# --- new -------------------------------------------------------------------------------------------


def new(kind, slug):
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
    today = datetime.date.today()
    target = ROOT / folder(kind) / "{}-{}.md".format(today.isoformat(), slug)
    if not slug or target.exists():
        raise SystemExit("cannot create {}".format(target.relative_to(ROOT).as_posix()))
    text = (TOOLS / "templates" / (kind + ".md")).read_text(encoding="utf-8")
    review = today + datetime.timedelta(days=LESSON_REVIEW_DAYS)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = text.replace("{{date}}", today.isoformat()).replace("{{revisit_by}}", review.isoformat())
    target.write_bytes(text.encode("utf-8"))
    print(target.relative_to(ROOT).as_posix())
    return 0


# --- agent hooks -----------------------------------------------------------------------------------


def once(name, items):
    """Return the items not returned before under this name, and remember them inside .git."""
    store = Path(git("rev-parse", "--absolute-git-dir").strip()) / "project-records-hook" / re.sub(r"\W", "_", name)
    known = set(store.read_text(encoding="utf-8").split("\x00")) if store.exists() else set()
    fresh = [item for item in items if item not in known]
    if fresh:
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text("\x00".join(known | set(fresh)), encoding="utf-8")
    return fresh


def default_branch():
    """Return the branch that gathers the work. Where `develop` exists, `main` can be a release behind."""
    for ref in ("origin/develop", "origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git("rev-parse", "--verify", "--quiet", ref, check=False):
            return ref
    return "HEAD"


def checkout(event):
    """Return the checkout that holds the file: a git worktree has its own, but the hook starts in the main one."""
    path = next((path for path, _, _ in tool_edits(event)), "")
    start = (Path(event.get("cwd") or ".") / path).resolve()
    found = next((folder for folder in (start, *start.parents) if (folder / ".git").exists()), ROOT)
    return found if (found / HOME / "tools").is_dir() else ROOT


def hook():
    """Always exit 0: Copilot treats any failure of a PreToolUse hook as a denial."""
    global ROOT
    try:
        event = json.load(sys.stdin)
        name = event.get("hook_event_name")
        # A subagent has the session id of its parent, but it does not see what the parent saw.
        session = "{} {}".format(event.get("session_id") or datetime.date.today(), event.get("agent_id") or "").strip()
        ROOT = checkout(event)
        if name == "PreToolUse":
            before_edit(event)
        elif name == "PostToolUse":
            after_tool(event, session)
        elif name == "Stop" and not event.get("stop_hook_active"):
            before_stop(session)
    except (Exception, SystemExit) as problem:
        print("records hook skipped: {}".format(problem), file=sys.stderr)
    return 0


def answer(event, **fields):
    """Copilot reads the fields at the top level, Claude Code reads them in hookSpecificOutput."""
    print(json.dumps(dict(fields, hookSpecificOutput=dict(fields, hookEventName=event["hook_event_name"]))))


def tool_edits(event):
    """Return (path, old text, new text) for each edit. Each tool names its fields differently."""
    given = event.get("tool_input") or {}
    if isinstance(given, str):
        given = {"patch": given}
    found = []
    # One call can hold a list of edits, for one file or for many.
    parts = [part for part in given.get("edits") or given.get("replacements") or [] if isinstance(part, dict)]
    for edit in [given] + [{**given, **part} for part in parts]:
        path = edit.get("file_path") or edit.get("filePath") or edit.get("path")
        old = "".join(str(value) for key, value in edit.items() if key in ("old_string", "oldString", "old_str"))
        new = "\n".join(value for key, value in edit.items() if isinstance(value, str) and value not in (path, old))
        paths = [path] if path else re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$", new, re.M)
        found += [(path, old, new) for path in paths]
    return found


def edits_here(event):
    named = [(relative(path, event.get("cwd") or "."), old, new) for path, old, new in tool_edits(event)]
    return [edit for edit in named if edit[0]]


def statuses(text):
    return re.findall(r"^\+?status: *[\"']?(\w+)", text, re.M)


def sets_final_status(path, old, new):
    """True when the edit gives this record a final status that it does not have yet.

    A patch can change many records, so look at every status in the text.
    """
    file = ROOT / path
    kind = next((kind for kind in KINDS if path.startswith(folder(kind) + "/")), None)
    before = file.read_text(encoding="utf-8") if kind and file.exists() else ""
    now = statuses(before)[:1]
    # An edit can replace one word only, so also look at the record after the edit.
    after = statuses(new) + (statuses(before.replace(old, new))[:1] if old else [])
    return kind is not None and any(status not in KINDS[kind]["open"] + tuple(now) for status in after)


def before_edit(event):
    if event.get("tool_name") in ("Read", "Grep", "Glob", "Bash"):
        return
    if any(path in (HARD_RULES, GATE_PATHS, MARKDOWN_PATHS) or sets_final_status(path, old, new)
           for path, old, new in edits_here(event)):
        answer(event, permissionDecision="ask",
               permissionDecisionReason="Only a human sets a final status, or changes a hard rule or a list of paths.")


RECORDS_NOTE = """Project records that govern {path}:
{records}
They limit how you do the current task. They do not add work to it.
If the task conflicts with one of them, stop and ask."""


def after_tool(event, session):
    # The git log of a file is slow in a large project, so look up each file only once.
    paths = list(dict.fromkeys(path for path, _, _ in edits_here(event) if (ROOT / path).is_file()))
    paths = once("seen_" + session, paths) if paths else []
    notes = once("seen_" + session, notes_for(paths)) if paths else []
    if len(notes) > HOOK_RECORDS_SHOWN:
        more = "({} more: {} for {})".format(len(notes) - HOOK_RECORDS_SHOWN, COMMAND, " ".join(paths))
        notes = notes[:HOOK_RECORDS_SHOWN] + [more]
    if notes:
        answer(event, additionalContext=RECORDS_NOTE.format(path=", ".join(paths), records="\n".join(notes)))


STOP_NOTE = """These files usually change because of a decision, and no decision is recorded:
{files}
You get this reminder once. If the work is not finished, continue as you planned.
If it is finished, show the user the `Decision:` and `Rejected:` lines for the pull request or the commit message.
Create a decision file only when the choice is hard to reverse. If there was no real choice, say so."""


def before_stop(session):
    gated = ungoverned_changes(default_branch())
    if gated and once("stop_" + session, ["reminded"]):
        files = "\n".join("  " + path for path in gated)
        print(json.dumps({"decision": "block", "reason": STOP_NOTE.format(files=files)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("new")
    make.add_argument("kind", choices=sorted(KINDS))
    make.add_argument("slug")
    find = commands.add_parser("for")
    find.add_argument("targets", nargs="+", metavar="PATH|NAME")
    find.add_argument("--all", action="store_true", help="show every small decision, also the older ones")
    commands.add_parser("list")
    checker = commands.add_parser("check")
    checker.add_argument("--base", default="HEAD", help="commit to compare with (default: HEAD)")
    checker.add_argument("--strict", action="store_true", help="treat warnings as errors")
    commands.add_parser("gate").add_argument("--base", required=True)
    commands.add_parser("hook")
    args = parser.parse_args()
    # Windows does not use UTF-8 for pipes by default, and records may hold any character.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if args.command == "new":
        return new(args.kind, args.slug)
    if args.command == "for":
        return show_for(args.targets, args.all)
    if args.command == "list":
        return show_all()
    if args.command == "check":
        return check(args.base, args.strict)
    if args.command == "gate":
        return gate(args.base)
    return hook()


if __name__ == "__main__":
    sys.exit(main())
