"""Text that a reader of the original does not see, but that is normal text in source.md.

Such text can be an instruction for an AI agent. Nobody can see that in source.md any more.
"""

from collections.abc import Sequence

EXAMPLE_LENGTH = 40
SMALLEST_READABLE_POINTS = 4
_LIGHTEST = 0.94  # as a part of full white; paper of this colour looks white


def is_light(channels: Sequence[float]) -> bool:
    """True for white and almost white. Each channel is between 0 and 1."""
    return min(channels, default=0) >= _LIGHTEST


def unseen_text_checks(texts: Sequence[str], reason: str) -> list[str]:
    """Return the report text for the passages `texts`, or nothing. A person must decide."""
    if not texts:
        return []
    return [
        f"Text that a reader of the original cannot see well, because it is {reason}: "
        f"{len(texts)}, for example `{texts[0][:EXAMPLE_LENGTH]}`. It is normal text in source.md."
    ]
