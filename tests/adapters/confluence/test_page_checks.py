"""Unit tests for the Confluence part of the conversion report."""

from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.sources.confluence.api_client import PageAttachment
from docvendor.adapters.sources.confluence.page_checks import (
    attachment_findings,
    confluence_link_findings,
    lost_text_findings,
    storage_findings,
)
from docvendor.domain.models import Finding, FindingKind
from tests.office_files import live_elements


def _texts(findings: tuple[Finding, ...], kind: FindingKind = FindingKind.CHECK) -> list[str]:
    return [finding.text for finding in findings if finding.kind is kind]


def test_storage_findings() -> None:
    findings = storage_findings(
        '<ac:structured-macro ac:name="info"><ac:rich-text-body>'
        '<ac:structured-macro ac:schema-version="1" data-x="a > b" ac:name="roadmap"/>'
        "</ac:rich-text-body></ac:structured-macro>"
        '<ac:structured-macro\n  ac:name="roadmap"></ac:structured-macro>'
        '<ac:macro ac:name="old-gallery"/>'
        '<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA['
        '<ac:structured-macro ac:name="in-code"/>\n<td colspan="2">'
        "]]></ac:plain-text-body></ac:structured-macro>"
        '<ac:adf-extension><ac:adf-node type="panel"/></ac:adf-extension>'
        '<table><tr><th colspan="2" rowspan="3">A</th><td colspan="1">B</td></tr>'
        '<tr><td class="x" rowspan="2">C</td></tr></table>'
    )
    assert _texts(findings) == [
        "Macro `adf-extension`: 1",
        "Macro `old-gallery`: 1",
        "Macro `roadmap`: 2",
    ]
    assert _texts(findings, FindingKind.CHANGED) == [
        "Merged table cells: 2. The value is repeated in each cell that it covers."
    ]
    assert storage_findings('<p>Text</p><ac:structured-macro ac:name="toc"/>') == ()


def test_words_of_the_page_that_are_lost_are_reported() -> None:
    storage = (
        "<h1>First&nbsp;title</h1>"
        "<p>a <strong>bo</strong>ld word &lt;tool&gt; snake_case<br/>x1</p>"
        '<ac:link><ri:page ri:content-title="Hidden"/><ac:plain-text-link-body>'
        "<![CDATA[the > link]]></ac:plain-text-link-body></ac:link>"
        '<ac:structured-macro ac:name="code">'
        '<ac:parameter ac:name="language">python</ac:parameter>'
        "<ac:plain-text-body><![CDATA[a*b = <p>code</p>]]></ac:plain-text-body>"
        "</ac:structured-macro><ac:task-list><ac:task><ac:task-id>77</ac:task-id>"
        "<ac:task-status>incomplete</ac:task-status><ac:task-body>do it</ac:task-body></ac:task>"
        "</ac:task-list><p><ac:placeholder>type here</ac:placeholder></p>"
        '<p><code>Widget</code>s <a href="https://example.com">ticket</a>s</p><ac:adf-extension>'
        "<ac:adf-content>careful</ac:adf-content><ac:adf-fallback>careful</ac:adf-fallback>"
        "</ac:adf-extension>"
    )
    kept = "# First title\n\na **bo**ld word \\<tool\\> snake\\_case\nx1\n- [ ] do it\n"
    kept += "`Widget`s [ticket](https://example.com)s\ncareful\n"
    assert lost_text_findings(storage, f"{kept}[the > link](https://example.com)\n") == ()
    assert _texts(lost_text_findings(storage, f"{kept}[Page not accessible (ID: 4)]\n")) == [
        "Words or numbers that are not in the Markdown file: 2, for example `link`, `the`"
    ]


def test_attachment_findings(tmp_path: Path) -> None:
    prefix = PurePosixPath("attachments/123")
    folder = tmp_path / prefix
    folder.mkdir(parents=True)
    for name in ("f-1.png", "3.png", "5.xlsx"):
        (folder / name).write_bytes(b"file")
    findings = attachment_findings(
        [
            PageAttachment("att1", "f-1", "linked by file id.png"),
            PageAttachment("2", None, "failed.png"),
            PageAttachment("3", None, "linked by id.png"),
            PageAttachment("4", None, "not saved.png"),
            PageAttachment("5", None, "saved.xlsx"),
        ],
        "---\ntitle: T\n---\n![a](attachments/123/f-1.png) ![b](./attachments/123/2.png)\n"
        "[c](attachments/123/3.png) [other](https://example.com/4.png)\n"
        "`[x](attachments/123/5.xlsx)`\n",
        tmp_path,
        prefix,
    )
    assert _texts(findings) == [
        "Attachment is not saved: `failed.png`",
        "Attachment is not linked in source.md and not saved: `not saved.png`",
        "Attachment is not linked in source.md: `saved.xlsx`, saved as `attachments/123/5.xlsx`",
    ]


def test_a_name_on_confluence_stays_code_in_the_report(tmp_path: Path) -> None:
    name = "a` <img src=x> `b"
    macro = f'<ac:structured-macro ac:name="{name}"/>'
    attachment = PageAttachment("1", None, name)
    findings = attachment_findings([attachment], "", tmp_path, PurePosixPath("attachments/1"))
    texts = _texts(storage_findings(macro) + findings)
    assert len(texts) == 2
    assert live_elements("\n".join(texts)) == set()


def test_attachment_findings_without_a_folder(tmp_path: Path) -> None:
    findings = attachment_findings(
        [PageAttachment("2", None, "failed.png")], "# T\n", tmp_path, PurePosixPath("attachments/1")
    )
    assert len(findings) == 1


@pytest.mark.parametrize(
    ("wiki_url", "page"),
    [
        (
            "https://company.atlassian.net/wiki",
            "https://company.atlassian.net/wiki/spaces/A/pages/1",
        ),
        ("https://confluence.example.com", "https://confluence.example.com/display/A/Title"),
        ("https://example.com:8443/confluence", "https://example.com:8443/confluence/x/AbC"),
    ],
)
def test_confluence_link_findings(wiki_url: str, page: str) -> None:
    findings = confluence_link_findings(
        f"[Page]({page}) and again [Page]({page})\n<{page}?a=1>\n"
        f"![Image]({page}/a.png)\n`[code]({page}?code)`\n[Broken](https://[x)\n"
        "[Jira](https://company.atlassian.net/browse/P-1) [Other](https://other.example.com/wiki/x)\n"
        "[Local](attachments/1.png) [Top](#top)\n",
        wiki_url,
    )
    assert sorted(_texts(findings)) == [
        f"Link still points to Confluence: `{page}?a=1`",
        f"Link still points to Confluence: `{page}`",
    ]
