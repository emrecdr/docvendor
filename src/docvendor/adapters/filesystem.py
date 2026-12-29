"""Local filesystem adapter: atomic writes and installing staged documents."""

import hashlib
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from docvendor.domain.errors import ExportError, SyncError
from docvendor.domain.models import StagedDocument

FILE_MODE = 0o644
# macOS and Windows write these when a person opens a folder.
_SYSTEM_FILES = frozenset({".ds_store", "desktop.ini", "thumbs.db"})
_LOCK_WAITS_SECONDS = (0.05, 0.15, 0.3, 0.5)
_LONG_PATH_PREFIX = "\\\\?\\"
_NETWORK_PREFIX = f"{_LONG_PATH_PREFIX}UNC\\"


def ensure_within_root(
    root: Path,
    candidate: Path,
    label: str,
    *,
    allow_root: bool,
    error_cls: type[SyncError] = ExportError,
) -> None:
    """Verify `candidate` resolves inside `root`, raising `error_cls` on escape."""
    if "\x00" in str(candidate):  # e.g. from a Markdown link; Windows resolves it without an error
        raise error_cls(f"{label} cannot be resolved: NUL byte in path")
    try:
        root_resolved = _resolve(root)
        resolved = _resolve(candidate)
    except (OSError, ValueError) as exc:
        raise error_cls(f"{label} cannot be resolved: {exc}") from exc
    if not resolved.is_relative_to(root_resolved) or (not allow_root and resolved == root_resolved):
        raise error_cls(f"{label} escapes target root {root}: {candidate}")


def _resolve(path: Path) -> Path:
    r"""Resolve `path` without the Windows prefix `\\?\`, which would look like another place.

    Python keeps the prefix when another thread creates a parent folder of `path` in between.
    """
    resolved = str(path.resolve())
    if resolved.startswith(_NETWORK_PREFIX):
        return Path("\\\\" + resolved.removeprefix(_NETWORK_PREFIX))
    return Path(resolved.removeprefix(_LONG_PATH_PREFIX))


def is_file(path: Path) -> bool:
    """`Path.is_file()` that treats a name the OS rejects (e.g. too long) as missing."""
    try:
        return path.is_file()
    except OSError:
        return False


def flat_name(stem: str, key: str) -> str:
    """Return a short name that every system accepts. Another `key` gives another name."""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", stem).strip("-") or "doc"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    return f"{slug[:40]}-{digest}"


def app_data_folder() -> Path:
    """Return the folder for data of docvendor. On Windows, it stays on this computer."""
    match sys.platform:
        case "win32":
            base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        case "darwin":
            base = Path.home() / "Library" / "Application Support"
        case _:
            base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base, "docvendor")


def read_utf8(path: Path) -> str:
    """Read a staged file. Raise ExportError when it is unreadable or not UTF-8."""
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        raise ExportError(f"cannot process {path.name}: {exc}") from exc


def write_utf8(path: Path, text: str) -> None:
    """Write a staged file, with LF line endings on every system."""
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ExportError(f"cannot write {path.name}: {exc}") from exc


def _move(source: Path, target: Path) -> None:
    """Move `source` to `target`, and try again for a moment when a file is in use.

    Windows refuses the move while another program, such as a virus scanner, reads one of them.
    """
    for seconds in _LOCK_WAITS_SECONDS:
        try:
            source.replace(target)
        except PermissionError:
            time.sleep(seconds)
        else:
            return
    source.replace(target)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` so that readers never see a partially written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.chmod(FILE_MODE)  # mkstemp creates 0600 files
        _move(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def swap_outputs(new_dir: Path, out: Path, names: Sequence[str]) -> None:
    """Replace `names` in `out` with those in `new_dir`, a folder on the same file system.

    The last name marks a complete result. It is removed first and moved in last, so an
    interrupted swap never looks complete. After an error, the old files are moved back. When
    that fails too, they stay in `old_dir`, which is in `out` because the caller deletes `new_dir`.
    """
    old_dir = out / f"{new_dir.name}-old"
    moves = [(out / name, old_dir / name) for name in reversed(names)]
    moves += [(new_dir / name, out / name) for name in names]
    done: list[tuple[Path, Path]] = []
    old_dir.mkdir()
    try:
        for source, target in moves:
            if source.exists(follow_symlinks=False):
                done.append((source, target))  # before the move: Ctrl+C can arrive in between
                _move(source, target)
    except BaseException as exc:
        hint = ""
        try:
            for source, target in reversed(done):
                if target.exists(follow_symlinks=False):
                    _move(target, source)
        except OSError:
            hint = f"; the earlier files are in {old_dir}"
        else:
            shutil.rmtree(old_dir, ignore_errors=True)
        if isinstance(exc, OSError):
            raise ExportError(f"cannot replace the files in {out}: {exc}{hint}") from exc
        raise
    shutil.rmtree(old_dir, ignore_errors=True)


class LocalDocumentWriter:
    """DocumentWriter that saves documents below `root` (the manifest directory)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def exists(self, destination: PurePosixPath) -> bool:
        target = self._root / destination
        try:
            self._ensure_within_root(target, "destination file", allow_root=False)
            return target.is_file()
        except ExportError:
            return False

    def read_bytes(self, destination: PurePosixPath) -> bytes | None:
        target = self._root / destination
        try:
            self._ensure_within_root(target, "destination file", allow_root=False)
            return target.read_bytes() if target.is_file() else None
        except OSError, ExportError:
            return None

    def assets_sha256(self, assets_destination: PurePosixPath) -> str | None:
        folder = self._root / assets_destination
        hasher = hashlib.sha256()
        try:
            self._ensure_within_root(folder, "assets directory", allow_root=False)
            files = {
                # macOS can return a name in another Unicode form than Linux and Windows.
                unicodedata.normalize("NFC", path.relative_to(folder).as_posix()): path
                for path in folder.rglob("*")
                if path.name.lower() not in _SYSTEM_FILES and path.is_file()
            }
            for name, path in sorted(files.items()):
                with path.open("rb") as file:
                    content = hashlib.file_digest(file, "sha256").hexdigest()
                hasher.update(f"{name}\0{content}\0".encode())
        except OSError, ExportError:
            return "unreadable"  # equals no hash, so it counts as a difference
        return hasher.hexdigest() if files else None

    def remove(self, path: PurePosixPath) -> None:
        target = self._root / path
        self._ensure_within_root(target, "path to delete", allow_root=False)
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        except OSError as exc:
            raise ExportError(f"cannot delete {path}: {exc}") from exc

    @contextmanager
    def staging(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory(prefix="docvendor-") as tmp:
            yield Path(tmp)

    def _ensure_within_root(self, candidate: Path, label: str, *, allow_root: bool) -> None:
        ensure_within_root(self._root, candidate, label, allow_root=allow_root)

    def install(
        self,
        staged: StagedDocument,
        destination: PurePosixPath,
        assets_destination: PurePosixPath,
    ) -> None:
        target_file = self._root / destination
        target_assets = self._root / assets_destination
        self._ensure_within_root(target_file.parent, "destination directory", allow_root=True)
        self._ensure_within_root(target_file, "destination file", allow_root=False)
        self._ensure_within_root(target_assets, "assets directory", allow_root=False)
        try:
            markdown_bytes = staged.markdown_file.read_bytes()
            if staged.assets_dir is not None and staged.assets_dir.is_dir():
                self._install_with_assets(
                    target_file, target_assets, staged.assets_dir, markdown_bytes
                )
            else:
                atomic_write_bytes(target_file, markdown_bytes)
                if target_assets.exists():
                    shutil.rmtree(target_assets)
        except OSError as exc:
            raise ExportError(f"cannot write {destination}: {exc}") from exc

    def _install_with_assets(
        self,
        target_file: Path,
        target_assets: Path,
        staged_assets: Path,
        markdown_bytes: bytes,
    ) -> None:
        target_assets.parent.mkdir(parents=True, exist_ok=True)
        new_assets = Path(
            tempfile.mkdtemp(dir=target_assets.parent, prefix=f".{target_assets.name}.new.")
        )
        old_assets: Path | None = None
        try:
            shutil.copytree(staged_assets, new_assets, dirs_exist_ok=True)
            atomic_write_bytes(target_file, markdown_bytes)
            if target_assets.exists():
                old_assets = (
                    target_assets.parent / f".{target_assets.name}.old.{uuid.uuid4().hex[:8]}"
                )
                _move(target_assets, old_assets)
            try:
                _move(new_assets, target_assets)
            except BaseException:
                if old_assets is not None and old_assets.exists() and not target_assets.exists():
                    _move(old_assets, target_assets)
                raise
        except BaseException:
            shutil.rmtree(new_assets, ignore_errors=True)
            raise
        if old_assets is not None and old_assets.exists():
            shutil.rmtree(old_assets, ignore_errors=True)
