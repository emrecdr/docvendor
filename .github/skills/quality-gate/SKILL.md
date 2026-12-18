---
name: quality-gate
description: "Run the full docvendor verification suite (ruff formatting/linting, pyrefly static types, pytest branch coverage >= 90%, CLI smoke check, and uv lock check). Use before committing, after refactoring, or to verify CI readiness."
argument-hint: "[--fix]"
user-invocable: true
---

# Full Quality Gate

Execute the project verification pipeline via `uv run`:

1. **Formatting & Linting (`ruff`):**
   - If formatting fixes were requested (`--fix`), run `uv run ruff format .` first.
   - Always verify cleanly with:
     ```bash
     uv run ruff format --check .
     uv run ruff check .
     ```
2. **Static Type Checking (`pyrefly`):**
   ```bash
   uv run pyrefly check
   ```
   Fix any errors cleanly without introducing `# type: ignore` or widening to `Any`.
3. **Tests & Branch Coverage (`pytest` + `test_architecture.py`):**
   ```bash
   uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90
   ```
4. **CLI & Lockfile Smoke Checks:**
   ```bash
   uv run docvendor --help
   uv lock --check
   ```

Report exact test counts, coverage percentage, and any failing check with file and line details.
