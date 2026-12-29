"""Keep the marks that an author typed apart from the Markdown that a converter writes.

After the conversion of a Word, PowerPoint or PDF file, nobody can see who wrote a mark such as
`<`. So each typed mark becomes a stand-in before the conversion, a "noncharacter" of Unicode.
Programs can use these inside, and no text or icon font has them.
`escape_typed_marks` then sees the final text, and a mark without a stand-in is real Markdown.
"""

import re

from docvendor.adapters.markdown_utils import (
    split_hidden,
    split_inline_code,
    without_invisible_characters,
)

_MARKS = "\\`<[]!|$"
_FORMULA_MARKS = "`<[]|"
_STAND_INS = "".join(map(chr, range(0xFDD0, 0xFDD0 + len(_MARKS + _FORMULA_MARKS))))
_FOREIGN = dict.fromkeys(map(ord, _STAND_INS), "\ufffd")  # a damaged text can have a noncharacter
_TEXT = _FOREIGN | str.maketrans(_MARKS, _STAND_INS[: len(_MARKS)])
_FORMULA = _FOREIGN | str.maketrans(_FORMULA_MARKS, _STAND_INS[len(_MARKS) :])
# A bracket would end the text of a picture, and inline code would hide the end of the picture.
_PICTURE = str.maketrans({"[": "(", "]": ")", "`": "'"})
_ORIGINALS = str.maketrans(_STAND_INS, _MARKS + _FORMULA_MARKS)
_STAND_IN_RE = re.compile(f"[{_STAND_INS}]")

_BACKSLASH, _BACKTICK, _LESS, _OPEN, _CLOSE, _EXCLAMATION, _BAR, _ = _MARKS.translate(_TEXT)
_FORMULA_BACKTICK, _FORMULA_LESS, _FORMULA_OPEN, _FORMULA_CLOSE, _FORMULA_BAR = (
    _FORMULA_MARKS.translate(_FORMULA)
)

_CODE = "\0"  # stands for a piece of inline code
_CONVERTED = r"\]\(|\[\^"  # the target of a link, and the mark of a note
# The start of a tag, an image mark before a link of the converter, and the target of a link.
_LIVE = rf"{_LESS}(?=[A-Za-z/!?{_EXCLAMATION}])|{_EXCLAMATION}(?=\[)|(?<={_CLOSE})\("
_LIVE += rf"|{_OPEN}(?=\^\d+{_CLOSE})"  # a typed `[^1]` would be the mark of a note
_NOTE = r"\[\^\d+\]:"  # the start of a note that the converter wrote
# A row that the converter wrote, also as the first line of a list item or a note.
_ROW_RE = re.compile(rf"\s*(?:(?:\d+\.|{_NOTE})\s+)?\|")
_FENCE_RE = re.compile(rf" {{0,3}}`{{3,}}(?=[^`{_CODE}]*\Z)")
# A tag of the converter alone in a line starts an HTML block, and no escape works there.
_LONE_TAG_RE = re.compile(rf"\A(?:[\s>]|(?:[-*+]|\d+[.)]|{_NOTE})\s)*(?=</?\w+>\s*\Z)")
_CHANGED_RE = re.compile(rf"[{_STAND_INS}]|</?\w+>")
_DELIMITER_RE = re.compile(r"(?=[^-]*-)[\s|:>*+\d.)-]++")  # the second row of a typed table
# `[label]:` at the start of a line gives each `[label]` an address. A label can have two lines.
_DEFINITION_RE = re.compile(
    rf"(?:(?:\s|[-*+>]|\d+[.)]|{_NOTE})*{_OPEN})?"
    rf"(?:{_BACKSLASH}.|[^{_OPEN}{_CLOSE}{_BACKSLASH}])*{_CLOSE}(?=:)"
)


def mark_typed(text: str) -> str:
    return without_invisible_characters(text).translate(_TEXT)


def mark_typed_picture_text(text: str) -> str:
    return mark_typed(text.translate(_PICTURE))


def mark_typed_formula(text: str) -> str:
    return text.translate(_FORMULA)


def restore_typed_marks(markdown: str) -> str:
    """The text with all marks as the author typed them."""
    return markdown.translate(_ORIGINALS)


def escape_literal_text(text: str) -> str:
    """Escape what Markdown would read as an element. Inline code needs no escape."""
    return escape_typed_marks(mark_typed(text))


def escape_typed_marks(markdown: str) -> str:
    """Replace each stand-in: a typed mark that would be Markdown where it stands is escaped."""
    if not _STAND_IN_RE.search(markdown):
        return markdown
    markdown = re.sub("[\r\u2028\u2029]", "\n", markdown)  # as the cleanup and Markdown do
    return "\n\n".join(map(_escape_block, markdown.split("\n\n")))


def _escape_block(block: str) -> str:
    lines = block.split("\n")
    plain = [split_hidden(line)[0].replace(_BACKTICK, "`") for line in lines]
    live = _LIVE
    if "](" in block:  # the end of this link could also end an image that starts in its label
        live += rf"|{_EXCLAMATION}(?={_OPEN})"
    if sum(len(re.findall("`+", line)) for line in plain if not _FENCE_RE.match(line)) > 1:
        live += "|`"  # one alone cannot start inline code
    is_table = _has_typed_table(plain)
    return "\n".join(
        _escape_line(line, live, is_table=is_table) if _CHANGED_RE.search(line) else line
        for line in lines
    )


def _has_typed_table(lines: list[str]) -> bool:
    """Also in a quote or a list. A program that shows Markdown accepts a row such as `-|-`."""
    before = ""
    for line in map(restore_typed_marks, lines):
        if ("|" in before + line or ":" in line) and _DELIMITER_RE.fullmatch(line):
            return True
        before = line
    return False


def _escape_line(line: str, live: str, *, is_table: bool) -> str:
    line, hidden = split_hidden(line)
    line = _LONE_TAG_RE.sub(r"\g<0>\\", line)
    is_row = _ROW_RE.match(line) is not None
    line = _escape_formulas(line, bar=r"\vert " if is_row else "|")
    # A picture, link or note mark of the converter must not become code. A typed table splits its
    # cells first.
    no_code = re.compile(rf"{_CONVERTED}|[|{_BAR}]" if is_table and not is_row else _CONVERTED)
    code: list[str] = []

    def mask(text: str) -> str:
        masked = []
        for is_code, chunk in split_inline_code(text.replace(_BACKTICK, "`")):
            if is_code and not no_code.search(chunk):
                code.append(chunk.replace(_BAR, r"\|") if is_row else chunk)
                masked.append(_CODE)
            else:
                masked.append(chunk)
        return "".join(masked)

    if is_row:
        line = "|".join(map(mask, line.split("|")))
    else:
        if definition := _DEFINITION_RE.match(line):  # Markdown reads it before inline code
            line = f"{definition[0]}\\{line[definition.end() :]}"
        line = mask(line)
        if fence := _FENCE_RE.match(line):
            code.append(fence[0])
            line = _CODE + line[fence.end() :]
    live = f"{live}|{_BAR}" if is_row else live
    # A typed backslash must not take away the meaning of the mark after it.
    before_mark = rf"(?<!{_BACKSLASH}){_BACKSLASH}++(?={live}|[{_CODE}!\[\]*<\\]|~~)"
    line = re.sub(before_mark, lambda found: found[0] * 2, line)
    line = re.sub(live, r"\\\g<0>", line)
    pieces = iter(code)
    line = re.sub(_CODE, lambda _: next(pieces), line)
    return restore_typed_marks(line) + hidden


def _escape_formulas(line: str, *, bar: str) -> str:
    """A space changes nothing in a formula, but it prevents an HTML tag, a link and an image."""
    line = re.sub(rf"{_FORMULA_LESS}(?=[A-Za-z/!?])", "< ", line)
    line = re.sub(rf"{_FORMULA_CLOSE}(?=[(:])", "] ", line).replace(f"!{_FORMULA_OPEN}", "! [")
    return line.replace(_FORMULA_BACKTICK, "'").replace(_FORMULA_BAR, bar)
