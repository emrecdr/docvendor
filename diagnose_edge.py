# ruff: noqa
"""Start Edge for the first time on a new computer, as docvendor does, and say what it does."""

import os
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

from docvendor.adapters.sources.local import browser

START = time.monotonic()
requests: list[str] = []


class Server(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        requests.append(f"{time.monotonic() - START:.1f}s {self.path}")
        if "session=1" not in self.headers.get("Cookie", ""):
            self.send_response(302)
            self.send_header("Set-Cookie", "session=1; Path=/; Max-Age=3600; HttpOnly")
            self.send_header("Location", self.path)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", "attachment")
        self.send_header("Content-Length", "7")
        self.end_headers()
        self.wfile.write(b"content")

    def log_message(self, *_: object) -> None:
        pass


def show(title: str, command: str) -> None:
    done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=30)
    print(f"--- {title}\n{(done.stdout + done.stderr)[-6000:]}", flush=True)


def look_when_it_hangs(done: Event, log: Path) -> None:
    for seconds in (45, 100):
        if done.wait(seconds if seconds == 45 else 55):
            return
        print(f"=== no file after {seconds} s; requests: {requests}", flush=True)
        show(
            "programs",
            "ps -eo pid,ppid,stat,wchan:24,etimes,args | grep -v ' ps ' | grep -iE 'edge|dbus|keyring|portal|secret' | cut -c1-260",
        )
        show("session bus", "timeout 10 busctl --user list --no-pager | cut -c1-120")
        show("log of Edge", f"wc -l {log}; tail -n 60 {log} | cut -c1-260")


def start(folder: Path, name: str, options: str, seconds: float) -> bool:
    log = folder / f"{name}.log"
    script = folder / f"{name}.sh"
    program = browser.find_browser()[1][0]
    script.write_text(
        f'#!/bin/bash\nexec "{program}" {options} --enable-logging=stderr --v=1 "$@" 2>"{log}"\n'
    )
    script.chmod(0o755)
    browser._START_SECONDS = seconds
    profile, downloads = folder / f"{name}-profile", folder / f"{name}-files"
    profile.mkdir()
    downloads.mkdir()
    done = Event()
    Thread(target=look_when_it_hangs, args=(done, log), daemon=True).start()
    requests.clear()
    begin = time.monotonic()
    url = f"http://127.0.0.1:{server.server_port}/guide.pdf"
    try:
        file = browser._run([str(script)], url, profile, downloads, "", with_window=False)
    finally:
        done.set()
    took = time.monotonic() - begin
    print(
        f"RESULT {name} [{options}] {'file' if file else 'NO FILE'} after {took:.1f} s, began at {begin - START:.1f} s, requests {requests}",
        flush=True,
    )
    show(
        "password store",
        f"grep -iE 'OSCrypt|keyring|secret|dbus|bus\\.cc|object_proxy' {log} | head -25 | cut -c1-260",
    )
    return file is not None


if __name__ == "__main__":
    print({k: v for k, v in os.environ.items() if k.startswith(("DBUS", "XDG", "DISPLAY"))})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as temporary:
        good = start(Path(temporary), "first", sys.argv[1] if len(sys.argv) > 1 else "", 240)
        start(Path(temporary), "second", "", 60)
    sys.exit(0 if good else 1)
