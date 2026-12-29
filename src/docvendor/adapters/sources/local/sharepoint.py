"""Reads the address of a SharePoint document. Sends no request."""

import re
from contextlib import suppress
from pathlib import PurePosixPath
from typing import NamedTuple
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import UUID

from docvendor.adapters.http import effective_port
from docvendor.adapters.sources.local.file_types import OFFICE_SUFFIXES
from docvendor.domain.errors import ConfigurationError

_HOST_RE = re.compile(r"[a-z0-9-]+\.sharepoint\.com")
_SITE_FOLDERS = frozenset({"personal", "sites", "teams"})
# The first part of a copied link: ":w:" is Word, and ":f:" is a folder.
_LINK_KIND_RE = re.compile(r":[a-z]:")
_DOCUMENT_KINDS = frozenset({":b:", ":p:", ":w:", ":x:"})
# After the kind of a sharing link: a site, a team, or no name of a site.
_SHARING_SCOPES = frozenset({"g", "s", "t"})
_SHARING_CODE_RE = re.compile(r"[A-Za-z0-9_-]+")
_UNSAFE_NAME_RE = re.compile(r"\.{0,2}|.*[/\\\x00-\x1f].*", re.DOTALL)
_NOT_A_DOCUMENT = "Use the SharePoint address of one Word, PowerPoint, Excel or PDF file"


class SharePointFile(NamedTuple):
    url: str  # for the record; two addresses of one document give the same one
    download_url: str
    name: str  # empty when the address hides it


def is_sharepoint(host: str) -> bool:
    """Python and a browser can see another host in one address, for example after a backslash."""
    return _HOST_RE.fullmatch(host) is not None


def is_sharing_link(url: str) -> bool:
    """For an address of `parse_sharepoint_url`. Some of these links open it for everyone."""
    return _LINK_KIND_RE.match(urlsplit(url).path.removeprefix("/")) is not None


def _origin(url: str) -> str:
    host = urlsplit(url).hostname or ""
    if not is_sharepoint(host):
        raise ConfigurationError(_NOT_A_DOCUMENT)
    return f"https://{host}"


def _site(segments: list[str]) -> str:
    """The path of the site. Its files have their download address below it."""
    if len(segments) > 1 and segments[0].lower() in _SITE_FOLDERS:
        return f"/{quote(segments[0])}/{quote(segments[1])}"
    return ""


def _is_sharing_code(scope: str, names: list[str], origin: str) -> bool:
    """SharePoint opens any page behind some links, for example the one that signs out."""
    scopes = _SHARING_SCOPES | ({"p"} if origin.endswith("-my.sharepoint.com") else set())
    return (
        scope in scopes
        and not any(name.startswith("_") for name in names)
        and _SHARING_CODE_RE.fullmatch(names[-1]) is not None
    )


def _names(path: str) -> list[str]:
    """The decoded parts of an encoded path."""
    names = [unquote(name) for name in path.removeprefix("/").split("/")]
    if any(_UNSAFE_NAME_RE.fullmatch(name) for name in names):
        raise ConfigurationError(_NOT_A_DOCUMENT)
    return names


def _is_document(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in OFFICE_SUFFIXES


def _require_document(name: str) -> None:
    if not _is_document(name):
        raise ConfigurationError(_NOT_A_DOCUMENT)


def _viewed_file(origin: str, site: str, query: dict[str, list[str]]) -> SharePointFile:
    """The address of the Office viewer has the id of the document instead of its path."""
    try:
        document_id = UUID(query["sourcedoc"][0])
    except ValueError:
        raise ConfigurationError(_NOT_A_DOCUMENT) from None
    name = query.get("file", [""])[0]
    if name:
        _require_document(name)
    pages = f"{origin}{site}/_layouts/15"
    return SharePointFile(
        f"{pages}/Doc.aspx?sourcedoc=%7B{document_id}%7D",
        f"{pages}/download.aspx?UniqueId={document_id}",
        name,
    )


def parse_sharepoint_url(url: str) -> SharePointFile:
    """Return how to download the document at `url`. Refuse every other address.

    The browser that opens the address is signed in, and the address can come from an AI agent or
    a pull request. So docvendor builds the address of a download, and never opens `url` itself.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or effective_port(parts) != 443:
        raise ConfigurationError("A SharePoint address must start with https:// and have no port")
    origin = _origin(url)
    query = parse_qs(parts.query)
    segments = _names(parts.path)
    if _LINK_KIND_RE.fullmatch(segments[0]):
        if segments[0] not in _DOCUMENT_KINDS or len(segments) < 3:
            raise ConfigurationError(_NOT_A_DOCUMENT)
        scope = segments[1].lower()
        if scope != "r":  # a sharing link has a code instead of the path
            if not _is_sharing_code(scope, segments[2:], origin):
                raise ConfigurationError(_NOT_A_DOCUMENT)
            link = f"{origin}{quote('/' + '/'.join(segments), safe='/:')}"
            return SharePointFile(link, f"{link}?download=1", "")
        segments = segments[2:]
    folders = [segment.lower() for segment in segments]
    if "sourcedoc" in query and "_layouts" in folders:
        # Everything before it is the site, also a site in another site.
        site = "".join(f"/{quote(name)}" for name in segments[: folders.index("_layouts")])
        return _viewed_file(origin, site, query)
    if "id" in query and not _is_document(segments[-1]):  # the preview in a document library
        segments = _names(quote(query["id"][0]))
        if "listurl" in query:  # OneDrive shows a library of a site, which is on another host
            try:
                origin = _origin(query["listurl"][0])
            except ValueError:
                raise ConfigurationError(_NOT_A_DOCUMENT) from None
    _require_document(segments[-1])
    path = quote("/" + "/".join(segments))
    return SharePointFile(
        f"{origin}{path}",
        f"{origin}{_site(segments)}/_layouts/15/download.aspx?SourceUrl={path}",
        segments[-1],
    )


def clean_address(url: str) -> str:
    """The same address for the links to one document. Another address than SharePoint stays."""
    with suppress(ConfigurationError, ValueError):
        return parse_sharepoint_url(url).url
    return url


def address_key(url: str) -> str:
    """For a comparison. SharePoint ignores the case of a path, but a sharing link has a code."""
    try:
        address = parse_sharepoint_url(url).url
    except ConfigurationError, ValueError:
        return url
    return address if is_sharing_link(address) else address.lower()
