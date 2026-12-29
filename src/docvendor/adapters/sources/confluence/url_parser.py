"""Turns a Confluence page URL into a page reference. Pure functions, no I/O."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

from docvendor.domain.errors import ConfigurationError

_PAGES_PATH = re.compile(r"/pages/(\d+)(?:/|$)")
_EDIT_V2_PATH = re.compile(r"/pages/edit-v2/(\d+)(?:/|$)")
_DISPLAY_PATH = re.compile(r"/display/([^/]+)/([^/]+)/?$")
_SHORT_LINK_PATH = re.compile(r"/x/[^/]+/?$")  # "Copy link": Cloud /wiki/x/<code>, DC /x/<code>


@dataclass(frozen=True, slots=True)
class PageIdRef:
    page_id: str


@dataclass(frozen=True, slots=True)
class SpaceTitleRef:
    space_key: str
    title: str


type PageRef = PageIdRef | SpaceTitleRef


def page_name(url: str) -> str:
    """Return the title that the address of a page has, or a name with the page id."""
    page = parse_page_url(url)
    if isinstance(page, SpaceTitleRef):
        return page.title
    last = unquote_plus(urlsplit(url).path.rstrip("/").rpartition("/")[2])
    has_title = last != page.page_id and not last.endswith(".action")
    return last if has_title else f"page-{page.page_id}"


def parse_page_url(url: str) -> PageRef:
    """Parse Cloud `/pages/<id>/...`, `?pageId=<id>` or DC `/display/<SPACE>/<Title>` URLs."""
    parts = urlsplit(url)
    query_params = parse_qs(parts.query)
    page_ids = next(
        (values for key, values in query_params.items() if key.lower() == "pageid"),
        [],
    )
    if page_ids and page_ids[0].isdigit():
        return PageIdRef(page_ids[0])
    if match := _PAGES_PATH.search(parts.path):
        return PageIdRef(match.group(1))
    if _EDIT_V2_PATH.search(parts.path):
        raise ConfigurationError(
            "Unsupported Confluence editor URL ('/pages/edit-v2/...'); "
            f"copy the view URL ('/pages/<id>/...') instead: {url}"
        )
    if match := _DISPLAY_PATH.search(parts.path):
        return SpaceTitleRef(space_key=unquote(match.group(1)), title=unquote_plus(match.group(2)))
    if _SHORT_LINK_PATH.search(parts.path):
        raise ConfigurationError(
            "Unsupported Confluence short link ('/x/...'); open it in a browser and copy "
            f"the page URL ('/pages/<id>/...' or '?pageId=<id>') instead: {url}"
        )
    raise ConfigurationError(
        "Unsupported Confluence page URL (expected /pages/<id>/, ?pageId=<id> "
        f"or /display/<SPACE>/<Title>): {url}"
    )
