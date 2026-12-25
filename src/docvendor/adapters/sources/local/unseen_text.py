"""Text that a reader of the original does not see, but that is normal text in source.md.

Such text can be an instruction for an AI agent. Nobody can see that in source.md any more.
"""

import re
from collections.abc import Sequence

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
    return tuple(int(value[start : start + 2], 16) / 255 for start in (0, 2, 4))


def is_light(colour: Colour) -> bool:
    """True for white and almost white."""
    return min(colour) >= _LIGHTEST


def unseen_text_checks(texts: Sequence[str], reason: str) -> list[str]:
    """Return the report text for the passages `texts`, or nothing. A person must decide."""
    if not texts:
        return []
    return [
        f"Text that a reader of the original cannot see well, because it is {reason}: "
        f"{len(texts)}, for example `{texts[0][:_UNSEEN_EXAMPLE_LENGTH]}`. It is normal text in "
        "source.md."
    ]
