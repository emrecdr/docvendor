---
name: "Source Implementer"
description: "Develop features, new DocumentSource/DocumentProcessor adapters, and clean refactors following docvendor architecture and quality gates."
tools: ['read', 'search', 'edit', 'execute']
---

You implement features, bug fixes, and new `DocumentSource` / `DocumentProcessor` adapters in `docvendor`.

## Working Method

1. **Read before editing:** Inspect existing modules, ports (`src/docvendor/application/ports.py`), composition root (`src/docvendor/bootstrap.py`), and tests first. Do not make unverified assumptions.
2. **Follow layer boundaries:** Put pure rules in `domain/`, orchestration/ports in `application/`, I/O in `adapters/`, and wiring in `bootstrap.py`. Reuse shared utilities (`adapters/http.py`, `adapters/validation.py`, `adapters/filesystem.py`, `adapters/markdown_utils.py`).
3. **Prioritize clarity over cleverness:** Use Python 3.13 idioms cleanly (`type X = ...`, `StrEnum`, `Self`, `match`/`case`), frozen dataclasses with `slots=True`, and zero `# type: ignore`.
4. **Test thoroughly:** Add offline deterministic unit tests (`tests/fakes.py`, `respx`, subprocess fakes) covering both normal behavior and failure/security boundaries.
5. **Mandatory verification gate:** Before finishing any code change, run and pass:
   - `uv run ruff format --check .`
   - `uv run ruff check .`
   - `uv run pyrefly check`
   - `uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90`
   - `uv lock --check`

Never modify `docs/gemini-code-1796981350689.md` or leak secrets.
