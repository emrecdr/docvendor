"""A local Confluence Data Center server with one page, for tests that run the installed `cme`."""

import json
import ssl
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

TITLE = "Überblick → 概要"
_WHEN = {"number": 1, "when": "2026-12-01T10:00:00.000Z", "by": {"displayName": "Author"}}
# The macro "roadmap" is only in the stored page, as on a server without that app. The view has no
# text for a link to a deleted page, and cme does not copy a caption.
_STORAGE = (
    '<p>Body text</p><ac:structured-macro ac:name="roadmap"/>'
    '<ac:structured-macro ac:name="info"/>'
    '<ac:image><ri:attachment ri:filename="flow.png"/><ac:caption><p>caption</p></ac:caption>'
    '</ac:image><p><ac:link><ri:page ri:content-title="Old"/><ac:plain-text-link-body>'
    "<![CDATA[checklist]]></ac:plain-text-link-body></ac:link></p>"
)
_VIEW = (
    "<p>Body text</p>"
    '<p><img src="/download/attachments/123/flow.png" data-linked-resource-id="501">'
    '<img src="/download/attachments/123/gone.png" data-linked-resource-id="502"></p>'
)


def _attachment(attachment_id: str, title: str) -> dict[str, object]:
    return {
        "id": attachment_id,
        "title": title,
        "version": _WHEN,
        "extensions": {"mediaType": "image/png", "fileSize": 3},
        "_links": {"download": f"/download/attachments/123/{title}"},
        "container": {"id": "123", "title": TITLE},
        "_expandable": {"space": "/rest/api/space/ENG"},
    }


def _page() -> dict[str, object]:
    view = {"value": _VIEW}
    return {
        "id": "123",
        "type": "page",
        "title": TITLE,
        "space": {"key": "ENG", "name": "ENG", "homepage": {"id": "123"}},
        "_expandable": {"space": "/rest/api/space/ENG"},
        "version": _WHEN,
        "ancestors": [],
        "history": {"createdDate": _WHEN["when"], "createdBy": _WHEN["by"]},
        "body": {
            "view": view,
            "export_view": view,
            "storage": {"value": _STORAGE},
            "editor2": {"value": ""},
        },
        "metadata": {"labels": {"results": []}, "properties": {}},
    }


def _list(*results: dict[str, object]) -> dict[str, object]:
    return {"results": results, "size": len(results), "start": 0, "limit": 50, "_links": {}}


class ConfluenceServer(HTTPServer):
    comments_status = 200

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.errors: dict[str, int] = {}  # the HTTP status for each path that must fail
        self._scheme = "http" if tls is None else "https"
        if tls is not None:
            self.socket = tls.wrap_socket(self.socket, server_side=True)

    @property
    def url(self) -> str:
        return f"{self._scheme}://127.0.0.1:{self.server_port}"

    @property
    def page_url(self) -> str:
        return f"{self.url}/pages/viewpage.action?pageId=123"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - inherited name
        """Keep the test output clean."""

    def do_GET(self) -> None:
        assert isinstance(self.server, ConfluenceServer)
        match urlsplit(self.path).path:
            case path if path in self.server.errors:
                self._send_json({"message": "not available"}, self.server.errors[path])
            case "/download/attachments/123/flow.png":
                self._send(200, b"png", "image/png")
            case path if "/download" in path:  # cme tries a second address for a failed download
                self._send(404, b"", "text/plain")
            case "/rest/api/content/123":
                self._send_json(_page())
            case "/rest/api/content/123/child/attachment":
                files = [("501", "flow.png"), ("502", "gone.png"), ("503", "unused.png")]
                self._send_json(_list(*(_attachment(*file) for file in files)))
            case "/rest/api/content/123/child/comment":
                self._send_json(_list({"id": "1"}, {"id": "2"}), self.server.comments_status)
            case "/rest/api/space/ENG":
                self._send_json({"key": "ENG", "name": "ENG", "homepage": {"id": "123"}})
            case _:
                self._send_json(_list())

    def _send_json(self, payload: dict[str, object], status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _send(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def running_server(tls: ssl.SSLContext | None = None) -> Generator[ConfluenceServer]:
    with ConfluenceServer(tls) as server:
        thread = threading.Thread(  # checks often for the end, so that a test need not wait
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
