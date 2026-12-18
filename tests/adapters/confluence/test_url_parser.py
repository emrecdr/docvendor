"""Unit tests for Confluence URL parser."""

import pytest

from docvendor.adapters.sources.confluence.url_parser import (
    PageIdRef,
    PageRef,
    SpaceTitleRef,
    parse_page_url,
)
from docvendor.domain.errors import ConfigurationError


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://company.atlassian.net/wiki/spaces/ENG/pages/123456789/Architecture+Overview",
            PageIdRef("123456789"),
        ),
        (
            "https://company.atlassian.net/wiki/spaces/ENG/pages/123456789",
            PageIdRef("123456789"),
        ),
        (
            "https://confluence.example.com/pages/viewpage.action?pageid=42",
            PageIdRef("42"),
        ),
        (
            "https://confluence.example.com/display/ENG/Deployment+Runbook",
            SpaceTitleRef("ENG", "Deployment Runbook"),
        ),
        (
            "https://example.com/confluence/display/ENG/My%20Page",
            SpaceTitleRef("ENG", "My Page"),
        ),
    ],
)
def test_parse_page_url_valid(url: str, expected: PageRef) -> None:
    assert parse_page_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/wiki/spaces/ENG/overview",
        "https://example.com/pages/abc/Title",
    ],
)
def test_parse_page_url_invalid(url: str) -> None:
    with pytest.raises(ConfigurationError, match="Unsupported Confluence page URL"):
        parse_page_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://company.atlassian.net/wiki/x/AQAAAA",
        "https://confluence.corp.example/x/AbCdEf/",
        "https://confluence.corp.example/confluence/x/AbCdEf",
    ],
)
def test_parse_page_url_short_link_gives_actionable_hint(url: str) -> None:
    with pytest.raises(ConfigurationError, match=r"short link \('/x/\.\.\.'\)"):
        parse_page_url(url)


def test_parse_page_url_edit_v2_gives_actionable_hint() -> None:
    with pytest.raises(ConfigurationError, match="editor URL"):
        parse_page_url("https://company.atlassian.net/wiki/spaces/ENG/pages/edit-v2/123456")
