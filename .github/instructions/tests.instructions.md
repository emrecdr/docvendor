---
name: "Test Suite Standards"
description: "Keep pytest suites fast, offline, deterministic, and aligned with tests/test_architecture.py."
applyTo: "tests/**/*.py"
---

# Testing Guidelines

- **Keep tests offline and deterministic:** Never make live HTTP or CLI network calls in pytest.
  - Reuse `FakeSource`, `InMemoryStateRepository`, `FakeDocumentWriter`, `make_remote`, and `make_record` from `tests/fakes.py` for domain/application tests.
  - Build Word, PowerPoint, Excel and PDF files in memory with `make_docx`, `make_pptx`, `make_xlsx` and `make_pdf` from `tests/office_files.py`. `live_elements` and `rendered_elements` show what a reader of the Markdown gets. Do not commit binary files.
  - Use `respx.mock()` for `httpx` tests and local fakes (`tests/adapters/confluence/fake_cme.py`, `tests/adapters/azure_devops/fake_az.py`, `tests/adapters/local/fake_browser.py`) for subprocess adapters. There are two exceptions, both against a server on `127.0.0.1`: `test_real_cme.py` runs the installed `cme`, and the tests with the fixture `installed_browser` run the installed browser.
  - No test may open a browser window. The fixture `no_browser` stops it.
  - Create symlinks with the `make_symlink` fixture, which skips the test where Windows refuses them.
- **Test failure & security boundaries:** Cover non-UTF-8 files, YAML/Pydantic schema errors, path traversal/symlink escapes, `3xx` redirects, retries/`Retry-After`, local SHA-256 drift, and interruption handling.
- **Maintain quality thresholds:** Keep total branch coverage `>= 90%` (`uv run pytest --cov=docvendor --cov-report=term-missing --cov-fail-under=90`).
- **Update architecture guards:** When adding a new third-party dependency used by adapters, add its module name to `INFRASTRUCTURE` in `tests/test_architecture.py`. When adding a `SourceKind`, `test_every_source_kind_has_a_factory` requires registering its factory in `SOURCE_FACTORIES` in `src/docvendor/bootstrap.py`, and `test_ping_checks_every_source_with_a_sign_in` requires a check in `CONNECTION_CHECKS`, except for a source without a sign-in.
