"""Unit tests for filesystem adapter."""

import os
import stat
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.filesystem import (
    LocalDocumentWriter,
    app_data_folder,
    atomic_write_bytes,
    ensure_within_root,
    is_file,
    swap_outputs,
)
from docvendor.domain.errors import ExportError, RemoteDocumentError
from docvendor.domain.models import StagedDocument


@pytest.mark.parametrize("prefix", ["\\\\?\\", "\\\\?\\UNC\\"])
def test_a_long_path_prefix_is_no_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    """Windows returns it when another thread creates a parent folder at the same moment."""
    root = "\\\\server\\share" if "UNC" in prefix else str(tmp_path)
    long_root = prefix + root.removeprefix("\\\\")
    resolved = {"inside": f"{long_root}{os.sep}docs", "outside": f"{long_root}-other"}
    monkeypatch.setattr(Path, "resolve", lambda self: Path(resolved.get(str(self), root)))

    ensure_within_root(Path(root), Path("inside"), "folder", allow_root=False)
    with pytest.raises(ExportError, match="escapes"):
        ensure_within_root(Path(root), Path("outside"), "folder", allow_root=False)


def test_atomic_write_bytes_creates_overwrites_and_sets_mode(tmp_path: Path) -> None:
    target = tmp_path / "nested/dir/doc.md"
    atomic_write_bytes(target, b"first")
    assert target.read_bytes() == b"first"
    if os.name == "posix":  # Windows has no POSIX file modes
        assert stat.S_IMODE(target.stat().st_mode) == 0o644

    atomic_write_bytes(target, b"second")
    assert target.read_bytes() == b"second"
    assert list(target.parent.glob("*.tmp")) == []


def test_local_writer_exists_only_for_files(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    (tmp_path / "docs").mkdir()
    assert not writer.exists(PurePosixPath("docs"))
    assert not writer.exists(PurePosixPath("docs/missing.md"))

    (tmp_path / "docs/a.md").write_text("hi", encoding="utf-8")
    assert writer.exists(PurePosixPath("docs/a.md"))


def test_local_writer_install_and_replaces_assets(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    old_asset = tmp_path / "docs/assets/1/old.png"
    old_asset.parent.mkdir(parents=True)
    old_asset.write_bytes(b"old")

    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Doc", encoding="utf-8")
        assets = staging / "assets/1"
        assets.mkdir(parents=True)
        (assets / "new.png").write_bytes(b"new")

        writer.install(
            StagedDocument(markdown_file=md, assets_dir=assets),
            PurePosixPath("docs/a.md"),
            PurePosixPath("docs/assets/1"),
        )

    assert (tmp_path / "docs/a.md").read_text(encoding="utf-8") == "# Doc"
    assert not old_asset.exists()
    assert (tmp_path / "docs/assets/1/new.png").read_bytes() == b"new"


def test_local_writer_install_without_assets_clears_old_assets(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    old_dir = tmp_path / "docs/assets/1"
    old_dir.mkdir(parents=True)
    (old_dir / "old.png").write_bytes(b"old")

    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Clean", encoding="utf-8")
        writer.install(
            StagedDocument(markdown_file=md, assets_dir=None),
            PurePosixPath("docs/a.md"),
            PurePosixPath("docs/assets/1"),
        )

    assert not old_dir.exists()
    assert (tmp_path / "docs/a.md").read_text(encoding="utf-8") == "# Clean"


def test_local_writer_install_raises_export_error_when_target_is_directory(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    (tmp_path / "docs/a.md").mkdir(parents=True)

    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Doc", encoding="utf-8")
        with pytest.raises(ExportError, match=r"cannot write docs/a\.md"):
            writer.install(
                StagedDocument(markdown_file=md),
                PurePosixPath("docs/a.md"),
                PurePosixPath("docs/assets/1"),
            )


def test_local_writer_staging_is_removed_on_exit(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    with writer.staging() as staging:
        captured = staging
        assert captured.is_dir()
    assert not captured.exists()


def test_local_writer_install_blocks_symlink_escape(
    tmp_path: Path,
    make_symlink: Callable[[Path, Path], None],
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("important", encoding="utf-8")

    (workspace / "docs").mkdir()
    make_symlink(workspace / "docs/assets", outside)

    writer = LocalDocumentWriter(workspace)
    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Doc", encoding="utf-8")
        with pytest.raises(ExportError, match="escapes target root"):
            writer.install(
                StagedDocument(markdown_file=md, assets_dir=None),
                PurePosixPath("docs/a.md"),
                PurePosixPath("docs/assets/1"),
            )

    assert sentinel.read_text(encoding="utf-8") == "important"


def test_local_writer_read_bytes(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    assert writer.read_bytes(PurePosixPath("docs/missing.md")) is None
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a.md").write_bytes(b"hello")
    assert writer.read_bytes(PurePosixPath("docs/a.md")) == b"hello"


def test_local_writer_atomic_asset_swap_preserves_old_assets_on_failure(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    old_asset = tmp_path / "docs/assets/1/old.png"
    old_asset.parent.mkdir(parents=True)
    old_asset.write_bytes(b"old-asset")
    # Block writing target file by placing a directory where docs/a.md should go.
    (tmp_path / "docs/a.md").mkdir(parents=True)

    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Doc", encoding="utf-8")
        assets = staging / "assets/1"
        assets.mkdir(parents=True)
        (assets / "new.png").write_bytes(b"new-asset")

        with pytest.raises(ExportError, match=r"cannot write docs/a\.md"):
            writer.install(
                StagedDocument(markdown_file=md, assets_dir=assets),
                PurePosixPath("docs/a.md"),
                PurePosixPath("docs/assets/1"),
            )

    assert old_asset.read_bytes() == b"old-asset"
    assert list((tmp_path / "docs/assets").glob("*.new.*")) == []


def test_local_writer_restores_old_assets_when_directory_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = LocalDocumentWriter(tmp_path)
    old_asset = tmp_path / "docs/assets/1/old.png"
    old_asset.parent.mkdir(parents=True)
    old_asset.write_bytes(b"old-asset")
    target_assets = tmp_path / "docs/assets/1"

    original_replace = Path.replace

    def _flaky_replace(self: Path, dst: Path) -> Path:
        if ".new." in self.name and dst == target_assets:
            raise OSError("simulated rename failure")
        return original_replace(self, dst)

    monkeypatch.setattr(Path, "replace", _flaky_replace)

    with writer.staging() as staging:
        md = staging / "1.md"
        md.write_text("# Doc", encoding="utf-8")
        assets = staging / "assets/1"
        assets.mkdir(parents=True)
        (assets / "new.png").write_bytes(b"new-asset")

        with pytest.raises(ExportError, match="simulated rename failure"):
            writer.install(
                StagedDocument(markdown_file=md, assets_dir=assets),
                PurePosixPath("docs/a.md"),
                PurePosixPath("docs/assets/1"),
            )

    assert old_asset.read_bytes() == b"old-asset"


def _lock_files(monkeypatch: pytest.MonkeyPatch, *, refusals: int) -> list[float]:
    """Refuse the first moves to each path, as Windows does while a scanner reads it.

    The list that it returns gets the seconds of each wait.
    """
    waits: list[float] = []
    refused: Counter[Path] = Counter()
    real_replace = Path.replace

    def _replace(path: Path, target: Path) -> Path:
        if refused[target] < refusals:
            refused[target] += 1
            raise PermissionError("file is open")
        return real_replace(path, target)

    monkeypatch.setattr(Path, "replace", _replace)
    monkeypatch.setattr("docvendor.adapters.filesystem.time.sleep", waits.append)
    return waits


def test_a_file_that_is_locked_for_a_moment_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "metadata.yaml"
    target.write_bytes(b"old")
    waits = _lock_files(monkeypatch, refusals=2)
    atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"new"
    assert len(waits) == 2


def test_a_file_that_stays_locked_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "metadata.yaml"
    target.write_bytes(b"old")
    waits = _lock_files(monkeypatch, refusals=100)
    with pytest.raises(PermissionError):
        atomic_write_bytes(target, b"new")
    assert [path.name for path in tmp_path.iterdir()] == ["metadata.yaml"]
    assert target.read_bytes() == b"old"
    assert 0.5 <= sum(waits) <= 2  # a virus scanner needs a moment, a person does not wait


def test_folders_that_are_locked_for_a_moment_are_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, staging, out, new_dir = (tmp_path / name for name in ("root", "staging", "out", "new"))
    for folder, content in (
        (root / "docs/assets/1", b"old"),
        (staging / "assets/1", b"new"),
        (out / "attachments", b"old"),
        (new_dir / "attachments", b"new"),
    ):
        folder.mkdir(parents=True)
        (folder / "a.png").write_bytes(content)
    (staging / "1.md").write_text("# Doc", encoding="utf-8")
    _lock_files(monkeypatch, refusals=1)

    LocalDocumentWriter(root).install(
        StagedDocument(staging / "1.md", staging / "assets/1"),
        PurePosixPath("docs/a.md"),
        PurePosixPath("docs/assets/1"),
    )
    swap_outputs(new_dir, out, ("attachments",))

    assert (root / "docs/assets/1/a.png").read_bytes() == b"new"
    assert (out / "attachments/a.png").read_bytes() == b"new"


def test_local_writer_exists_rejects_escaping_symlink(
    tmp_path: Path,
    make_symlink: Callable[[Path, Path], None],
) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    secret = outside / "secret.md"
    secret.write_text("outside", encoding="utf-8")
    (workspace / "docs").mkdir()
    make_symlink(workspace / "docs/link.md", secret)

    writer = LocalDocumentWriter(workspace)
    assert writer.exists(PurePosixPath("docs/link.md")) is False
    assert writer.read_bytes(PurePosixPath("docs/link.md")) is None


def test_nul_byte_is_rejected_even_when_the_os_resolves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows resolves such a path without an error; POSIX raises ValueError.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    with pytest.raises(RemoteDocumentError, match="cannot be resolved"):
        ensure_within_root(
            tmp_path,
            tmp_path / "a\x00b.md",
            "Link",
            allow_root=False,
            error_cls=RemoteDocumentError,
        )


def test_unusable_paths_raise_error_cls_or_count_as_missing(tmp_path: Path) -> None:
    with pytest.raises(RemoteDocumentError, match="cannot be resolved"):
        ensure_within_root(
            tmp_path,
            tmp_path / "a\x00b.md",
            "Link",
            allow_root=False,
            error_cls=RemoteDocumentError,
        )
    assert is_file(tmp_path / ("x" * 5000)) is False  # Path.is_file() raises OSError here


@pytest.mark.parametrize("undo_works", [True, False])
def test_swap_outputs_puts_the_old_result_back_after_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo_works: bool
) -> None:
    names = ("source.md", "attachments", "provenance.json")
    out, new_dir = tmp_path / "out", tmp_path / "new"
    for folder in (out, new_dir):
        (folder / "attachments").mkdir(parents=True)
        (folder / "attachments/a.png").write_text(folder.name, encoding="utf-8")
        (folder / "source.md").write_text(folder.name, encoding="utf-8")
        (folder / "provenance.json").write_text(folder.name, encoding="utf-8")

    real_replace = Path.replace

    def _refuse(self: Path, target: Path) -> Path:
        is_undo = self.parent.name == "new-old"
        if self == new_dir / "attachments" or (is_undo and not undo_works):
            raise PermissionError("file is open")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _refuse)
    monkeypatch.setattr("docvendor.adapters.filesystem._LOCK_WAITS_SECONDS", ())
    with pytest.raises(ExportError, match="file is open") as error:
        swap_outputs(new_dir, out, names)

    if undo_works:
        files = [out / "source.md", out / "attachments/a.png", out / "provenance.json"]
        assert [file.read_text(encoding="utf-8") for file in files] == ["out"] * len(files)
        assert not (out / "new-old").exists()
    else:
        assert not (out / "provenance.json").exists()
        kept = out / "new-old"
        assert str(kept) in str(error.value)
        files = [kept / "source.md", kept / "attachments/a.png", kept / "provenance.json"]
        assert [file.read_text(encoding="utf-8") for file in files] == ["out"] * len(files)


@pytest.mark.parametrize("after", range(1, 7))
def test_an_interrupted_swap_loses_no_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: int
) -> None:
    """Ctrl+C can arrive when a file is moved, but before the program knows it."""
    names = ("source.md", "attachments", "provenance.json")
    out, new_dir = tmp_path / "out", tmp_path / "new"
    for folder in (out, new_dir):
        folder.mkdir()
        for name in names:
            (folder / name).write_text(folder.name, encoding="utf-8")

    real_replace, moves = Path.replace, []

    def _interrupt(self: Path, target: Path) -> Path:
        moved = real_replace(self, target)
        moves.append(target)
        if len(moves) == after:
            raise KeyboardInterrupt
        return moved

    monkeypatch.setattr(Path, "replace", _interrupt)
    with pytest.raises(KeyboardInterrupt):
        swap_outputs(new_dir, out, names)
    assert {path.name: path.read_text(encoding="utf-8") for path in out.iterdir()} == dict.fromkeys(
        names, "out"
    )


def test_local_writer_assets_sha256_follows_names_and_content(tmp_path: Path) -> None:
    writer = LocalDocumentWriter(tmp_path)
    folder = PurePosixPath("docs/assets/1")
    assert writer.assets_sha256(folder) is None
    (tmp_path / folder / "sub").mkdir(parents=True)
    assert writer.assets_sha256(folder) is None  # no file

    (tmp_path / folder / "a.png").write_bytes(b"a")
    (tmp_path / folder / "sub/b.png").write_bytes(b"b")
    first = writer.assets_sha256(folder)
    assert first is not None
    for system_file in (".DS_Store", "Thumbs.db", "desktop.ini"):
        (tmp_path / folder / system_file).write_bytes(b"x")
    assert writer.assets_sha256(folder) == first

    (tmp_path / folder / "a.png").write_bytes(b"edited")
    edited = writer.assets_sha256(folder)
    (tmp_path / folder / "a.png").rename(tmp_path / folder / "c.png")
    renamed = writer.assets_sha256(folder)
    (tmp_path / folder / "c.png").unlink()
    assert len({first, edited, renamed, writer.assets_sha256(folder)}) == 4


def test_local_writer_assets_sha256_of_an_unusable_folder_is_a_difference(
    tmp_path: Path, make_symlink: Callable[[Path, Path], None]
) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "a.png").write_bytes(b"a")
    make_symlink(root / "assets", outside)
    assert LocalDocumentWriter(root).assets_sha256(PurePosixPath("assets")) == "unreadable"


def test_local_writer_remove(tmp_path: Path) -> None:
    (tmp_path / "docs/assets/1").mkdir(parents=True)
    (tmp_path / "docs/assets/1/a.png").write_bytes(b"a")
    (tmp_path / "docs/a.md").write_bytes(b"a")
    writer = LocalDocumentWriter(tmp_path)

    for path in ("docs/a.md", "docs/assets/1", "docs/gone.md"):
        writer.remove(PurePosixPath(path))

    assert [path.name for path in (tmp_path / "docs").rglob("*")] == ["assets"]


@pytest.mark.parametrize("path", ["../a.md", "..", "."])
def test_local_writer_remove_never_leaves_the_root(tmp_path: Path, path: str) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "a.md").write_bytes(b"a")
    with pytest.raises(ExportError, match="escapes target root"):
        LocalDocumentWriter(root).remove(PurePosixPath(path))
    assert (tmp_path / "a.md").is_file()
    assert root.is_dir()


@pytest.mark.parametrize(
    ("platform", "variable", "without_it"),
    [
        ("win32", "LOCALAPPDATA", "AppData/Local"),
        ("darwin", None, "Library/Application Support"),
        ("linux", "XDG_DATA_HOME", ".local/share"),
    ],
)
def test_the_app_data_folder_of_each_system(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    variable: str | None,
    without_it: str,
) -> None:
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    assert app_data_folder() == tmp_path / without_it / "docvendor"
    if variable is not None:
        monkeypatch.setenv(variable, str(tmp_path / "own"))
        assert app_data_folder() == tmp_path / "own" / "docvendor"
