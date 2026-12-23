"""Unit tests for Azure DevOps Git URL parser."""

import re
from dataclasses import replace

import pytest

from docvendor.adapters.sources.azure_devops.url_parser import (
    RepoFileRef,
    parse_repo_file_url,
)
from docvendor.domain.errors import ConfigurationError


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://dev.azure.com/org/proj/_git/repo?path=/docs/guide.md&version=GBmain",
            RepoFileRef(
                org_url="https://dev.azure.com/org",
                project="proj",
                repository="repo",
                file_path="/docs/guide.md",
                version="main",
                version_type="branch",
            ),
        ),
        (
            "https://dev.azure.com/org/_git/proj?path=README.md&version=GTv1.0",
            RepoFileRef(
                org_url="https://dev.azure.com/org",
                project="proj",
                repository="proj",
                file_path="/README.md",
                version="v1.0",
                version_type="tag",
            ),
        ),
        (
            "https://dev.azure.com/org/My%20Proj/_git/repo?path=%2Fdocs%2Fsub%2Fa.md&version=GCabc123",
            RepoFileRef(
                org_url="https://dev.azure.com/org",
                project="My Proj",
                repository="repo",
                file_path="/docs/sub/a.md",
                version="abc123",
                version_type="commit",
            ),
        ),
        (
            "https://org.visualstudio.com/proj/_git/repo?path=/README.md",
            RepoFileRef(
                org_url="https://org.visualstudio.com",
                project="proj",
                repository="repo",
                file_path="/README.md",
            ),
        ),
        (
            "https://org.visualstudio.com/_git/proj?path=/README.md",
            RepoFileRef(
                org_url="https://org.visualstudio.com",
                project="proj",
                repository="proj",
                file_path="/README.md",
            ),
        ),
        (
            "https://org.visualstudio.com/DefaultCollection/proj/_git/repo?path=/README.md",
            RepoFileRef(
                org_url="https://org.visualstudio.com/DefaultCollection",
                project="proj",
                repository="repo",
                file_path="/README.md",
            ),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?path=/docs/C++Guide.md&version=GBfeat/a+b",
            RepoFileRef(
                org_url="https://dev.azure.com/org",
                project="proj",
                repository="repo",
                file_path="/docs/C++Guide.md",
                version="feat/a+b",
                version_type="branch",
            ),
        ),
    ],
)
def test_parse_repo_file_url_valid(url: str, expected: RepoFileRef) -> None:
    assert parse_repo_file_url(url) == expected


def test_repo_file_ref_document_id() -> None:
    ref1 = parse_repo_file_url("https://dev.azure.com/org1/proj/_git/repo?path=/docs/guide.md")
    ref2 = parse_repo_file_url("https://dev.azure.com/org2/proj/_git/repo?path=/docs/guide.md")
    ref_vs = parse_repo_file_url("https://acme.visualstudio.com/proj/_git/repo?path=/docs/guide.md")
    ref_branch = replace(ref1, version="old", version_type="branch")
    ref_tag = replace(ref1, version="old", version_type="tag")
    ref_folder = replace(ref1, file_path="/other/guide.md")
    refs = (ref1, ref2, ref_vs, ref_branch, ref_tag, ref_folder)
    # The ID is the name of the folder with the images, and two entries never share one.
    assert len({ref.document_id for ref in refs}) == len(refs)
    assert all(re.fullmatch(r"guide-[0-9a-f]{10}", ref.document_id) for ref in refs)

    old_address = "https://dev.azure.com/acme/proj/_git/repo?path=/docs/guide.md"
    assert ref_vs.document_id == parse_repo_file_url(old_address).document_id
    long_name = replace(ref1, file_path=f"/{'a' * 300}/{'b' * 300}: draft?.md")
    assert re.fullmatch(r"b{40}-[0-9a-f]{10}", long_name.document_id)


@pytest.mark.parametrize(
    "url",
    [
        "https://dev.azure.com/org/proj/repo?path=/README.md",
        "https://dev.azure.com/org/proj/_git/repo",
        "https://dev.azure.com/org/proj/_git/repo?path=/../secret.md",
        "https://dev.azure.com/org/proj/_git/repo?path=/",
        "https://dev.azure.com/org/proj/_git/repo?path=/README.md&version=XYmain",
        "https://dev.azure.com/org/proj/_git/repo?path=/README.md&version=GB",
        "https://dev.azure.com/org/proj/_git/repo/extra?path=/README.md",
        "https://dev.azure.com/_git/repo?path=/README.md",
        "https://org.visualstudio.com/a/b/c/_git/repo?path=/README.md",
        "https://attacker.example/org/proj/_git/repo?path=/README.md",
        "http://dev.azure.com/org/proj/_git/repo?path=/README.md",
        "https://dev.azure.com:8443/org/proj/_git/repo?path=/README.md",
        "https://dev.azure.com/org/%2e%2e/_git/%2e%2e?path=/a.md",
        "https://dev.azure.com/org/a%2fb/_git/repo?path=/a.md",
        "https://dev.azure.com/org/%20/_git/repo?path=/a.md",
        "https://dev.azure.com/org/proj/_git/repo?path=/docs/%20/a.md",
        "https://a.b.visualstudio.com/proj/_git/repo?path=/a.md",
    ],
)
def test_parse_repo_file_url_invalid(url: str) -> None:
    with pytest.raises(ConfigurationError):
        parse_repo_file_url(url)


def test_parse_repo_file_url_custom_on_prem_server() -> None:
    url = "https://ado.corp:8443/tfs/DefaultCollection/Proj/_git/Repo?path=/docs/C++Guide.md"
    ref = parse_repo_file_url(url, allowed_org_url="https://ado.corp:8443/tfs/DefaultCollection")
    assert ref == RepoFileRef(
        org_url="https://ado.corp:8443/tfs/DefaultCollection",
        project="Proj",
        repository="Repo",
        file_path="/docs/C++Guide.md",
    )

    with pytest.raises(ConfigurationError):
        parse_repo_file_url(url, allowed_org_url="https://ado.corp:8443/tfs/OtherCollection")


@pytest.mark.parametrize(
    "url",
    [
        "https://dev.azure.com/org/My%20Project/_git/repo?path=/docs/C%2B%2B%20%26%20more.md",
        "https://dev.azure.com/org/proj/_git/repo?path=/a.md&version=GBfeature/x%23y",
        "https://dev.azure.com/org/proj/_git/repo?path=/a.md&version=GTv1.0",
        "https://org.visualstudio.com/proj/_git/repo?path=/a.md&version=GCabc123",
    ],
)
def test_web_url_leads_to_the_same_file(url: str) -> None:
    ref = parse_repo_file_url(url)
    assert ref.web_url == url
    assert parse_repo_file_url(ref.web_url) == ref
