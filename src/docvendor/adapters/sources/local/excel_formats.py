"""Finds how Excel shows a cell: the text of a number, and the marks of its style."""

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Context, Decimal
from functools import lru_cache

from lxml import etree

from docvendor.adapters.sources.local.office_archive import XML_TRUE

_GENERAL = "General"
# The formats that a file names only by their number. Those with a currency are not here.
_BUILTIN_FORMATS = {
    0: _GENERAL,
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    9: "0%",
    10: "0.00%",
    **dict.fromkeys(range(14, 18), "yyyy-mm-dd"),
    **dict.fromkeys((18, 19, 20, 21, 45, 47), "h:mm:ss"),
    22: "yyyy-mm-dd h:mm",
    37: "#,##0;(#,##0)",
    38: "#,##0;(#,##0)",
    39: "#,##0.00;(#,##0.00)",
    40: "#,##0.00;(#,##0.00)",
    46: "[h]:mm:ss",
    49: "@",
}
_SECTION_RE = re.compile(r'(?:"[^"]*"|\\.|\[[^\]]*\]|[^;"\\\[])+|(?<=;)(?=;|\Z)|\A(?=;)')
_CONDITION_RE = re.compile(r"\[[<>=]")
_TOKEN_RE = re.compile(
    r"""
    "(?P<quoted>[^"]*)" | \\(?P<escaped>.) | \[\$(?P<currency>[^\]-]*)[^\]]*\]
    | \[(?P<elapsed>h+|m+|s+)\] | \[[^\]]*\]  # a colour, or the language of a date
    | [_*].  # the width of a character, or a character that fills the cell
    | AM/PM | A/P | (?P<general>General) | (?P<moment>[ymdhs]+)
    | (?P<unsupported>E[+-]|[/@]) | (?P<digits>[\#0?][\#0?.,]*|\.[\#0?]+) | (?P<literal>.)
    """,
    re.IGNORECASE | re.VERBOSE,
)
_LONGEST_FORMAT = 255  # characters; Excel allows no more
_ROUNDING = Context(prec=2 * _LONGEST_FORMAT, rounding=ROUND_HALF_UP)
_TEXT_SECTION = 3  # after those for a positive number, a negative number and zero
_SECONDS_PER_DAY = 24 * 60 * 60
# Excel counts a day that did not exist, 29 February 1900. No later day has this problem.
_FIRST_SAFE_DAY = 61
_END_OF_DAYS = 2_958_466  # after the last day of the year 9999
_EXACT_DIGITS = 15  # Excel keeps no more
_EXACT_LIMIT = 10**_EXACT_DIGITS
_LEAST_WITHOUT_EXPONENT = 1e-9
_LIMIT_WITHOUT_EXPONENT = 1e21


def plain_number(value: float) -> str:
    text = f"{value:.{_EXACT_DIGITS}g}"
    if "e" in text and _LEAST_WITHOUT_EXPONENT <= abs(value) < _LIMIT_WITHOUT_EXPONENT:
        return f"{Decimal(text):f}"
    return text


def shown_number(value: float, code: str, epoch: datetime) -> str | None:
    """Return the text that Excel shows, with each date in the ISO form.

    None means that the format is not supported, or that Excel hides the value.
    """
    sections = _sections(code)
    if not sections:
        return None
    index = 1 if value < 0 else 2 if value == 0 else 0
    if index >= len(sections):
        index = 0
    section, tokens = sections[index]
    kinds = [token.lastgroup for token in tokens]
    if "elapsed" in kinds:
        return _duration(value) if value >= 0 else None
    if "moment" in kinds:
        letters = "".join(token["moment"] or "" for token in tokens).lower()
        return _moment(value, letters, epoch)
    if section.strip() == "@":
        return plain_number(value)
    if "unsupported" in kinds or kinds.count("digits") > 1 or abs(value) >= _EXACT_LIMIT:
        return plain_number(value) if kinds == ["general"] else None
    is_percent = any(token["literal"] == "%" for token in tokens)
    parts = [_token_text(token, abs(value), is_percent=is_percent) for token in tokens]
    text = "".join(parts).strip()
    number = "".join(
        part for part, kind in zip(parts, kinds, strict=True) if kind in ("digits", "general")
    )
    # Some formats for a negative number show only by their colour that it is negative. Others
    # have an own mark for it, such as `Cr`.
    mark = _all_literals(tokens)
    has_mark = bool(mark) and mark != _all_literals(sections[0][1])
    has_sign = index == 1 and ("-" in text or "(" in text or has_mark)
    if value < 0 and number.strip("0.,") and not has_sign:
        text = f"-{text}"
    return text if text or not value else None


@lru_cache
def changes_text(code: str) -> bool:
    """Whether the format hides a text, or adds something to it, as `"ID-"@` does."""
    sections = _sections(code)
    if len(sections) <= _TEXT_SECTION:
        # Without a section for text, Excel shows the text as it is.
        sections = [section for section in sections[-1:] if "@" in section[0]]
    return any(
        "".join(
            "@" if token["general"] else token["unsupported"] or _literal_text(token)
            for token in tokens
        ).strip()
        != "@"
        for _, tokens in sections[-1:]
    )


@lru_cache
def _sections(code: str) -> list[tuple[str, list[re.Match[str]]]]:
    """The parts of a format with their tokens. Many cells have the same format."""
    if len(code) > _LONGEST_FORMAT or _CONDITION_RE.search(code):
        return []
    return [(part, list(_TOKEN_RE.finditer(part))) for part in _SECTION_RE.findall(code)]


def _token_text(token: re.Match[str], number: float, *, is_percent: bool) -> str:
    if token["general"]:
        return plain_number(number)
    if token["digits"]:
        return _digits(number, token["digits"], is_percent=is_percent)
    return _literal_text(token)


def _literal_text(token: re.Match[str]) -> str:
    return token["quoted"] or token["escaped"] or token["currency"] or token["literal"] or ""


def _all_literals(tokens: list[re.Match[str]]) -> str:
    """The text of a format besides the number, without spaces."""
    return "".join("".join(map(_literal_text, tokens)).split())


def _digits(value: float, pattern: str, *, is_percent: bool) -> str:
    # Each comma at the end, or before the decimal point, divides by a thousand.
    unscaled = pattern.rstrip(",")
    whole, _, decimals = unscaled.partition(".")
    grouped = whole.rstrip(",")
    commas = len(pattern) - len(unscaled) + len(whole) - len(grouped)
    decimals = decimals.replace(",", "")
    number = Decimal(f"{value:.{_EXACT_DIGITS}g}") * (100 if is_percent else 1) / 1000**commas
    number = number.quantize(Decimal(1).scaleb(-len(decimals)), context=_ROUNDING)
    left, _, right = f"{number:f}".partition(".")
    left = "" if left == "0" and "0" not in grouped else left.zfill(grouped.count("0"))
    if left and "," in grouped:
        width = len(left) + (len(left) - 1) // 3  # with the commas
        left = f"{int(left):0{width},}"
    needed = len(decimals.rstrip("#?"))
    right = right[:needed] + right[needed:].rstrip("0")
    return f"{left}{'.' if right else ''}{right}"


def _duration(value: float) -> str:
    minutes, seconds = divmod(round(value * _SECONDS_PER_DAY), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}"


def _moment(value: float, letters: str, epoch: datetime) -> str | None:
    has_time = "h" in letters or "s" in letters
    has_date = "y" in letters or "d" in letters or not has_time
    if not (_FIRST_SAFE_DAY if has_date else 0) <= value < _END_OF_DAYS:
        return None
    try:
        if not has_time:
            return (epoch + timedelta(days=int(value))).date().isoformat()
        moment = epoch + timedelta(seconds=round(value * _SECONDS_PER_DAY))
    except OverflowError:  # after the last day of the calendar
        return None
    return moment.isoformat(" ") if has_date else moment.time().isoformat()


class CellStyles:
    """The number format, the struck text and the colour of each style number of a cell."""

    def __init__(self, root: etree._Element | None) -> None:
        self._formats: list[str] = []
        self._struck: list[bool] = []
        self._filled: list[bool] = []
        if root is None:
            return
        codes = {
            item.get("numFmtId", ""): item.get("formatCode", _GENERAL)
            for item in root.iterfind("{*}numFmts/{*}numFmt")
        }
        fonts = [is_struck(font) for font in root.iterfind("{*}fonts/{*}font")]
        fills = [_has_colour(fill) for fill in root.iterfind("{*}fills/{*}fill")]
        for style in root.iterfind("{*}cellXfs/{*}xf"):
            number = style.get("numFmtId", "0")
            self._formats.append(codes.get(number) or _BUILTIN_FORMATS.get(int(number), ""))
            self._struck.append(_item(fonts, style.get("fontId"), default=False))
            self._filled.append(_item(fills, style.get("fillId"), default=False))

    def number_format(self, cell: etree._Element) -> str:
        """An empty text is a format that a file names only by an unknown number."""
        return _item(self._formats, cell.get("s"), default=_GENERAL)

    def is_struck(self, cell: etree._Element) -> bool:
        return _item(self._struck, cell.get("s"), default=False)

    def is_filled(self, cell: etree._Element) -> bool:
        return _item(self._filled, cell.get("s"), default=False)


def _item[T](items: Sequence[T], index: str | None, *, default: T) -> T:
    position = int(index or 0)
    return items[position] if position < len(items) else default


def is_struck(font: etree._Element) -> bool:
    strike = font.find("{*}strike")
    return strike is not None and strike.get("val", "1") in XML_TRUE


def _has_colour(fill: etree._Element) -> bool:
    pattern = fill.find("{*}patternFill")
    if pattern is None:
        return fill.find("{*}gradientFill") is not None
    return pattern.get("patternType", "none") not in ("none", "gray125")
