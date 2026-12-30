"""Tests for the download with a browser that has a profile of its own."""

import json
import mimetypes
import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from docvendor.adapters.sources.local import browser, run_browser
from docvendor.adapters.sources.local.browser import (
    _is_administrator,
    downloaded_file,
    find_browser,
    sign_out,
)
from docvendor.domain.errors import ConfigurationError, RemoteDocumentError

URL = "https://contoso.sharepoint.com/_layouts/15/download.aspx?SourceUrl=/a.docx"


def _wait_until(is_true: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not is_true():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.fixture
def short_limits(sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each limit counts from the start of the stand-in, which takes long on a slow computer."""
    wait_for_file = browser._wait_for_file
    starts = sharepoint_file.with_name("starts.txt")

    def _wait(
        process: subprocess.Popen[bytes], look: Callable[[], dict[Path, int]], seconds: float
    ) -> Path | None:
        _wait_until(lambda: starts.exists() and _is_new(starts))
        return wait_for_file(process, look, seconds)

    seen = 0

    def _is_new(file: Path) -> bool:
        nonlocal seen
        lines = file.read_text(encoding="utf-8").count("\n")
        is_new = lines > seen
        seen = lines
        return is_new

    monkeypatch.setattr(browser, "_wait_for_file", _wait)
    monkeypatch.setattr(browser, "_START_SECONDS", 0.3)
    monkeypatch.setattr(browser, "_STALL_SECONDS", 0.3)


def _starts(file: Path) -> list[str]:
    """How the stand-in was started: with a window, or hidden."""
    lines = file.with_name("starts.txt").read_text(encoding="utf-8").splitlines()
    assert all(line.endswith(f" {URL}") for line in lines)
    return [line.split()[0] for line in lines]


def test_the_first_download_opens_a_window_and_later_ones_do_not(sharepoint_file: Path) -> None:
    for _ in range(2):
        with downloaded_file(URL, open_window=True) as file:
            assert (file.name, file.read_bytes()) == (sharepoint_file.name, b"content")
        assert not file.exists()
    assert _starts(sharepoint_file) == ["window", "hidden"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows protects the folder of the user")
@pytest.mark.usefixtures("sharepoint_file")
def test_other_users_cannot_read_the_sign_in(app_data: Path) -> None:
    with downloaded_file(URL, open_window=True):
        assert (app_data / "browser").stat().st_mode & 0o077 == 0


@pytest.mark.usefixtures("short_limits")
def test_a_lost_sign_in_opens_the_window_again(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BROWSER_MODE", "signed_out")
    for _ in range(2):
        with downloaded_file(URL, open_window=True) as file:
            assert file.read_bytes() == b"content"
    assert _starts(sharepoint_file) == ["window", "hidden", "window"]


@pytest.mark.usefixtures("short_limits")
def test_nobody_can_sign_in_without_a_terminal(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An AI agent cannot use the window, so it learns what a person must do."""
    with (
        pytest.raises(RemoteDocumentError, match="in a terminal window"),
        downloaded_file(URL, open_window=False),
    ):
        pytest.fail("no file")
    assert not sharepoint_file.with_name("starts.txt").exists()

    with downloaded_file(URL, open_window=True):
        pass
    with downloaded_file(URL, open_window=False) as file:
        assert file.read_bytes() == b"content"
    monkeypatch.setenv("FAKE_BROWSER_MODE", "signed_out")
    with (
        pytest.raises(RemoteDocumentError, match="in a terminal window"),
        downloaded_file(URL, open_window=False),
    ):
        pytest.fail("no file")


@pytest.mark.usefixtures("short_limits")
@pytest.mark.parametrize(
    ("mode", "reason"), [("closed", "was closed before"), ("nothing", "Downloads folder")]
)
def test_a_window_without_a_download_is_an_error(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch, mode: str, reason: str
) -> None:
    monkeypatch.setattr(browser, "_WINDOW_SECONDS", 0.3 if mode == "nothing" else 60)
    monkeypatch.setenv("FAKE_BROWSER_MODE", mode)
    started = time.monotonic()
    with (
        pytest.raises(RemoteDocumentError, match=f"{reason}.*--source-url"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no file")
    assert time.monotonic() - started < 30
    assert _starts(sharepoint_file) == ["window"]


@pytest.mark.usefixtures("short_limits")
def test_a_window_that_stays_open_is_named(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new browser gives the address to the open one, and ends without a download."""
    monkeypatch.setattr(browser, "_START_SECONDS", 60)
    monkeypatch.setenv("FAKE_BROWSER_MODE", "restarted")
    for _ in range(2):
        with (
            pytest.raises(ConfigurationError, match="still open"),
            downloaded_file(URL, open_window=True),
        ):
            pytest.fail("no file")
    assert _starts(sharepoint_file) == ["window", "hidden"]


@pytest.mark.usefixtures("short_limits")
def test_a_stuck_download_does_not_hide_a_complete_file(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BROWSER_MODE", "stuck")
    with downloaded_file(URL, open_window=True) as file:
        assert (file.name, file.read_bytes()) == (sharepoint_file.name, b"content")
    started = time.monotonic()
    with (
        pytest.raises(RemoteDocumentError, match="in a terminal window"),
        downloaded_file(URL, open_window=False),
    ):
        pytest.fail("no file")
    assert time.monotonic() - started < 30


def test_a_file_in_another_folder_is_found(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company setting can select the folder. The files in it belong to the user."""
    monkeypatch.setenv("FAKE_BROWSER_MODE", "redirected")
    for content in (b"first", b"second"):
        sharepoint_file.write_bytes(content)
        with downloaded_file(URL, open_window=True) as file:
            assert (file.name, file.read_bytes()) == (sharepoint_file.name, content)
        assert not file.exists()
    folder = sharepoint_file.with_name("Downloads")
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == {
        "Guide.docx": b"first",
        "Guide (1).docx": b"second",
    }
    assert _starts(sharepoint_file) == ["window", "hidden"]

    monkeypatch.setenv("FAKE_BROWSER_MODE", "closed")
    with (
        pytest.raises(RemoteDocumentError, match="was closed before"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("an older download is another document")


@pytest.mark.parametrize("name", ["", "Guide (1).docx"])
def test_a_number_that_belongs_to_the_document_stays(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Only the address can tell if the browser added the number."""
    monkeypatch.setenv("FAKE_BROWSER_MODE", "redirected")
    monkeypatch.setenv(
        "FAKE_BROWSER_FILE",
        str(sharepoint_file.rename(sharepoint_file.with_name("Guide (1).docx"))),
    )
    older = sharepoint_file.with_name("Downloads") / "Guide.docx"
    older.parent.mkdir()
    older.write_bytes(b"another document")
    with downloaded_file(URL, expected_name=name, open_window=True) as file:
        assert (file.name, file.read_bytes()) == (name or "Guide.docx", b"content")


def test_a_file_in_another_folder_can_move_while_the_browser_closes(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person sees the file at once, but a browser can need long to close."""
    monkeypatch.setenv("FAKE_BROWSER_MODE", "redirected")
    close = browser._close

    def _close(process: subprocess.Popen[bytes]) -> None:
        (sharepoint_file.with_name("Downloads") / sharepoint_file.name).unlink()
        close(process)

    monkeypatch.setattr(browser, "_close", _close)
    with downloaded_file(URL, open_window=True) as file:
        assert file.read_bytes() == b"content"


def test_a_file_in_another_folder_that_cannot_be_read_is_named(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BROWSER_MODE", "redirected")
    file = sharepoint_file.with_name("Downloads") / sharepoint_file.name

    def _refuse(*_: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("shutil.copyfile", _refuse)
    with (
        pytest.raises(RemoteDocumentError, match=r"Permission denied.*--source-url") as error,
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no copy")
    assert str(file) in str(error.value)
    assert file.is_file()


def test_a_relative_data_folder_works(
    sharepoint_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`XDG_DATA_HOME` can be relative."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(browser, "app_data_folder", lambda: Path("data"))
    monkeypatch.setenv("FAKE_BROWSER_MODE", "redirected")
    with downloaded_file(URL, open_window=True) as file:
        assert file.name == sharepoint_file.name


@pytest.mark.parametrize("content", [b"", b"damaged" * 1000])
def test_a_record_that_cannot_be_read_changes_nothing(
    app_data: Path, sharepoint_file: Path, content: bytes
) -> None:
    history = app_data / "browser/Fake/Default/History"
    history.parent.mkdir(parents=True)
    history.write_bytes(content)
    with downloaded_file(URL, open_window=False) as file:
        assert file.name == sharepoint_file.name


def test_the_browser_closes_with_the_program_of_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows also looks in the current folder, where a pull request can put a `taskkill.exe`."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SYSTEMROOT", "/windows")
    commands: list[list[str]] = []

    def _run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", _run)
    with subprocess.Popen([sys.executable, "-c", ""]) as process:
        run_browser._ask_to_close(process)
    program = str(Path("/windows/System32/taskkill.exe"))
    assert commands == [[program, "/PID", str(process.pid)]]


def test_a_killed_docvendor_leaves_no_browser(tmp_path: Path, sharepoint_file: Path) -> None:
    """A browser that stays open keeps the profile, and each later download would fail."""
    program = (
        "import sys; from pathlib import Path; "
        "from docvendor.adapters.sources.local import browser; "
        "folders = map(Path, sys.argv[1:3]); "
        "browser._run(sys.argv[3:], 'x', *folders, expected_name='', with_window=False)"
    )
    folders = [str(tmp_path / name) for name in ("profile/Fake", "downloads")]
    for folder in folders:
        Path(folder).mkdir(parents=True)
    _, command = browser.find_browser()
    env = {**os.environ, "FAKE_BROWSER_MODE": "nothing"}
    docvendor = subprocess.Popen([sys.executable, "-c", program, *folders, *command], env=env)
    alive = sharepoint_file.with_name("alive.txt")
    _wait_until(alive.exists)
    docvendor.kill()
    docvendor.wait()

    def _has_ended() -> bool:
        size = alive.stat().st_size
        time.sleep(1)
        return alive.stat().st_size == size

    _wait_until(_has_ended)


def test_two_downloads_never_share_the_browser(sharepoint_file: Path) -> None:
    """The second address would open in the first browser, and the files could be mixed up."""
    with (
        browser._only_one_download(),
        pytest.raises(ConfigurationError, match="Another docvendor"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no file")
    assert not sharepoint_file.with_name("starts.txt").exists()
    with downloaded_file(URL, open_window=True), browser._only_one_download():
        pass  # the conversion of the file does not block the next download


@pytest.mark.usefixtures("sharepoint_file")
def test_a_lock_that_cannot_work_stops_the_download(app_data: Path) -> None:
    lock = app_data / "browser.lock"
    app_data.mkdir()
    lock.write_bytes(b"damaged" * 100)
    with (
        pytest.raises(ConfigurationError, match=r"Cannot use .*browser\.lock"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no file")
    lock.write_bytes(b"")
    lock.chmod(0o444)  # SQLite gives it to two programs at the same time
    with pytest.raises(ConfigurationError, match=r"Cannot use .*browser\.lock"):
        sign_out()
    lock.chmod(0o644)
    assert sign_out() is None


@pytest.mark.parametrize("profile", ["Default", "Profile 1"])
def test_other_settings_of_the_profile_stay(
    app_data: Path, sharepoint_file: Path, profile: str
) -> None:
    """A sign-in can add a second profile, and the browser then uses that one."""
    settings = app_data / "browser/Fake" / profile / "Preferences"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"download": {"x": 1}, "y": 2}', encoding="utf-8")
    with downloaded_file(URL, open_window=False) as file:
        saved = json.loads(settings.read_text(encoding="utf-8"))
        assert Path(saved["download"]["default_directory"]) == file.parent
    assert (saved["download"]["x"], saved["y"]) == (1, 2)
    settings.write_text("damaged", encoding="utf-8")
    with downloaded_file(URL, open_window=False) as file:
        assert file.name == sharepoint_file.name


def test_sign_out_deletes_only_the_profile(app_data: Path, sharepoint_file: Path) -> None:
    assert sign_out() is None
    with downloaded_file(URL, open_window=True):
        pass
    result = app_data / "fetched/Guide-1/source.md"
    result.parent.mkdir(parents=True)
    result.write_text("text", encoding="utf-8")
    folder = app_data / "browser"
    with browser._only_one_download(), pytest.raises(ConfigurationError, match="Another docvendor"):
        sign_out()
    assert folder.is_dir()
    assert sign_out() == folder
    assert not folder.exists()
    assert result.is_file()
    assert _starts(sharepoint_file) == ["window"]


@pytest.mark.usefixtures("app_data")
def test_a_browser_that_does_not_start_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser", lambda: ("Fake", ["missing-browser"]))
    with (
        pytest.raises(ConfigurationError, match="Cannot use the browser"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no file")


def test_the_check_for_administrator_rights_works_on_this_system() -> None:
    """The fixture `normal_rights` replaces it in every other test."""
    assert _is_administrator() in ({True, False} if sys.platform == "win32" else {False})


def test_a_terminal_with_administrator_rights_is_refused(
    sharepoint_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There, Edge starts again as another program that docvendor cannot close."""
    monkeypatch.setattr(browser, "_is_administrator", lambda: True)
    with (
        pytest.raises(ConfigurationError, match="administrator rights"),
        downloaded_file(URL, open_window=True),
    ):
        pytest.fail("no file")
    assert not sharepoint_file.with_name("starts.txt").exists()


def test_edge_comes_before_chrome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    for name in ("ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    with pytest.raises(ConfigurationError, match="Microsoft Edge or Google Chrome"):
        find_browser()
    for name, program in (
        ("Chrome", "Google/Chrome/Application/chrome.exe"),
        ("Edge", "Microsoft/Edge/Application/msedge.exe"),
    ):
        path = tmp_path / program
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        assert find_browser() == (name, [str(path)])


class _SignInServer(BaseHTTPRequestHandler):
    """Gives a file only to a browser with a cookie, and sets that cookie on a sign-in page."""

    def do_GET(self) -> None:
        if "session=1" not in self.headers.get("Cookie", ""):
            self.send_response(302)
            self.send_header("Set-Cookie", "session=1; Path=/; Max-Age=3600; HttpOnly")
            self.send_header("Location", self.path)
            self.end_headers()
            return
        self.send_response(200)
        # As SharePoint does. Without it, Edge shows a PDF and some Office files.
        self.send_header("Content-Type", mimetypes.guess_type(self.path)[0] or "")
        self.send_header("Content-Disposition", "attachment")
        self.send_header("Content-Length", "7")
        self.end_headers()
        self.wfile.write(b"content")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Keep the output of the tests clean."""


@pytest.fixture
def sign_in_server() -> Generator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), _SignInServer) as server:
        # The default interval makes shutdown() wait.
        Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.fixture
def installed_browser(app_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stand-in cannot show what a real browser does with the options and the settings."""
    try:
        name, command = find_browser()
    except ConfigurationError:
        pytest.skip("no browser on this computer")
    # Without it, macOS can ask for the password of the key chain.
    monkeypatch.setattr(browser, "find_browser", lambda: (name, [*command, "--use-mock-keychain"]))
    (app_data / f"browser/{name}").mkdir(parents=True)  # no window in a test
    monkeypatch.setattr(browser, "_START_SECONDS", 90)  # the first start on a new computer
    # Windows marks a program that is new on the computer in this way. Edge must not start again.
    monkeypatch.setenv("__COMPAT_LAYER", "DetectorsAppHealth")


@pytest.mark.usefixtures("installed_browser")
@pytest.mark.parametrize("name_of_file", ["guide.pdf", "guide.docx"])
def test_the_installed_browser_saves_the_file(sign_in_server: str, name_of_file: str) -> None:
    with downloaded_file(f"{sign_in_server}/{name_of_file}", open_window=False) as file:
        assert (file.name, file.read_bytes()) == (name_of_file, b"content")


@pytest.mark.usefixtures("installed_browser")
def test_the_installed_browser_records_another_folder(
    tmp_path: Path, sign_in_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "Downloads"
    folder.mkdir()
    prepare = browser._prepare
    monkeypatch.setattr(browser, "_prepare", lambda profile, _: prepare(profile, folder))
    with downloaded_file(f"{sign_in_server}/guide.docx", open_window=False) as file:
        assert (file.name, file.read_bytes()) == ("guide.docx", b"content")
        assert file.parent != folder
    assert [path.name for path in folder.iterdir()] == ["guide.docx"]


@pytest.mark.usefixtures("installed_browser")
def test_the_installed_browser_uses_the_settings_in_a_second_profile(
    app_data: Path, tmp_path: Path, sign_in_server: str
) -> None:
    folder = tmp_path / "Downloads"
    folder.mkdir()
    [data] = (app_data / "browser").iterdir()
    (data / "Local State").write_text('{"profile": {"last_used": "Profile 1"}}', encoding="utf-8")
    browser._prepare(data, folder)
    (data / "Default").rename(data / "Profile 1")
    with downloaded_file(f"{sign_in_server}/guide.docx", open_window=False) as file:
        assert (file.name, file.read_bytes()) == ("guide.docx", b"content")
    assert (data / "Profile 1/History").is_file()
    assert not list(folder.iterdir())
