"""Tests for the marks that an author typed, next to the Markdown of a converter."""

import pytest

from docvendor.adapters.typed_marks import (
    escape_literal_text,
    escape_typed_marks,
    mark_typed,
    mark_typed_formula,
    mark_typed_picture_text,
    restore_typed_marks,
)


@pytest.mark.parametrize(
    ("text", "escaped"),
    [
        ("<\u200bb>", "\\<b>"),
        ("![a]\u00ad(b)", "![a]\\(b)"),
        ("`<b>`\u2060` c", "\\`\\<b>\\`\\` c"),
        ("<\U000e0041b> c", "\\<b> c\U000e0020"),
        ("a\u2028<b", "a\n\\<b"),
        ("[a]\r[b]: c", "[a]\n[b]\\: c"),
        ("C:\\<b> D:\\dir a < b", "C:\\\\\\<b> D:\\dir a < b"),
        ("\\`<b>`", "\\\\`<b>`"),
        ("`<a>` b\n`<c>` ` d", "`<a>` b\n`<c>` \\` d"),
        ("` a\n`<b>`", "\\` a\n`<b>`"),
        ("Moody`s <b>\n\nMoody`s", "Moody`s \\<b>\n\nMoody`s"),
        ("a | b\n--- | ---\n`c | <d>`", "a | b\n--- | ---\n\\`c | \\<d>\\`"),
        ("a | b\n-|-\n`c | <d>`", "a | b\n-|-\n\\`c | \\<d>\\`"),
        ("a |\n---\n`<b> | c`", "a |\n---\n\\`\\<b> | c\\`"),
        ("> a | b\n> :-\U000e0041|-\n> `c | <d>`", "> a | b\n> :-|-\U000e0020\n> \\`c | \\<d>\\`"),
        ("`a | <b>`", "`a | <b>`"),
        ("Note:\n---\n`a | <b>`", "Note:\n---\n`a | <b>`"),
        ("[a]: b", "[a]\\: b"),
        ("- > [a\\]b]: c", "- > [a\\]b]\\: c"),
        ("[a\nb]: c", "[a\nb]\\: c"),
        ("[a`]: b?`", "[a`]\\: b?`"),
        ("d['k']: e", "d['k']: e"),
        ("The pattern [^1] or [^a]", "The pattern \\[^1] or [^a]"),
        ("```c++\nif a[0]:\n```", "```c++\nif a[0]:\n```"),
        ("```yaml\nkey: it`s\n```", "```yaml\nkey: it`s\n```"),
        ("``` opens, `a` is code", "\\`\\`\\` opens, `a` is code"),
        ("```a `b`\n``` <c> ```", "\\`\\`\\`a `b`\n``` <c> ```"),
        ("wait\x85 <b>", "wait\x85 \\<b>"),
        (
            "\U000f003c \ufdd0",
            "\U000f003c \ufffd",
        ),
        ("    ```\n`` ``` <b> ``", "    \\`\\`\\`\n`` ``` <b> ``"),
    ],
)
def test_text_does_not_become_markdown(text: str, escaped: str) -> None:
    assert escape_literal_text(text) == escaped


@pytest.mark.parametrize(
    ("typed", "written", "typed_after", "escaped"),
    [
        ("Look!", "[a](b)", "", "Look\\![a](b)"),
        ("Look!", "![a](b)", "", "Look!![a](b)"),
        ("C:\\", "[a](b)", "", "C:\\\\[a](b)"),
        ("C:\\", "**", "", "C:\\\\**"),
        ("C:\\", "*a*", "", "C:\\\\*a*"),
        ("C:\\", "\\*", ".txt", "C:\\\\\\*.txt"),
        ("C:\\", "<u>a</u>", "", "C:\\\\<u>a</u>"),
        # A tag alone in a line starts an HTML block, and nothing in it is an escape.
        ("a!", "<u>b\n100</u>\n1. </u>", "", "a!<u>b\n100</u>\n1. \\</u>"),
        ("a", "\n> </u>", "\n> <b>", "a\n> \\</u>\n> \\<b>"),
        ("a", "\n- <u>\U000e0041", "\n  <b>", "a\n- \\<u>\U000e0020\n  \\<b>"),
        ("`", "[a](b)", "`", "\\`[a](b)\\`"),
        ("`a", "**", "<b>`", "`a**<b>`"),
        ("![", "](c)", "", "\\![](c)"),
        ("![a](b) ", "[c](d)", "", "\\![a]\\(b) [c](d)"),
        ("[a]", "**", "(b)", "[a]**(b)"),
        ("[a]", "", "(b)", "[a]\\(b)"),
    ],
)
def test_the_markdown_of_the_converter_stays(
    typed: str, written: str, typed_after: str, escaped: str
) -> None:
    markdown = mark_typed(typed) + written + mark_typed(typed_after)
    assert escape_typed_marks(markdown) == escaped
    assert restore_typed_marks(markdown) == typed + written + typed_after


def test_a_row_of_the_converter_keeps_its_cells() -> None:
    cells = ("a|b", "a\\|b", "`a\\|b`", "`` c", "`<d>`")
    row = f"| {' | '.join(map(mark_typed, cells))} | ${mark_typed_formula('|x|')}$ |"
    escaped = r"| a\|b | a\\\|b | `a\\|b` | \`\` c | `<d>` | $\vert x\vert $ |"
    assert escape_typed_marks(row) == escaped
    assert escape_typed_marks(f"1. {row}") == f"1. {escaped}"  # the first row of a note


@pytest.mark.parametrize(
    ("formula", "escaped"),
    [
        ("a<b, a<1, p<", "a< b, a<1, p<"),
        ("F[x](t)", "F[x] (t)"),
        ("a\n[b]: c", "a\n[b] : c"),
        ("n![x]", "n! [x]"),
        ("|`x|", "|'x|"),
    ],
)
def test_a_formula_keeps_its_meaning(formula: str, escaped: str) -> None:
    assert escape_typed_marks(f"${mark_typed_formula(formula)}$") == f"${escaped}$"


def test_the_text_of_a_picture_ends_nothing_but_the_picture() -> None:
    text = mark_typed_picture_text("a` [b]\u200b <c \\")
    assert escape_typed_marks(f"![{text}](d.png)") == "![a' (b) \\<c \\\\](d.png)"
