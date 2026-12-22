"""Runs the installed `cme` against a local HTTP server.

`fake_cme.py` cannot show how the real program behaves on a Windows console.
"""

from pathlib import Path, PurePosixPath

import pytest
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings
from docvendor.domain.errors import ExportError
from tests.confluence_server import TITLE, ConfluenceServer


@pytest.mark.parametrize("fail_on_missing", [False, True])
def test_real_cme_exports_with_a_windows_console_encoding(
    confluence: ConfluenceServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_on_missing: bool,
) -> None:
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")  # the usual Windows encoding
    settings = ConfluenceSettings(
        base_url=confluence.url, auth_type="datacenter", pat=SecretStr("pat")
    )
    with cme_config_file(settings) as config_path:
        exporter = CmeExporter(
            resolve_cme_command(), config_path, fail_on_missing_attachments=fail_on_missing
        )
        export = (confluence.page_url, "123", tmp_path, PurePosixPath("assets/123"))
        if fail_on_missing:
            with pytest.raises(ExportError, match=r"assets/123/502\.png"):
                exporter.export(*export)
            return
        staged = exporter.export(*export)
    markdown = staged.markdown_file.read_text(encoding="utf-8")
    assert f"# {TITLE}" in markdown
    assert "Body text" in markdown
