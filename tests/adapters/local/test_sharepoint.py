"""Tests for the addresses of SharePoint documents."""

import pytest

from docvendor.adapters.sources.local.sharepoint import (
    SharePointFile,
    address_key,
    parse_sharepoint_url,
)
from docvendor.domain.errors import ConfigurationError

HOST = "https://contoso.sharepoint.com"
MY_HOST = "https://contoso-my.sharepoint.com"
GUID = "cf6f2e20-8050-439e-bf00-8827ca8bac19"
PLAN = f"{HOST}/sites/home/Shared%20Documents/General/Plan%20C%2B%2B.docx"
PLAN_DOWNLOAD = (
    f"{HOST}/sites/home/_layouts/15/download.aspx"
    "?SourceUrl=/sites/home/Shared%20Documents/General/Plan%20C%2B%2B.docx"
)


@pytest.mark.parametrize(
    "url",
    [
        PLAN,
        f"{PLAN}?web=1#page",
        PLAN.replace("/sites/", "/:w:/r/sites/") + "?d=w123&csf=1&web=1&e=abc",
        f"{HOST}/sites/home/Shared%20Documents/Forms/AllItems.aspx"
        "?id=%2Fsites%2Fhome%2FShared%20Documents%2FGeneral%2FPlan%20C%2B%2B%2Edocx&parent=%2Fx",
        PLAN.replace("https://contoso", "HTTPS://Contoso"),
    ],
)
def test_addresses_with_the_path_name_the_same_document(url: str) -> None:
    assert parse_sharepoint_url(url) == SharePointFile(PLAN, PLAN_DOWNLOAD, "Plan C++.docx")


@pytest.mark.parametrize("prefix", ["", "/:x:/r"])
def test_address_of_the_office_viewer(prefix: str) -> None:
    viewer = f"{prefix}/sites/home/_layouts/15/Doc.aspx?sourcedoc=%7B{GUID.upper()}%7D"
    found = parse_sharepoint_url(f"{HOST}{viewer}&file=Budget%202026.xlsx&action=default")
    assert found == SharePointFile(
        f"{HOST}/sites/home/_layouts/15/Doc.aspx?sourcedoc=%7B{GUID}%7D",
        f"{HOST}/sites/home/_layouts/15/download.aspx?UniqueId={GUID}",
        "Budget 2026.xlsx",
    )


@pytest.mark.parametrize(
    "link",
    [f"{HOST}/:w:/s/home/EaBcD_-1", f"{MY_HOST}/:b:/g/personal/a_b/EaBcD", f"{HOST}/:p:/t/x/E"],
)
def test_sharing_link_hides_the_name(link: str) -> None:
    assert parse_sharepoint_url(f"{link}?e=i3RkU6") == SharePointFile(
        link, f"{link}?download=1", ""
    )


@pytest.mark.parametrize(
    ("url", "site"),
    [
        (f"{HOST}/Shared%20Documents/a.pdf", ""),
        (f"{HOST}/teams/x/Docs/a.pdf", "/teams/x"),
        (f"{MY_HOST}/personal/a_b/Documents/a.pdf", "/personal/a_b"),
    ],
)
def test_the_site_is_part_of_the_download_address(url: str, site: str) -> None:
    download_url = parse_sharepoint_url(url).download_url
    assert download_url.split(".com")[1].startswith(f"{site}/_layouts/15/download.aspx?SourceUrl=/")


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (f"{HOST}/sites/home/SitePages/Home.aspx", "one Word, PowerPoint, Excel or PDF file"),
        (f"{HOST}/sites/home/Shared%20Documents/Forms/AllItems.aspx", "one Word"),
        (f"{HOST}/sites/home/Shared%20Documents/old.doc", "one Word"),
        (f"{HOST}/:f:/s/home/EaBcD", "one Word"),
        (f"{HOST}/:w:/s", "one Word"),
        (f"{HOST}/", "one Word"),
        (f"{HOST}/sites/home/_layouts/15/SignOut.aspx?x=a.docx", "one Word"),
        (f"{HOST}/sites/home/_layouts/15/Doc.aspx?sourcedoc=%7Bx%7D&file=a.docx", "one Word"),
        (f"{HOST}/sites/home/_layouts/15/Doc.aspx?sourcedoc={GUID}&file=a.one", "one Word"),
        (f"{HOST}/sites/%2e%2e/a.docx", "one Word"),
        (f"{HOST}/sites/home%5Cx/a.docx", "one Word"),
        (f"{HOST}/sites/home%2Fx/a.docx", "one Word"),
        (PLAN.replace("contoso.sharepoint.com", "example.com"), "one Word"),
        (PLAN.replace("sharepoint.com", "sharepoint.com.example.com"), "one Word"),
        # SharePoint opens the page behind these, in the browser that is signed in.
        (f"{HOST}/:w:/p/_layouts/15/SignOut.aspx", "one Word"),
        (f"{HOST}/:w:/g/_layouts/15/SignOut.aspx", "one Word"),
        (f"{HOST}/:w:/s/home/SignOut.aspx", "one Word"),
        (f"{HOST}/:w:/s/_api/web", "one Word"),
        (f"{HOST}/:w:/P/home/EaBcD", "one Word"),
        (f"{HOST}/:w:/R/sites/home/SitePages/Home.aspx", "one Word"),
        (f"{HOST}/:w:/x/home/EaBcD", "one Word"),
        # Python sees one host here, but a browser opens example.com.
        ("https://example.com\\x.sharepoint.com/:w:/s/home/EaBcD", "one Word"),
        (f"{MY_HOST}/my?id=%2Fsites%2Fhome%2Fa%2Epdf&listurl=https%3A%2F%2Fexample%2Ecom", "one"),
        (f"{MY_HOST}/my?id=%2Fsites%2Fhome%2Fa%2Epdf&listurl=https%3A%2F%2F%5Bx", "one"),
        (PLAN.replace("https", "http"), "https://"),
        (PLAN.replace(".com", ".com:8443"), "https://"),
    ],
)
def test_other_addresses_are_refused(url: str, message: str) -> None:
    """The browser is signed in, and a pull request can name any address."""
    with pytest.raises(ConfigurationError, match=message):
        parse_sharepoint_url(url)


def test_the_path_names_the_document_before_the_query() -> None:
    """A person who reads the address must see which document it opens."""
    for query in ("id=%2Fsites%2Fhr%2FSecret.docx", f"sourcedoc={GUID}"):
        assert parse_sharepoint_url(f"{PLAN}?{query}") == parse_sharepoint_url(PLAN)


def test_a_broken_address_is_no_document() -> None:
    """It can be in a record that somebody else wrote."""
    assert address_key("https://[x") == "https://[x"


def test_a_document_in_a_subsite() -> None:
    page = f"{HOST}/sites/home/sub%20site/_layouts/15"
    file = parse_sharepoint_url(f"{page}/Doc.aspx?sourcedoc=%7B{GUID}%7D&file=a.docx&action=view")
    assert file.url == f"{page}/Doc.aspx?sourcedoc=%7B{GUID}%7D"
    assert file.download_url == f"{page}/download.aspx?UniqueId={GUID}"


def test_onedrive_shows_a_library_of_a_site() -> None:
    """The document is not on the host of the page."""
    library = "listurl=https%3A%2F%2Fcontoso%2Esharepoint%2Ecom%2Fsites%2Fhome%2FDocs"
    file = parse_sharepoint_url(f"{MY_HOST}/my?id=%2Fsites%2Fhome%2FDocs%2Fa%2Epdf&{library}")
    assert file.url == f"{HOST}/sites/home/Docs/a.pdf"
    own = f"{MY_HOST}/my?id=%2Fpersonal%2Fa_b%2FDocuments%2Fa%2Epdf"
    assert parse_sharepoint_url(own).url == f"{MY_HOST}/personal/a_b/Documents/a.pdf"
