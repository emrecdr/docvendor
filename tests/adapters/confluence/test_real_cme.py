"""Runs the installed `cme` against a local HTTP server.

`fake_cme.py` cannot show how the real program behaves on a Windows console.
"""

import json
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr

from docvendor.adapters.sources.confluence.cme_exporter import (
    CmeExporter,
    cme_config_file,
    resolve_cme_command,
)
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings

TITLE = "Überblick → 概要"


def _page() -> dict[str, object]:
    html = {"value": "<p>Body text</p>"}
    author = {"displayName": "Author"}
    return {
        "id": "123",
        "type": "page",
        "title": TITLE,
        "space": {"key": "ENG", "name": "ENG", "homepage": {"id": "123"}},
        "_expandable": {"space": "/rest/api/space/ENG"},
        "version": {"number": 1, "when": "2026-12-01T10:00:00.000Z", "by": author},
        "ancestors": [],
        "history": {"createdDate": "2026-12-01T10:00:00.000Z", "createdBy": author},
        "body": {"view": html, "export_view": html, "storage": html, "editor2": {"value": ""}},
        "metadata": {"labels": {"results": []}, "properties": {}},
    }


class _DataCenterHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - inherited name
        """Keep the test output clean."""

    def do_GET(self) -> None:
        match urlsplit(self.path).path:
            case "/rest/api/content/123":
                payload = _page()
            case "/rest/api/space/ENG":
                payload = {"key": "ENG", "name": "ENG", "homepage": {"id": "123"}}
            case _:
                payload = {"results": [], "size": 0, "start": 0, "limit": 50, "_links": {}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode("utf-8"))


@pytest.fixture
def confluence_url() -> Generator[str]:
    server = HTTPServer(("127.0.0.1", 0), _DataCenterHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_real_cme_exports_with_a_windows_console_encoding(
    confluence_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")  # the usual Windows encoding
    settings = ConfluenceSettings(
        base_url=confluence_url, auth_type="datacenter", pat=SecretStr("pat")
    )
    with cme_config_file(settings) as config_path:
        staged = CmeExporter(resolve_cme_command(), config_path).export(
            f"{confluence_url}/pages/viewpage.action?pageId=123",
            "123",
            tmp_path,
            PurePosixPath("assets/123"),
        )
    markdown = staged.markdown_file.read_text(encoding="utf-8")
    assert f"# {TITLE}" in markdown
    assert "Body text" in markdown
