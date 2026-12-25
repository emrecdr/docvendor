"""Unit tests for the conversion report of `docvendor fetch`."""

from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.conversion_report import ConversionReportProcessor, missing_words
from docvendor.domain.models import (
    DocumentEntry,
    Finding,
    FindingKind,
    SourceKind,
    StagedDocument,
)
from tests.fakes import make_remote

ENTRY = DocumentEntry(SourceKind.CONFLUENCE, "https://x/pages/1", PurePosixPath("source.md"))


def _report(tmp_path: Path, markdown: str, *findings: Finding) -> ConversionReportProcessor:
    file = tmp_path / "document.md"
    file.write_text(markdown, encoding="utf-8", newline="\n")
    processor = ConversionReportProcessor()
    processor.process(StagedDocument(file, findings=findings), ENTRY, make_remote())
    return processor


def _check_texts(processor: ConversionReportProcessor) -> list[str]:
    return [finding.text for finding in processor.findings if finding.kind is FindingKind.CHECK]


def test_report_lists_general_findings(tmp_path: Path) -> None:
    (tmp_path / "attachments/1").mkdir(parents=True)
    (tmp_path / "attachments/1/flow chart.png").write_bytes(b"png")
    report = _report(
        tmp_path,
        "| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
        "![Flow](attachments/1/flow%20chart.png)\n"
        "![Gone](img/gone.png) and ![Web](https://example.com/web.png)\n\n"
        "[Next](../next.md), [Top](#top), [Site](https://example.com) and `[code](code.md)`\n\n"
        "```markdown\n![fence](fence.png)\n| x | y |\n| --- | --- |\n```\n",
    )
    checks = _check_texts(report)
    assert len(checks) == 3
    assert "img/gone.png" in checks[0]
    assert "https://example.com/web.png" in checks[1]
    assert "../next.md" in checks[2]
    assert "Tables: 1. Images: 3." in report.text


def test_report_finds_every_form_of_image_and_link(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        "---\nlogo: '![x](front.png)'\n---\n"
        '<img src="html.png" width="20"> <a href="html.md">More</a>\n'
        "![Sized](sized.png =300x200)\n"
        "[![Badge](badge.png)](badge.md)\n"
        "![Ref][pic] and [Text][doc]\n\n"
        "![Repo](/.attachments/repo.png)\n\n"
        "[pic]: ref.png\n[doc]: ref.md\n",
    )
    text = "\n".join(_check_texts(report))
    for image in ("html.png", "sized.png", "badge.png", "ref.png", "/.attachments/repo.png"):
        assert f"Image is not saved: `{image}`" in text
    for link in ("html.md", "badge.md", "ref.md"):
        assert f"`{link}`" in text
    assert "front.png" not in text
    assert "Images: 5." in report.text


def test_report_finds_less_common_forms(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        "![Shortcut] and [`code`](code-label.md) and [empty]( )\n\n"
        '<img\n  src="lines.png"\n  width="3">\n<img src=unquoted.png>\n'
        '<img src="with space.png">\n\n'
        "A footnote[^1].\n\n"
        "[^1]: Explained in [the guide](footnote.md)\n"
        "[Shortcut]: https://example.com/shortcut.png\n",
    )
    assert sorted(_check_texts(report)) == [
        "Image is not saved: `https://example.com/shortcut.png`",
        "Image is not saved: `lines.png`",
        "Image is not saved: `unquoted.png`",
        "Image is not saved: `with space.png`",
        "The target of this link was not fetched: `code-label.md`",
        "The target of this link was not fetched: `footnote.md`",
    ]


def test_report_layout(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        "# Title\n",
        Finding(FindingKind.CHECK, 'Header text is missing: "Line one\nLine two"'),
        Finding(FindingKind.CHANGED, "Merged cells: 2"),
    )
    assert report.text == (
        "# Conversion report\n\n"
        "Source: https://x/pages/1\n\n"
        "## Check by hand\n\n"
        '- [ ] Header text is missing: "Line one Line two"\n\n'
        "## Changed during conversion\n\n"
        "- Merged cells: 2\n\n"
        "## Totals\n\n"
        "Tables: 0. Images: 0.\n"
    )

    clean = _report(tmp_path, "# Title\n")
    assert clean.findings == ()
    assert "No loss was found automatically. Compare source.md with the original." in clean.text
    assert "## Check by hand" not in clean.text
    assert "## Changed" not in clean.text


def test_a_character_without_a_form_does_not_make_a_word_missing() -> None:
    assert missing_words("docu\u200bmen\u00adtation", "documentation") == ()


def test_lost_words_are_named_before_lost_numbers() -> None:
    (finding,) = missing_words("10 v2 beta -5 alpha", "")
    assert finding.text.endswith(": 5, for example `alpha`, `beta`, `-5`, `10`, `v2`")


@pytest.mark.parametrize(
    ("original", "markdown", "lost"),
    [
        ("limit 1.5 of 2", "limit 15 of 2", "1.5"),
        ("at -5 or \u22125", "at 5 or 5", "-5"),
        ("step 7", "step", "7"),
        ("40% of 1,000.50", "40 of 1,000", "1,000.50"),
        ("v1.2.3", "v1.2.4", "v1.2.3"),
    ],
)
def test_a_lost_number_is_reported(original: str, markdown: str, lost: str) -> None:
    found = "".join(finding.text for finding in missing_words(original, markdown))
    assert f"`{lost}`" in found


@pytest.mark.parametrize(
    ("original", "markdown"),
    [
        ("pages 3-5, on 2026-12-25", "pages 3-5, on 2026-12-25."),
        ("10 m2 and -5", "10 m<sup>2</sup> and **-5**"),
        ("total 7.", "| total | 7 |"),
        ("7", "1. 7"),
    ],
)
def test_a_number_that_is_kept_is_not_reported(original: str, markdown: str) -> None:
    assert missing_words(original, markdown) == ()
