"""Text that a reader of the original does not see, but that is normal text in source.md.

Such text can be an instruction for an AI agent. Nobody can see that in source.md any more.
"""

import re
from collections.abc import Sequence

from lxml import etree

from docvendor.adapters.markdown_utils import (
    count_invisible_characters,
    inline_code,
    without_invisible_characters,
)

type Box = tuple[float, float, float, float]  # left, top, right, bottom
type Colour = tuple[float, ...]  # red, green and blue, each between 0 and 1

EXAMPLE_LENGTH = 40
_UNSEEN_EXAMPLE_LENGTH = 20  # enough to find the text, but no instruction for an agent
SMALLEST_READABLE_POINTS = 4
_LIGHTEST = 0.94  # as a part of full white; paper of this colour looks white
_COLOUR_RE = re.compile(r"[0-9A-Fa-f]{6}")


def parse_colour(value: str | None) -> Colour | None:
    """The colour of a value such as `FF0000`. None for all others, such as `auto`."""
    if value is None or not _COLOUR_RE.fullmatch(value):
        return None
    return tuple(channel / 255 for channel in bytes.fromhex(value))


def is_light(colour: Colour | None) -> bool:
    """True for white and almost white, but not for a colour that is not known."""
    return colour is not None and min(colour) >= _LIGHTEST


def overlap(one: Box, other: Box) -> bool:
    return one[0] <= other[2] and other[0] <= one[2] and one[1] <= other[3] and other[1] <= one[3]


def text_in(element: etree._Element) -> str:
    """The text of a part of a Word or PowerPoint file."""
    return "".join(text.text or "" for text in element.iter("{*}t"))


def removed_character_checks(text: str) -> list[str]:
    """Return the report text for a message in characters that the conversion removes."""
    count = count_invisible_characters(text)
    count -= count_invisible_characters(without_invisible_characters(text))
    if count <= 0:
        return []
    return [
        f"Invisible characters are removed: {count}. They can carry a hidden message for an AI "
        "agent. Check the original."
    ]


def unseen_text_checks(texts: Sequence[str], reason: str) -> list[str]:
    """Return the report text for the passages `texts`, or nothing. A person must decide."""
    if not texts:
        return []
    example = inline_code(texts[0][:_UNSEEN_EXAMPLE_LENGTH])
    return [
        f"Text that a reader of the original cannot see well, because it is {reason}: "
        f"{len(texts)}, for example {example}. It is normal text in source.md."
    ]
