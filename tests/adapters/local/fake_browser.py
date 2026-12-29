"""Stand-in for Microsoft Edge. FAKE_BROWSER_MODE selects what it does with an address.

It saves FAKE_BROWSER_FILE in the download folder of its profile, and adds each start to
`starts.txt` next to that file.
"""

import json
import os
import sys
import time
from pathlib import Path


def downloads(options: dict[str, str]) -> str:
    preferences = Path(options["--user-data-dir"], "Default", "Preferences")
    return json.loads(preferences.read_text(encoding="utf-8"))["download"]["default_directory"]


def main() -> None:
    mode = os.environ.get("FAKE_BROWSER_MODE", "ok")
    file = Path(os.environ["FAKE_BROWSER_FILE"])
    options = {name: value for name, _, value in (arg.partition("=") for arg in sys.argv[1:-1])}
    is_hidden = "--headless" in options
    with file.with_name("starts.txt").open("a", encoding="utf-8", newline="\n") as starts:
        starts.write(f"{'hidden' if is_hidden else 'window'} {sys.argv[-1]}\n")
    if mode == "restarted":  # it works on in another process, and Windows shows it with this file
        Path(options["--user-data-dir"], "lockfile").touch()
    if mode in {"closed", "restarted"}:
        return
    if mode == "ok" or (mode == "signed_out" and not is_hidden):
        target = Path(downloads(options), file.name)
        # On Windows, a browser starts with a random name.
        first = target.with_name("5b1f.tmp")
        first.write_bytes(b"not complete")
        time.sleep(0.05)
        partial = first.replace(target.with_name(f"{target.name}.crdownload"))
        time.sleep(0.05)
        partial.write_bytes(file.read_bytes())
        partial.replace(target)
    if mode == "stuck":  # a download that stops, and a person saves the file in another way
        Path(downloads(options), "Unconfirmed 1.crdownload").write_bytes(b"not complete")
        if not is_hidden:
            Path(downloads(options), file.name).write_bytes(file.read_bytes())
    for _ in range(1200):  # a real browser stays open too
        with file.with_name("alive.txt").open("ab") as alive:
            alive.write(b".")
        time.sleep(0.05)


if __name__ == "__main__":
    main()
