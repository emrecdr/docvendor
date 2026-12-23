"""Unit tests for shared Markdown frontmatter, HTML-comment, H1, and code-fence utilities."""

import re

import pytest

from docvendor.adapters.markdown_utils import (
    MARKDOWN_LINK_OR_IMAGE_RE,
    LineKind,
    document_title,
    extract_first_h1,
    frontmatter_end_index,
    iter_markdown_lines,
    mark_indented_code,
    parse_frontmatter,
    strip_html_comment_line,
    sub_links,
)


def test_frontmatter_end_index_delimiters() -> None:
    assert frontmatter_end_index([]) == 0
    assert frontmatter_end_index(["# Heading\n"]) == 0
    assert frontmatter_end_index(["---\n", "title: Unclosed\n"]) == 0
    assert frontmatter_end_index(["---\n", "\n", "# Not Frontmatter\n", "---\n"]) == 0
    assert frontmatter_end_index(["---\n", "1: bad_key\n", "---\n", "# Body\n"]) == 0
    assert frontmatter_end_index(["---\n", "bad: [\n", "---\n", "# Body\n"]) == 0

    lines_dash = ["---\n", "title: Sample\n", "---\n", "# Body\n"]
    assert frontmatter_end_index(lines_dash) == 3

    lines_dot = ["---\n", "title: Sample\n", "...\n", "# Body\n"]
    meta, body_start = parse_frontmatter(lines_dot)
    assert meta == {"title": "Sample"}
    assert body_start == 3
    assert lines_dot[body_start:] == ["# Body\n"]

    bom_lines = ["\ufeff---\n", "title: BOM Sample\n", "---\n", "# Body\n"]
    bom_meta, bom_start = parse_frontmatter(bom_lines)
    assert bom_meta == {"title": "BOM Sample"}
    assert bom_start == 3


def test_strip_html_comment_line_and_extract_first_h1() -> None:
    assert strip_html_comment_line("<!-- one --> <!-- two --> Real", False) == ("Real", False)
    assert strip_html_comment_line("<!-- start", False) == ("", True)
    assert strip_html_comment_line("mid", True) == ("", True)
    assert strip_html_comment_line("end --> <!-- next", True) == ("", True)
    assert strip_html_comment_line("done --> After", True) == ("After", False)

    h1 = extract_first_h1(
        [
            "```bash",
            "# Inside Code",
            "```",
            "<!-- comment --> <!-- second -->",
            "# Actual Heading",
            "# Second Heading",
        ]
    )
    assert h1 == "Actual Heading"
    assert extract_first_h1(["Plain text only"]) is None


def test_iter_markdown_lines_tracks_backtick_and_tilde_fences() -> None:
    lines = [
        "# Title\n",
        "````markdown\n",
        "```\n",
        "nested ticks\n",
        "````\n",
        "~~~bash\n",
        "echo hi\n",
        "~~~\n",
        "After.\n",
    ]
    observed = list(iter_markdown_lines(lines))
    assert observed == [
        (LineKind.TEXT, "# Title\n"),
        (LineKind.FENCE_OPEN, "````markdown\n"),
        (LineKind.FENCE_BODY, "```\n"),
        (LineKind.FENCE_BODY, "nested ticks\n"),
        (LineKind.FENCE_CLOSE, "````\n"),
        (LineKind.FENCE_OPEN, "~~~bash\n"),
        (LineKind.FENCE_BODY, "echo hi\n"),
        (LineKind.FENCE_CLOSE, "~~~\n"),
        (LineKind.TEXT, "After.\n"),
    ]


def test_iter_markdown_lines_fence_rules() -> None:
    kinds = [
        kind
        for kind, _ in iter_markdown_lines(
            ["```x``` is inline code\n", "    ```diff\n", "    + added\n", "    ```\n"]
        )
    ]
    assert kinds == [
        LineKind.TEXT,
        LineKind.FENCE_OPEN,
        LineKind.FENCE_BODY,
        LineKind.FENCE_CLOSE,
    ]


def _kinds(text: str) -> list[LineKind]:
    lines = mark_indented_code(iter_markdown_lines(text.splitlines()))
    return [kind for kind, line in lines if line.strip()]


@pytest.mark.parametrize(
    "text",
    [
        "    code",
        "text\n\n    code",
        "# Title\n    code",
        "text\n\n\tcode",
        "- item\n\n      code",
        "1. item\n\n       code",
        "- item\n\ntext\n\n    code",
        "```\nx\n```\n    code",
        "    code\n\n\n    code",
        '=== "Tab"\n\n        code',
    ],
)
def test_iter_markdown_lines_finds_indented_code(text: str) -> None:
    assert _kinds(text)[-1] is LineKind.INDENTED_CODE


@pytest.mark.parametrize(
    "text",
    [
        "   text",
        "text\n    continued",
        "- item\n    * nested",
        "- item\n\n    second paragraph",
        "1. item\n\n    second paragraph",
        "- a\n  - b\n    - c\n      - d\n\n        second paragraph",
        "10. item\n\n    - nested\n\n      second paragraph",
        "-\n    item",
        '=== "Tab"\n\n    text of the tab',
        "!!! note\n\n    text of the note",
        "!!!note\n\n    text of the note",
        '??? tip "Title"\n    text\n\n    more text',
    ],
)
def test_iter_markdown_lines_does_not_take_list_text_for_code(text: str) -> None:
    assert set(_kinds(text)) == {LineKind.TEXT}


def test_iter_markdown_lines_finds_indented_code_only_on_request() -> None:
    # MkDocs indents the content of tabs and notes like code. Its links must still be found.
    text = '=== "Linux"\n\n    ![Flow](flow.png)'
    assert {kind for kind, _ in iter_markdown_lines(text.splitlines())} == {LineKind.TEXT}


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("[a](x.md)", "[a](NEW)"),
        ("[`a.md`](x.md) and `code`", "[`a.md`](NEW) and `code`"),
        ("`[a](x.md)` [b](x.md)", "`[a](x.md)` [b](NEW)"),
        ("``a ` b`` [see `a` or `b`](x.md) `c`", "``a ` b`` [see `a` or `b`](NEW) `c`"),
        ("[a](x`y`z) [b](x.md)", "[a](x`y`z) [b](NEW)"),
        ("nul \0 [`a`](x.md) \0", "nul \0 [`a`](NEW) \0"),
        ("no link `a`", "no link `a`"),
    ],
)
def test_sub_links_skips_inline_code_but_not_a_label_with_code(line: str, expected: str) -> None:
    def _replace(match: re.Match[str]) -> str:
        return f"{match[1]}[{match[2]}](NEW)"

    assert sub_links(MARKDOWN_LINK_OR_IMAGE_RE, _replace, line) == expected


@pytest.mark.parametrize(
    ("markdown", "title"),
    [
        ("Text first.\n\n# Guide #\n\n# Second\n", "Guide"),
        ("---\ntitle: ' From the  frontmatter '\n---\n# Guide\n", "From the frontmatter"),
        ("---\ntitle: 2026\nowner: me\n---\n# Guide\n", "Guide"),
        ("# **DOXY\\_ERROR** in [C\\# code](https://x.example)\n", "DOXY_ERROR in C# code"),
        ('# <a name="top"></a>Use `*.md` in a \\<b> tag\n', "Use *.md in a <b> tag"),
        ("```\n# not a heading\n```\n## Section\n", None),
        ('# <a name="top"></a>\n', None),
        ("", None),
    ],
)
def test_document_title_is_plain_text(markdown: str, title: str | None) -> None:
    assert document_title(markdown) == title
