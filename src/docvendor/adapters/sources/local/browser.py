"""Downloads a file with Microsoft Edge or Google Chrome, in a profile that only docvendor uses.

A person signs in once, in a window. The browser keeps this sign-in in the profile, so later
downloads need no window. docvendor never reads the sign-in.
"""

import ctypes
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import ExitStack, closing, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from docvendor.adapters.filesystem import app_data_folder, atomic_write_bytes
from docvendor.adapters.sources.local import run_browser
from docvendor.adapters.validation import scrubbed_child_env
from docvendor.application import progress
from docvendor.domain.errors import ConfigurationError, RemoteDocumentError

# Until a download starts. Without a window, a sign-in page looks the same as a slow answer. On a
# slow computer, a browser took 13 seconds for its first request (measured).
_START_SECONDS = 30.0
_WINDOW_SECONDS = 600.0  # for a person who signs in
_STALL_SECONDS = 120.0  # for a download that does not grow
_POLL_SECONDS = 0.2
_PARTIAL_SUFFIXES = frozenset({".crdownload", ".tmp"})
_BROWSER_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)  # browsers count microseconds since then
# "guide (1).docx" is a second download of "guide.docx", but "guide (2026).docx" is not.
BROWSER_NUMBER_RE = re.compile(r" ?\(\d{1,2}\)(?=\.[^.]+$)")
_PROFILES = "browser"
_WINDOWS_FOLDERS = ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
_FETCH_FILE = "docvendor fetch <file> --source-url <SharePoint URL>"
_WITHOUT_BROWSER = f"download the file yourself, then run: {_FETCH_FILE}"
_NO_FILE = f"look for the file in your Downloads folder, or {_WITHOUT_BROWSER}"


def find_browser() -> tuple[str, list[str]]:
    """Return the name of the browser and the command that starts it."""
    match sys.platform:
        case "win32":
            folders = [Path(os.environ[name]) for name in _WINDOWS_FOLDERS if name in os.environ]
            places = {
                "Edge": [path / "Microsoft/Edge/Application/msedge.exe" for path in folders],
                "Chrome": [path / "Google/Chrome/Application/chrome.exe" for path in folders],
            }
        case "darwin":
            places = {
                "Edge": [Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")],
                "Chrome": [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")],
            }
        case _:
            commands = {"Edge": "microsoft-edge", "Chrome": "google-chrome"}
            places = {
                name: [Path(path)] if (path := shutil.which(command)) else []
                for name, command in commands.items()
            }
    for name, paths in places.items():
        for path in paths:
            if path.is_file():
                return name, [str(path)]
    raise ConfigurationError(
        f"Microsoft Edge or Google Chrome is not installed; {_WITHOUT_BROWSER}"
    )


def _is_administrator() -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.CDLL("shell32").IsUserAnAdmin())


def _data_folder() -> Path:
    try:
        folder = app_data_folder().absolute()
        folder.mkdir(parents=True, exist_ok=True)
    except (RuntimeError, OSError) as exc:  # for example a container with an unknown user
        raise ConfigurationError(f"docvendor has no folder for the browser: {exc}") from exc
    return folder


@contextmanager
def _only_one_download() -> Generator[None]:
    """Refuse a second download with the same profile.

    A browser opens the second address in the first window, and the files could be mixed up.
    SQLite can lock a file on every system, and the lock ends when docvendor is killed.
    """
    file = _data_folder() / "browser.lock"
    try:
        file.open("ab").close()  # SQLite gives a read-only file to two programs at the same time
        lock = sqlite3.connect(file, timeout=0)
    except (OSError, sqlite3.Error) as exc:
        raise ConfigurationError(f"Cannot use {file}: {exc}") from exc
    with closing(lock):
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise ConfigurationError(f"Cannot use {file}: {exc}") from exc
            raise ConfigurationError(
                "Another docvendor uses the browser now; try again when it is finished"
            ) from exc
        yield


def _section(settings: dict[str, object], name: str) -> dict[str, object]:
    section = settings.get(name)
    if not isinstance(section, dict):
        section = settings[name] = {}
    return section


def _prepare(profile: Path, downloads: Path) -> None:
    """Save each file in `downloads` without a question.

    Edge on Windows ignores the setting for PDF files. It is only for a PDF that the browser would
    show: SharePoint marks a file as a download.
    """
    profile.parent.mkdir(mode=0o700, exist_ok=True)  # other users must not read the sign-in
    # A sign-in can add a second profile in this folder, and the browser then uses that one.
    for file in {profile / "Default" / "Preferences", *profile.glob("*/Preferences")}:
        try:
            settings = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            settings = {}
        if not isinstance(settings, dict):
            settings = {}
        _section(settings, "download").update(
            default_directory=str(downloads), prompt_for_download=False
        )
        _section(settings, "plugins")["always_open_pdf_externally"] = True
        # Otherwise the browser offers to open the pages of a run that did not end normally.
        _section(settings, "profile")["exit_type"] = "Normal"
        atomic_write_bytes(file, json.dumps(settings).encode())


def _recorded_downloads(profile: Path, since: datetime) -> list[Path]:
    """Where the browser saved complete files. This record does not contain the sign-in.

    A company setting can select another folder than `_prepare`. So can a second profile that a
    sign-in adds during this run.
    """
    files: list[Path] = []
    start = (since - _BROWSER_EPOCH) // timedelta(microseconds=1)
    for history in profile.glob("*/History"):
        # The browser keeps its lock on the record, so read without a lock. While the browser
        # writes, this can fail. The next look then succeeds.
        address = f"{history.as_uri()}?immutable=1"
        with suppress(sqlite3.Error), closing(sqlite3.connect(address, uri=True)) as record:
            rows = record.execute(
                "SELECT current_path FROM downloads WHERE state = 1 AND start_time >= ?", (start,)
            )
            files.extend(Path(path) for (path,) in rows)
    return files


def _sizes(files: Iterable[Path]) -> dict[Path, int]:
    """A file can get another name at any time, or a virus scanner can lock it."""
    sizes = {}
    for path in files:
        with suppress(OSError):  # the next look tries again
            if not path.name.startswith("."):
                sizes[path] = path.stat().st_size
    return sizes


def _wait_for_file(
    process: subprocess.Popen[bytes], look: Callable[[], dict[Path, int]], start_seconds: float
) -> Path | None:
    """Return the complete download, or None when the browser saves nothing."""
    files: dict[Path, int] = {}
    last_change = time.monotonic()
    while True:
        has_ended = process.poll() is not None  # before the look: the file can come just before it
        found = look()
        for path, size in found.items():
            if size and path.suffix not in _PARTIAL_SUFFIXES:
                return path
        if found != files:
            files, last_change = found, time.monotonic()
        limit = max(start_seconds, _STALL_SECONDS) if files else start_seconds
        if has_ended or time.monotonic() - last_change > limit:
            return None
        time.sleep(_POLL_SECONDS)


def _copy_from_other_folder(file: Path, downloads: Path, expected_name: str) -> Path:
    """Never delete the file there: the folder belongs to the user."""
    progress.show(
        f"The browser saved {file}, because a setting of your company or of the browser selects "
        "this folder. docvendor uses a copy, and the file stays there"
    )
    name = BROWSER_NUMBER_RE.sub("", file.name)
    if file.name == expected_name or not file.with_name(name).exists():
        name = file.name  # the number belongs to the document
    try:
        return shutil.copyfile(file, downloads / name)
    except OSError as exc:
        raise RemoteDocumentError(
            f"The browser saved {file}, but docvendor cannot copy it: {exc}; run: {_FETCH_FILE}"
        ) from exc


def _run(
    command: Sequence[str],
    url: str,
    profile: Path,
    downloads: Path,
    expected_name: str,
    *,
    with_window: bool,
) -> Path | None:
    _prepare(profile, downloads)  # each time: the browser changes its settings when it ends
    start = datetime.now(UTC)

    def _look() -> dict[Path, int]:
        return _sizes([*downloads.iterdir(), *_recorded_downloads(profile, start)])

    process = subprocess.Popen(  # noqa: S603 - installed browser, no shell
        [
            *(sys.executable, "-P", "-m", run_browser.__name__),
            *command,
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
            # Windows can mark a program that is new on the computer, and all that it starts. Edge
            # then starts itself again without the mark, and docvendor would watch the old process.
            "--edge-skip-compat-layer-relaunch",
            *(() if with_window else ("--headless=new",)),
            url,
        ],
        # Ctrl+C, or a terminal that closes, must end only docvendor. It closes the browser then.
        start_new_session=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        env=scrubbed_child_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        file = _wait_for_file(process, _look, _WINDOW_SECONDS if with_window else _START_SECONDS)
        has_ended = process.poll() is not None
        # Before the browser closes, because the person already sees the file and can move it.
        if file is not None and not file.parent.samefile(downloads):
            file = _copy_from_other_folder(file, downloads, expected_name)
    finally:
        _close(process)
    if process.returncode == run_browser.NOT_STARTED:
        raise ConfigurationError(f"Cannot use the browser: {command[0]} does not start")
    if file is None and has_ended:
        # Only Windows has this file, and deletes it when the browser ends.
        if (profile / "lockfile").exists():
            raise ConfigurationError(
                f"The {profile.name} of docvendor is still open. Close its window. If there is no "
                "window, sign out of Windows and sign in again. Then run the same command again"
            )
        if with_window:
            raise RemoteDocumentError(
                f"{profile.name} was closed before docvendor found a file; {_NO_FILE}"
            )
    return file


def _close(process: subprocess.Popen[bytes]) -> None:
    try:
        process.communicate(timeout=3 * run_browser.CLOSE_SECONDS)  # it closes stdin
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _download(url: str, downloads: Path, expected_name: str, *, open_window: bool) -> Path:
    name, command = find_browser()
    profile = _data_folder() / _PROFILES / name
    if profile.exists():
        with progress.step(f"Downloading with {name}"):
            file = _run(command, url, profile, downloads, expected_name, with_window=False)
        if file is not None:
            return file
    if not open_window:
        raise RemoteDocumentError(
            f"{name} got no file in time. When a person must sign in or click Download first, "
            "run the same command once in a terminal window. When that does not help, "
            f"{_WITHOUT_BROWSER}"
        )
    progress.show(
        f"{name} opens in a window. Sign in there if it asks you, and select Yes at "
        '"Stay signed in?". If the download does not start, open the document in that window and '
        "download it yourself. In Word, Excel and PowerPoint: File > Create a Copy > Download a "
        f"Copy. Press Ctrl+C here to stop. {name} keeps the sign-in in {profile}, and "
        "`docvendor sign-out` deletes it."
    )
    with progress.step(f"Waiting for the download in {name}"):
        file = _run(command, url, profile, downloads, expected_name, with_window=True)
    if file is None:
        raise RemoteDocumentError(f"{name} saved no file where docvendor looks; {_NO_FILE}")
    return file


@contextmanager
def downloaded_file(url: str, *, expected_name: str = "", open_window: bool) -> Generator[Path]:
    """Download `url` into a temporary folder. Only a person at the screen can use a window.

    `expected_name` is the name in the address, or empty when the address hides it.
    """
    if _is_administrator():
        raise ConfigurationError(
            "Use a terminal window without administrator rights: with them, the browser starts "
            "again outside the control of docvendor"
        )
    with ExitStack() as stack:
        try:
            folder = stack.enter_context(
                tempfile.TemporaryDirectory(prefix="docvendor-", ignore_cleanup_errors=True)
            )
            with _only_one_download():
                file = _download(url, Path(folder), expected_name, open_window=open_window)
        except OSError as exc:
            raise ConfigurationError(f"Cannot use the browser: {exc}") from exc
        yield file


def sign_out() -> Path | None:
    """Delete the profiles with the sign-in. Return their folder, or None when there is none."""
    with _only_one_download():
        folder = _data_folder() / _PROFILES
        if not folder.exists():
            return None
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            raise ConfigurationError(
                f"Cannot delete {folder}, close the browser window of docvendor first: {exc}"
            ) from exc
    return folder
