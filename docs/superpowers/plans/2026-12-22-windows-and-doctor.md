# Windows Support and an Honest `--doctor` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.
> Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Status:** built. This plan is a record and does not follow later changes, such as the Python version or the waiting time for new packages. [CLAUDE.md](../../../CLAUDE.md) has the current rules.

**Goal:** docvendor works on Windows, and it reports a `cme` that cannot start before it processes any page.

**Architecture:** Fixes stay in the adapters. The `cme` start check runs in the Confluence source factory, so
`--doctor` and normal runs share it. A GitHub Actions pipeline proves the result on Linux and Windows.

**Tech Stack:** Python 3.13, uv, pytest, httpx, GitHub Actions.

**Spec:** [Windows support and an honest `--doctor`](../specs/2026-12-22-windows-and-doctor-design.md)

## Global Constraints

- Use `uv` for all package work. Keep `exclude-newer = "P3D"`.
- Zero `pyrefly` errors, and no `# type: ignore`.
- Tests stay offline. A server on `127.0.0.1` is allowed.
- Child processes use `stdin=subprocess.DEVNULL`, `errors="replace"`, `check=False`, a timeout and
  `env=scrubbed_child_env()`.
- No static counts in comments or docstrings.
- Do not write Windows permission (ACL) code.
- Do not commit or push. The user decides on both.

## Review Focus

- The user already sets `PYTHONIOENCODING=cp1252`: docvendor's value must win (Task 2).
- A page title has characters outside the Windows encoding: the export must succeed (Task 2).
- `cme` hangs at start: the check must stop after its timeout (Task 3).
- `cme` points to a deleted Python, for example after a folder rename: the message must name the fix (Task 3).
- An Azure DevOps file already has `\r\n` line endings: the output must use `\n` (Task 4).

---

### Task 1: Tests and path check that work on Windows

**Files:**
- Create: `tests/conftest.py`
- Modify: `src/docvendor/adapters/filesystem.py` (`ensure_within_root`)
- Modify: `tests/test_cli.py`, `tests/adapters/test_index_writer.py`, `tests/adapters/test_filesystem.py`,
  `tests/adapters/local/test_source.py`, `tests/adapters/local/test_settings.py`,
  `tests/adapters/confluence/test_cme_exporter.py`

**Interfaces:**
- Produces: fixture `make_symlink: Callable[[Path, Path], None]`, called as `make_symlink(link, target)`.

- [x] **Step 1:** Add a test to `tests/adapters/test_filesystem.py`. It simulates Windows, where resolving a NUL
  path raises nothing:

```python
def test_nul_byte_is_rejected_even_when_the_os_resolves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    with pytest.raises(RemoteDocumentError, match="cannot be resolved"):
        ensure_within_root(
            tmp_path,
            tmp_path / "a\x00b.md",
            "Link",
            allow_root=False,
            error_cls=RemoteDocumentError,
        )
```

- [x] **Step 2:** Run it. Expected: FAIL with `DID NOT RAISE`.
- [x] **Step 3:** In `ensure_within_root`, raise `error_cls(f"{label} cannot be resolved: NUL byte in path")` before
  resolving when the path contains `"\x00"`.
- [x] **Step 4:** Add the `make_symlink` fixture. It calls `symlink_to` with `target_is_directory=target.is_dir()`, and
  calls `pytest.skip` on `OSError` or `NotImplementedError`. Use it for every `symlink_to` call in the tests.
- [x] **Step 5:** In the `~/notes` test, set `USERPROFILE` to the same folder as `HOME`. Guard both file-mode assertions
  with `if os.name == "posix":`.
- [x] **Step 6:** Run `uv run pytest`. Expected: PASS, no skips on macOS or Linux.

### Task 2: `cme` output encoding

**Files:**
- Create: `tests/adapters/confluence/test_real_cme.py`
- Modify: `src/docvendor/adapters/sources/confluence/cme_exporter.py`

**Interfaces:**
- Produces: `_run_cme(command: Sequence[str], env: Mapping[str, str], *, cwd: Path | None = None,
  timeout_seconds: float) -> subprocess.CompletedProcess[str]`. It adds the encoding variables and all
  subprocess rules from the constraints. It lets `OSError` and `TimeoutExpired` pass to the caller.

- [x] **Step 1:** Write `test_real_cme_exports_with_a_windows_console_encoding`. A local HTTP server acts as Confluence
  Data Center and returns one page titled `Überblick → 概要`. Set `PYTHONIOENCODING=cp1252` and `PYTHONUTF8=0` with
  `monkeypatch`. Export with the real `cme` from `resolve_cme_command()`. Assert that the title is in the Markdown.
- [x] **Step 2:** Run it. Expected: FAIL with `ExportError: cme exited with code 1`.
- [x] **Step 3:** Implement `_run_cme` with `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8` and `encoding="utf-8"`, and use it in
  `CmeExporter.export`.
- [x] **Step 4:** Run the file. Expected: PASS.

### Task 3: Report a `cme` that cannot start

**Files:**
- Modify: `cme_exporter.py`, `confluence/source.py`, `tests/adapters/confluence/fake_cme.py`,
  `tests/adapters/confluence/test_cme_exporter.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `_run_cme` from Task 2.
- Produces: `check_cme_starts(command: Sequence[str], *, timeout_seconds: float = 60.0) -> None`.

- [x] **Step 1:** Write the failing tests:
  - `test_check_cme_starts`: the fake `cme` passes. A missing file, a non-zero exit code and a timeout each raise
    `ConfigurationError` that matches `uv sync`.
  - `test_doctor_and_sync_report_a_cme_that_cannot_start`: `resolve_cme_command` returns a missing path. `--doctor`
    exits with `2` and marks `source:confluence` as failed. A normal run exits with `2` and sends no HTTP request.
- [x] **Step 2:** Run them. Expected: FAIL.
- [x] **Step 3:** Make `fake_cme.py` answer `version` in its default mode. Implement `check_cme_starts`, and call it in
  `create_confluence_source` right after `resolve_cme_command()`. Message:
  `cme cannot start (<cause>); delete .venv and run 'uv sync', or reinstall docvendor`.
- [x] **Step 4:** Run `uv run pytest`. Expected: PASS.

### Task 4: The same line endings on every system

**Files:**
- Modify: `src/docvendor/adapters/processors.py`, `sources/local/source.py`, `sources/confluence/cme_exporter.py`
- Test: `tests/adapters/test_processors.py`

- [x] **Step 1:** Write `test_agent_processor_writes_lf_only`: a staged file with `b"# T\r\n\r\ntext\r\n"` becomes
  `b"# T\n\ntext\n"`. Write `test_markdown_writes_never_translate_newlines`: no `write_text` call in `src` omits
  `newline="\n"`, checked with `ast`. macOS and Linux cannot show the fault at run time.
- [x] **Step 2:** Run them. Expected: FAIL.
- [x] **Step 3:** Pass `newline="\n"` to each `write_text` call. In `AgentMarkdownProcessor.process`, compare the result with
  the untranslated file content, so a file with `\r\n` is always rewritten.
- [x] **Step 4:** Run `uv run pytest`. Expected: PASS.

### Task 5: Pipeline and documents

**Files:**
- Create: `.github/workflows/ci.yml`
- Modify: `README.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, `.github/instructions/adapters.instructions.md`

- [x] **Step 1:** Add the workflow. It runs on every push, with read-only permission, on `ubuntu-latest` and
  `windows-latest`, and does not stop one system when the other fails. Actions: `actions/checkout@v7` and
  `astral-sh/setup-uv@v10.4.2`, which has no shorter current tag. Steps: `uv lock --check`, `uv sync --locked`, ruff format
  check, ruff check, pyrefly, pytest. Linux adds the coverage limit from `CLAUDE.md`.
- [x] **Step 2:** Update the README: Windows support, the `.gitattributes` rule and the new `cme` error. Add the encoding and
  line ending rules to `CLAUDE.md` and both Copilot files.
- [x] **Step 3:** Run the full quality gate from `CLAUDE.md`. Expected: every command passes.
- [x] **Step 4:** After the user approves a push, check that the pipeline passes on Linux and Windows.
