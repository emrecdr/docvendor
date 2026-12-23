# Design: Windows support and an honest `--doctor`

Status: approved and built. The line ending fix was added while planning. Size: a small change.

## Why

Home's engineers work on Windows. Two problems stop them today:

- Real `cme` stops with `UnicodeEncodeError` when its output uses a Windows text encoding. docvendor
  then reports every Confluence page as `FAILED`. The tests miss this because they use `fake_cme.py`.
- `--doctor` reports "tooling ready" when `cme` is found but cannot start.

The same page also gives a different file on Windows and Linux. Python writes `\r\n` line endings on Windows, so
`content_sha256` differs, and a check on the other system can report `DRIFTED`.

Several tests also assume macOS or Linux.

## Goals

- A Confluence export works on Windows.
- Output files are identical on Windows and Linux.
- `--doctor` and a normal run both report a `cme` that cannot start, before any page is processed.
- The full test suite passes on Windows and Linux, on every push.

## Not included

- Windows permission (ACL) code. The `cme` credential file stays in the user's private temp folder.
- Moving the repository to Azure DevOps, or publishing to Nexus.

## Approaches

| Topic | Chosen | Not chosen, and why |
|---|---|---|
| Text encoding | Set `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8` for the `cme` process, and read its output as UTF-8. | Ask each user to set these variables. Users forget, and the error does not explain itself. |
| `cme` start check | Run `cme version` once when the Confluence source is created. `--doctor` and normal runs both use that code. | Check only in `--doctor`. A normal run would still fail page by page. |
| Test pipeline | GitHub Actions now, because the repository is on GitHub today. | Wait for Azure DevOps. Windows support would stay unproven until then. |

`cme version` took about 0.25 seconds in a local measurement, so the check does not slow a run noticeably.

## Design

1. **`cme_exporter.py`**
   - Set both encoding variables in the child environment. They override the user's own values.
   - Pass `encoding="utf-8"` to `subprocess.run`. Keep `errors="replace"`.
   - Add a function that runs `cme version` with a timeout. On failure it raises `ConfigurationError`.
     The message gives the cause and the fix: recreate `.venv` and run `uv sync`.
2. **`create_confluence_source`** calls that function after `resolve_cme_command`.
3. **`ensure_within_root`** rejects a path that contains a NUL byte before it resolves the path.
   Windows accepts such a path today, while macOS and Linux raise an error.
4. **Line endings:** every Markdown file that docvendor writes uses `\n`. `AgentMarkdownProcessor` also rewrites a file
   that arrives with `\r\n`. The README tells Windows users to add a `.gitattributes` rule, because Git can still
   change line endings at checkout.
5. **Tests**
   - A shared fixture creates symlinks. It skips the test only when the OS refuses to create one.
   - The `~/notes` test also sets `USERPROFILE`, which Windows uses to expand `~`.
   - The two file-mode assertions run only on POSIX systems.
   - `fake_cme.py` answers `version`.
   - One new test runs the real `cme` against a local HTTP server, with `PYTHONIOENCODING=cp1252` in the
     parent environment. It needs no internet access.
   - One new test gives `--doctor` a `cme` that cannot start, and expects a failed check.
6. **`.github/workflows/ci.yml`** runs the full quality gate from `CLAUDE.md` on Linux and Windows. The
   coverage limit applies on Linux only, because Windows may skip some tests.

## Done when

- The pipeline is green on Linux and Windows.
- The real-`cme` test fails without the encoding fix and passes with it.

## Limits of the evidence

The encoding failure was reproduced on macOS with a simulated Windows encoding. The Windows pipeline is the
first proof on real Windows, and it may reveal more failures.
