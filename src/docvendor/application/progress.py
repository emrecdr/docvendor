"""Messages that show a user what docvendor does. The command line decides if they are visible."""

import logging
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager

REPEAT_SECONDS = 10.0

logger = logging.getLogger(__name__)


def show(text: str) -> None:
    logger.info("%s", text)


@contextmanager
def step(text: str, *, announce: bool = True) -> Generator[None]:
    """Show `text`, and show it again from time to time while the step still runs.

    Without `announce`, only a slow step is visible.
    """
    if announce:
        show(text)
    started = time.monotonic()
    done = threading.Event()

    def _repeat() -> None:
        while not done.wait(REPEAT_SECONDS):
            show(f"{text} (still running, {time.monotonic() - started:.0f} s)")

    thread = threading.Thread(target=_repeat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
