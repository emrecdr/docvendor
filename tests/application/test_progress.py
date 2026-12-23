"""Unit tests for the messages that show what a slow run does."""

import logging
import time

import pytest

from docvendor.application import progress


@pytest.fixture(autouse=True)
def _visible(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=progress.logger.name)


def test_a_short_step_is_shown_once(caplog: pytest.LogCaptureFixture) -> None:
    with progress.step("Saving"):
        pass
    with progress.step("Checking a", announce=False):
        pass
    assert caplog.messages == ["Saving"]


@pytest.mark.parametrize("announce", [True, False])
def test_a_slow_step_shows_that_it_still_runs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, announce: bool
) -> None:
    monkeypatch.setattr(progress, "REPEAT_SECONDS", 0.01)

    def _slow_step() -> None:
        with progress.step("Fetching", announce=announce):
            deadline = time.monotonic() + 10
            while len(caplog.records) < 3 and time.monotonic() < deadline:
                time.sleep(0.005)
            raise RuntimeError

    with pytest.raises(RuntimeError):
        _slow_step()
    texts = caplog.messages
    assert texts[0] == ("Fetching" if announce else "Fetching (still running, 0 s)")
    assert texts[2] == "Fetching (still running, 0 s)"
    time.sleep(0.05)
    assert caplog.messages == texts  # nothing after the end, also after an error
