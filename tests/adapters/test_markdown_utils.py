"""Unit tests for shared Markdown frontmatter, HTML-comment, H1, and code-fence utilities."""

from docvendor.adapters.markdown_utils import (
    LineKind,
    extract_first_h1,
    frontmatter_end_index,
    iter_markdown_lines,
    parse_frontmatter,
    strip_html_comment_line,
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
