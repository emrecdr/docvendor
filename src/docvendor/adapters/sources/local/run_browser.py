"""Runs the browser, and closes it when docvendor ends, also when something kills docvendor.

A browser that stays open keeps its profile, and then no later download works. docvendor runs this
module as a program of its own and holds the other end of its stdin, which closes in each case.
"""

import os
import subprocess
import sys
from pathlib import Path
from threading import Thread

# A browser saves a new sign-in when it closes, or else about every 30 seconds. After a shorter
# time, a hard stop would lose it. Edge can need this time after its first start on a computer.
CLOSE_SECONDS = 40.0
NOT_STARTED = 3  # exit code


def _ask_to_close(process: subprocess.Popen[bytes]) -> None:
    if sys.platform != "win32":
        process.terminate()
        return
    # It closes the window as a person does. A browser without a window refuses that. Without the
    # full path, Windows could start a program with this name from the current folder.
    program = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "taskkill.exe")
    answer = subprocess.run(  # noqa: S603 - fixed command, no shell
        [str(program), "/PID", str(process.pid)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=CLOSE_SECONDS,
        check=False,
    )
    if answer.returncode:
        process.kill()


def _close(process: subprocess.Popen[bytes]) -> None:
    """Let the browser save the sign-in before it ends."""
    try:
        _ask_to_close(process)
        process.wait(CLOSE_SECONDS)
    except OSError, subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _end_with(process: subprocess.Popen[bytes]) -> None:
    process.wait()
    os._exit(0)  # the main thread waits for stdin


def main() -> None:
    try:
        process = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)  # noqa: S603
    except OSError:
        sys.exit(NOT_STARTED)
    Thread(target=_end_with, args=(process,), daemon=True).start()
    sys.stdin.buffer.read()
    _close(process)


if __name__ == "__main__":
    main()
