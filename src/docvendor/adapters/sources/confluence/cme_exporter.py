"""Runs confluence-markdown-exporter (`cme`) as a subprocess into a staging directory."""

import json
import logging
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from importlib.metadata import entry_points, version
from pathlib import Path, PurePosixPath
from typing import Self

from pydantic import BaseModel, Field, ValidationError

from docvendor.adapters.filesystem import is_file, read_utf8, write_utf8
from docvendor.adapters.http import ssl_cert_file, untrusted_certificate_message
from docvendor.adapters.markdown_utils import (
    LINK_TARGET_TITLE_RE,
    MARKDOWN_LINK_OR_IMAGE_RE,
    LineKind,
    frontmatter_end_index,
    iter_markdown_lines,
    sub_links,
)
from docvendor.adapters.sources.confluence import run_cme
from docvendor.adapters.sources.confluence.settings import ConfluenceSettings, secret_value
from docvendor.adapters.validation import scrubbed_child_env
from docvendor.domain.errors import ConfigurationError, ExportError
from docvendor.domain.models import AttachmentsExportMode, StagedDocument

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 600
START_CHECK_TIMEOUT_SECONDS = 60.0
_OUTPUT_TAIL_CHARS = 2000
_AGENT_EXPORT_DEFAULTS: dict[str, str] = {
    "CME_EXPORT__PAGE_BREADCRUMBS": "false",
    "CME_EXPORT__INCLUDE_TOC": "false",
    "CME_EXPORT__INCLUDE_DOCUMENT_TITLE": "true",
    "CME_EXPORT__COMMENTS_EXPORT": "none",
    "CME_EXPORT__PAGE_METADATA_IN_FRONTMATTER": "false",
    "CME_EXPORT__CONFLUENCE_URL_IN_FRONTMATTER": "none",
    "CME_EXPORT__PAGE_PROPERTIES_FORMAT": "table",
    "CME_EXPORT__PAGE_PROPERTIES_REPORT_FORMAT": "frozen",
    "CME_EXPORT__CONVERT_FONT_COLORS": "false",
    "CME_EXPORT__CONVERT_STATUS_BADGES": "false",
    "CME_EXPORT__CONVERT_TEXT_HIGHLIGHTS": "false",
    "CME_EXPORT__TABLE_FORMAT": "markdown",
    "CME_EXPORT__TABLE_COLUMN_WIDTH": "compact",
    "CME_EXPORT__INCLUDE_MACRO": "inline",
    "CME_CONNECTION_CONFIG__MAX_WORKERS": "4",
}
_CME_LOCKFILE_NAME = "confluence-lock.json"
_CA_BUNDLE_VARIABLE = "CME_CONNECTION_CONFIG__CA_BUNDLE"
_HTTP_ERROR_RE = re.compile(r"^HTTP \d{3} for \S+$", re.MULTILINE)  # written by `run_cme.py`


def resolve_cme_command(*, use_system_ca: bool) -> list[str]:
    """Return the command that starts the `cme` of this environment through `run_cme.py`."""
    if not entry_points(group="console_scripts", name="cme"):
        raise ConfigurationError(
            "'cme' is not installed; run 'uv sync' to install confluence-markdown-exporter"
        )
    options = [run_cme.SYSTEM_CA_OPTION] if use_system_ca else []
    # With -P, Python does not load a module from the folder that cme writes to.
    return [sys.executable, "-P", "-m", run_cme.__name__, *options]


def check_cme_starts(
    command: Sequence[str],
    config_path: Path,
    *,
    timeout_seconds: float = START_CHECK_TIMEOUT_SECONDS,
) -> None:
    """Run `cme version`; raise ConfigurationError when cme is installed but cannot start.

    Without `config_path`, cme creates a settings folder in the home folder, which can be read-only.
    """
    env = {**scrubbed_child_env(), "CME_CONFIG_PATH": str(config_path)}
    try:
        completed = _run_cme([*command, "version"], env, timeout_seconds=timeout_seconds)
    except (OSError, subprocess.TimeoutExpired) as exc:
        cause = str(exc)
    else:
        if completed.returncode == 0:
            return
        output = _tail(completed.stderr or completed.stdout)
        cause = f"exit code {completed.returncode}: {output}"
    raise ConfigurationError(
        f"cme cannot start ({cause}); delete .venv and run 'uv sync', or reinstall docvendor"
    )


@contextmanager
def cme_config_file(settings: ConfluenceSettings) -> Generator[Path]:
    """Yield the cme config path.

    If CME_CONFIG_PATH is set, that file is used as-is. Otherwise a temporary app_data.json
    (mode 0600, inside a private temp dir) is generated from our env vars and deleted afterwards.
    """
    if settings.cme_config_path is not None:
        if not settings.cme_config_path.is_file():
            raise ConfigurationError(f"CME_CONFIG_PATH does not exist: {settings.cme_config_path}")
        yield settings.cme_config_path
        return

    if settings.auth_type == "cloud":
        credentials = {
            "username": settings.username or "",
            "api_token": secret_value(settings.api_token),
        }
    else:
        credentials = {"pat": secret_value(settings.pat)}
    config = {"auth": {"confluence": {settings.base_url: credentials}}}

    with tempfile.TemporaryDirectory(prefix="docvendor-cme-") as tmp:
        path = Path(tmp) / "app_data.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        yield path


def _run_cme(
    command: Sequence[str],
    env: Mapping[str, str],
    *,
    timeout_seconds: float,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run cme with UTF-8 output. OSError and TimeoutExpired are left to the caller."""
    return subprocess.run(  # noqa: S603 - fixed executable, no shell
        command,
        # cme prints characters that a Windows console encoding cannot represent, and then exits 1.
        # PYTHONIOENCODING is set too, because a user value would override UTF-8 mode.
        env={**env, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",  # undecodable output must not abort the whole run
        timeout=timeout_seconds,
        check=False,
    )


def _tail(text: str) -> str:
    return text.strip()[-_OUTPUT_TAIL_CHARS:]


def _cause(completed: subprocess.CompletedProcess[str]) -> str:
    """Return the text below the last box on stdout, which cme breaks into short lines.

    After an error, the box is a traceback, and the cause is below it. The box has another corner
    on Windows.
    """
    return _tail(" ".join(re.split("[╯┘]", completed.stdout)[-1].split()))


def _error_text(completed: subprocess.CompletedProcess[str]) -> str:
    """Return the cause and the error of cme.

    For each failed connection, cme writes "credentials are missing or invalid" on stderr.
    """
    return "; ".join(text for text in (_cause(completed), _tail(completed.stderr)) if text)


def _failure(completed: subprocess.CompletedProcess[str], what: str) -> ExportError:
    """Return the error for a page that cme did not save, with the cause and what to do."""
    error_text = _error_text(completed)
    if "SSLCertVerificationError" in error_text:
        own_variable = _CA_BUNDLE_VARIABLE if os.environ.get(_CA_BUNDLE_VARIABLE) else None
        message = untrusted_certificate_message(error_text, own_variable=own_variable)
        return ExportError(f"cannot run cme: {message}")
    # cme can continue after an HTTP error, so only the last one counts, and the cause can differ.
    http_errors = _HTTP_ERROR_RE.findall(completed.stderr)
    if http_errors and http_errors[-1].startswith("HTTP 410 "):
        advice = (
            f"cme {version('confluence-markdown-exporter')} uses an address that Confluence "
            f"removed ({http_errors[-1]}); a newer cme can work without it: "
            "run 'uv tool upgrade docvendor'"
        )
        return ExportError("; ".join(text for text in (advice, _cause(completed)) if text))
    return ExportError(f"{what}: {error_text or 'it gave no reason, --verbose shows its output'}")


class _LockAttachment(BaseModel):
    path: str


class _LockPage(BaseModel):
    version: int | None = None
    attachments: dict[str, _LockAttachment] = Field(default_factory=dict)


class _LockSpace(BaseModel):
    pages: dict[str, _LockPage] = Field(default_factory=dict)


class _LockOrg(BaseModel):
    spaces: dict[str, _LockSpace] = Field(default_factory=dict)


class _CmeLock(BaseModel):
    """The part of cme's lockfile we read: each page, and every attachment cme tried to download."""

    orgs: dict[str, _LockOrg] = Field(default_factory=dict)

    @classmethod
    def read(cls, staging_dir: Path) -> Self:
        """Raise OSError or ValidationError without a readable lockfile."""
        return cls.model_validate_json((staging_dir / _CME_LOCKFILE_NAME).read_bytes())

    def pages(self) -> Iterator[tuple[str, _LockPage]]:
        for org in self.orgs.values():
            for space in org.spaces.values():
                yield from space.pages.items()

    def attachment_paths(self) -> set[str]:
        return {item.path for _, page in self.pages() for item in page.attachments.values()}


def check_page_version(staging_dir: Path, page_id: str, revision: str) -> None:
    """Raise ExportError when cme read an older page than `revision`.

    Just after an edit, Confluence can still give the old page. docvendor would record it as the
    new one, and no later run would correct the text. A page without a version is not compared.
    """
    try:
        pages = dict(_CmeLock.read(staging_dir).pages())
    except OSError, ValidationError:
        return
    page = pages.get(page_id)
    if page is not None and page.version is not None and page.version < int(revision):
        raise ExportError(
            f"cme read version {page.version} of the page, but version {revision} exists; "
            "the page is retried on the next run"
        )


def _missing_attachments(staging_dir: Path, assets_prefix: PurePosixPath) -> list[str]:
    """Return the attachments that cme tried to download but did not save.

    cme logs a failed download as a warning and still links the file. Its lockfile lists every
    attachment it attempted, so a listed file that is missing failed to download.
    """
    try:
        lock = _CmeLock.read(staging_dir)
    except (OSError, ValidationError) as exc:  # e.g. a future cme format
        logger.warning(
            "Cannot check if all attachments in %s were saved, because the lockfile of cme is "
            "not readable (%s)",
            assets_prefix,
            type(exc).__name__,
        )
        return []
    prefix = f"{assets_prefix.as_posix().rstrip('/')}/"
    paths = {posixpath.normpath(raw.replace("\\", "/")) for raw in lock.attachment_paths()}
    return sorted(p for p in paths if p.startswith(prefix) and not is_file(staging_dir / p))


def _check_attachments_downloaded(staging_dir: Path, assets_prefix: PurePosixPath) -> None:
    """Raise ExportError when cme tried to download an attachment but did not save it."""
    if missing := _missing_attachments(staging_dir, assets_prefix):
        shown = ", ".join(missing[:5]) + (
            f" (+{len(missing) - 5} more)" if len(missing) > 5 else ""
        )
        raise ExportError(
            f"cme could not download {len(missing)} attachment(s): {shown}. "
            "The page is retried on the next run (--verbose shows cme's log); if an "
            "attachment is no longer available upstream, fix the page or set "
            "defaults.attachments_export: disabled"
        )


def _strip_disabled_attachment_links(text: str, assets_prefix: PurePosixPath) -> str:
    """Replace dead local attachment links/images when attachments export is disabled."""
    prefix = f"{assets_prefix.as_posix().rstrip('/')}/"
    lines = text.splitlines(keepends=True)
    body_start = frontmatter_end_index(lines)
    out: list[str] = list(lines[:body_start])

    def _replace(match: re.Match[str]) -> str:
        bang, label, raw_inner = match.groups()
        target_match = LINK_TARGET_TITLE_RE.match(raw_inner.strip())
        if target_match is None:
            return match.group(0)
        target = target_match.group("target").removeprefix("./")
        if not target.startswith(prefix):
            return match.group(0)
        kind = "Image" if bang == "!" else "Attachment"
        label_clean = label.strip()
        return f"[{kind} omitted: {label_clean}]" if label_clean else f"[{kind} omitted]"

    for kind, line in iter_markdown_lines(lines[body_start:]):
        is_text = kind is LineKind.TEXT
        out.append(sub_links(MARKDOWN_LINK_OR_IMAGE_RE, _replace, line) if is_text else line)
    return "".join(out)


class CmeExporter:
    """Exports one page with `cme pages <url>` using a predictable output layout."""

    def __init__(
        self,
        command: Sequence[str],
        config_path: Path,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        attachments_export: AttachmentsExportMode = AttachmentsExportMode.REFERENCED,
        fail_on_missing_attachments: bool = True,
    ) -> None:
        self._command = list(command)
        self._config_path = config_path
        self._timeout_seconds = timeout_seconds
        self._attachments_export = attachments_export
        self._fail_on_missing_attachments = fail_on_missing_attachments

    def export(
        self, url: str, page_id: str, staging_dir: Path, assets_prefix: PurePosixPath
    ) -> StagedDocument:
        page_template = f"{page_id}.md"
        attachment_template = (
            f"{assets_prefix.as_posix()}/{{attachment_file_id}}{{attachment_extension}}"
        )
        env = {
            **scrubbed_child_env(),
            "CME_CONFIG_PATH": str(self._config_path),
            "CME_EXPORT__OUTPUT_PATH": str(staging_dir),
            "CME_EXPORT__PAGE_PATH": page_template,
            "CME_EXPORT__PAGE_PATH_IF_PARENT": page_template,
            "CME_EXPORT__PAGE_HREF": "relative",
            "CME_EXPORT__PAGE_HREF_RELATIVE_ONLY_IF_ANCESTOR_OF": "0",
            "CME_EXPORT__ATTACHMENT_PATH": attachment_template,
            "CME_EXPORT__ATTACHMENT_PATH_IF_PARENT": attachment_template,
            "CME_EXPORT__ATTACHMENT_HREF": "relative",
            "CME_EXPORT__SKIP_UNCHANGED": "false",
            "CME_EXPORT__CLEANUP_STALE": "false",
            "CME_EXPORT__LOCKFILE_NAME": _CME_LOCKFILE_NAME,
            "CME_EXPORT__ENABLE_JIRA_ENRICHMENT": "false",
            "CME_EXPORT__EMBED_IMAGES": "false",
            "CME_EXPORT__ATTACHMENTS_EXPORT": self._attachments_export.value,
        }
        for key, value in _AGENT_EXPORT_DEFAULTS.items():
            env.setdefault(key, value)
        if ca_file := ssl_cert_file():
            env.setdefault(_CA_BUNDLE_VARIABLE, ca_file)
        command = [*self._command, "pages", url]
        logger.debug("Running: %s", " ".join(command))
        try:
            completed = _run_cme(
                command, env, cwd=staging_dir, timeout_seconds=self._timeout_seconds
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ExportError(f"cannot run cme: {exc}") from exc

        if completed.stdout:
            logger.debug("cme stdout:\n%s", completed.stdout)
        if completed.stderr:
            logger.debug("cme stderr:\n%s", completed.stderr)
        markdown_file = staging_dir / page_template
        if completed.returncode != 0 and not (
            # cme 5.10 and later exits 1 for a missing attachment, after it saved the page.
            markdown_file.is_file() and _missing_attachments(staging_dir, assets_prefix)
        ):
            raise _failure(completed, f"cme exited with code {completed.returncode}")
        if not markdown_file.is_file():
            raise _failure(completed, f"cme finished but did not create {page_template}")
        assets_dir = staging_dir / assets_prefix
        if (
            self._fail_on_missing_attachments
            and self._attachments_export is AttachmentsExportMode.REFERENCED
        ):
            _check_attachments_downloaded(staging_dir, assets_prefix)
        if self._attachments_export is AttachmentsExportMode.DISABLED and not assets_dir.is_dir():
            markdown = read_utf8(markdown_file)
            write_utf8(markdown_file, _strip_disabled_attachment_links(markdown, assets_prefix))
        return StagedDocument(
            markdown_file=markdown_file,
            assets_dir=assets_dir if assets_dir.is_dir() else None,
        )
