"""Command-line interface (presentation layer)."""

import io
import json
import logging
import os
import re
import signal
import sys
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from enum import StrEnum
from importlib.metadata import version
from pathlib import Path
from types import FrameType
from typing import Annotated, Literal

import typer

from docvendor.adapters.manifest_yaml import write_starter_manifest
from docvendor.adapters.sources.local.browser import sign_out
from docvendor.application import progress
from docvendor.bootstrap import (
    FetchOptions,
    FetchReport,
    PingReport,
    RunOptions,
    StatusOptions,
    StatusReport,
    default_fetch_folder,
    run_doctor,
    run_fetch,
    run_ping,
    run_status,
    run_sync,
)
from docvendor.domain.errors import ConfigurationError
from docvendor.domain.models import (
    ConnectionStatus,
    DoctorReport,
    DocumentResult,
    Finding,
    FindingKind,
    OriginStatus,
    SourceKind,
    SyncReport,
    SyncStatus,
)

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_CONFIG_ERROR = 2
EXIT_DRIFT_OR_CHANGES = 3
EXIT_INTERRUPTED = 130
DEFAULT_SOURCES = Path("sources.yaml")
_MIN_STATUS_WIDTH = 8
# Line breaks, terminal escape codes, and characters that change the direction of the text.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+")

_SHEETS_SHOWN = 10  # in a question

_STATUS_COLORS: dict[str, str] = {
    SyncStatus.CREATED.value: typer.colors.GREEN,
    SyncStatus.UPDATED.value: typer.colors.CYAN,
    SyncStatus.SKIPPED.value: typer.colors.BRIGHT_BLACK,
    SyncStatus.DRIFTED.value: typer.colors.YELLOW,
    SyncStatus.FAILED.value: typer.colors.RED,
    OriginStatus.UNCHANGED.value: typer.colors.GREEN,
    OriginStatus.CHANGED.value: typer.colors.YELLOW,
    OriginStatus.INACTIVE.value: typer.colors.YELLOW,
    OriginStatus.NOT_FOUND.value: typer.colors.YELLOW,
    OriginStatus.NOT_CHECKED.value: typer.colors.BRIGHT_BLACK,
    ConnectionStatus.OK.value: typer.colors.GREEN,
    ConnectionStatus.NOT_SET.value: typer.colors.BRIGHT_BLACK,
    "FAIL": typer.colors.RED,
}


class OutputFormat(StrEnum):
    """Supported CLI summary output formats."""

    TABLE = "table"
    JSON = "json"
    MARKDOWN = "markdown"


_SystemCaOption = Annotated[
    bool,
    typer.Option(
        "--use-system-ca",
        help=(
            "Trust the certificates of the computer. This is the default. The option does the same "
            "as DOCVENDOR_USE_SYSTEM_CA=true."
        ),
    ),
]
_VerboseOption = Annotated[
    bool, typer.Option("--verbose", help="Show debug messages, also of the source adapters.")
]
_QuietOption = Annotated[
    bool, typer.Option("--quiet", "-q", help="Show only the result, warnings and errors.")
]
_FormatOption = Annotated[
    OutputFormat, typer.Option("--format", help="Summary output format: table, json, or markdown.")
]
_APP_HELP = (
    "Sync documentation from Confluence, Azure DevOps Repos, and local Markdown files "
    "to AI-ready local Markdown files."
)

logger = logging.getLogger("docvendor")
app = typer.Typer(
    add_completion=False,
    help=_APP_HELP,
)


class _LogFormatter(logging.Formatter):
    """Shows a progress message as a plain sentence. Its title or address comes from outside."""

    def format(self, record: logging.LogRecord) -> str:
        if record.name == progress.logger.name:
            return _one_line(record.getMessage())
        return super().format(record)


def configure_logging(
    *,
    verbose: bool,
    quiet: bool = False,
    output_format: OutputFormat = OutputFormat.TABLE,
) -> None:
    if quiet and verbose:
        raise typer.BadParameter("use --quiet or --verbose, not both")
    handler = logging.StreamHandler()
    handler.setFormatter(_LogFormatter("%(levelname)s %(name)s: %(message)s"))
    level = logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # A program that reads the JSON can read the messages in the same stream.
    hides_progress = output_format is OutputFormat.JSON and not verbose
    progress.logger.setLevel(logging.WARNING if hides_progress else logging.NOTSET)
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def _finding_texts(findings: Sequence[Finding]) -> dict[str, list[str]]:
    """Return the findings under the keys that the JSON of a sync and of `fetch` share."""
    keys = {"check_by_hand": FindingKind.CHECK, "changed": FindingKind.CHANGED}
    return {
        key: [finding.text for finding in findings if finding.kind is kind]
        for key, kind in keys.items()
    }


def _format_json(report: SyncReport) -> str:
    payload = {
        "dry_run": report.dry_run,
        "elapsed_seconds": report.elapsed_seconds,
        "totals": {status.value.lower(): report.count(status) for status in SyncStatus},
        "stale_urls": list(report.stale_urls),
        "pruned": report.pruned,
        "deleted_files": [path.as_posix() for path in report.deleted_files],
        "index_error": report.index_error,
        "results": [
            {
                "status": result.status.value,
                "destination": result.destination.as_posix(),
                "url": result.url,
                "message": result.message,
                "elapsed_seconds": result.elapsed_seconds,
                **_finding_texts(result.findings),
            }
            for result in report.results
        ],
    }
    return json.dumps(payload, indent=2)


def _one_line(text: str) -> str:
    """Remove what could hide or fake a row in a terminal. Titles come from outside."""
    return _CONTROL_RE.sub(" ", text)


def _format_grid(
    title: str,
    column_header: str,
    rows: Sequence[tuple[str, str, str]],
    output_format: Literal[OutputFormat.TABLE, OutputFormat.MARKDOWN],
    *,
    color: bool = False,
) -> list[str]:
    rows = [(status, _one_line(col), _one_line(details)) for status, col, details in rows]
    if output_format is OutputFormat.MARKDOWN:
        lines = [f"### {title}", "", f"| Status | {column_header} | Details |", "|---|---|---|"]
        for status, col, details in rows:
            col_safe = col.replace("|", "\\|")
            det_safe = details.replace("|", "\\|")
            lines.append(f"| {status} | `{col_safe}` | {det_safe} |")
        return lines

    width = max([len(column_header), *(len(col) for _, col, _ in rows)])
    status_width = max([_MIN_STATUS_WIDTH, *(len(status) for status, _, _ in rows)])
    lines = [title, f"{'STATUS':<{status_width}}  {column_header.upper():<{width}}  DETAILS"]
    for status, col, details in rows:
        padded = f"{status:<{status_width}}"
        if color and (fg := _STATUS_COLORS.get(status)) is not None:
            padded = typer.style(padded, fg=fg)
        lines.append(f"{padded}  {col:<{width}}  {details}")
    return lines


def format_report(
    report: SyncReport,
    output_format: OutputFormat = OutputFormat.TABLE,
    *,
    color: bool = False,
) -> str:
    match output_format:
        case OutputFormat.JSON:
            return _format_json(report)
        case OutputFormat.TABLE | OutputFormat.MARKDOWN as grid_format:
            title = "Sync summary (dry run, nothing written)" if report.dry_run else "Sync summary"
            rows = [(r.status.value, r.destination.as_posix(), r.message) for r in report.results]
            lines = _format_grid(title, "Destination", rows, grid_format, color=color)
            totals = ", ".join(
                f"{status.value.lower()}={report.count(status)}" for status in SyncStatus
            )
            totals_line = f"Totals: {totals} ({report.elapsed_seconds:.2f}s)"
            if grid_format is OutputFormat.MARKDOWN:
                lines.extend(["", f"**Totals:** {totals} ({report.elapsed_seconds:.2f}s)"])
            else:
                lines.append(totals_line)
            # Markdown: a blank line keeps each note from joining the previous paragraph.
            gap = "\n" if grid_format is OutputFormat.MARKDOWN else ""
            if report.stale_urls:
                action = "removed" if report.pruned else "found (use --prune-metadata to remove)"
                lines.append(f"{gap}Stale metadata entries {action}: {len(report.stale_urls)}")
            if report.deleted_files:
                deleted = ", ".join(path.as_posix() for path in report.deleted_files)
                action = "Old files to delete" if report.dry_run else "Deleted old files"
                lines.append(f"{gap}{action}: {_one_line(deleted)}")
            if report.index_error is not None:
                lines.append(f"{gap}Index not updated: {report.index_error}")
            # The table output needs no list: the log above it names each point.
            points = [
                f"- `{result.destination}`: {_one_line(finding.text)}"
                for result in report.results
                for finding in result.findings
                if finding.kind is FindingKind.CHECK
            ]
            if points and grid_format is OutputFormat.MARKDOWN:
                lines.extend(["", "#### Check by hand", "", *points])
            return "\n".join(lines)


def format_doctor_report(
    report: DoctorReport,
    output_format: OutputFormat = OutputFormat.TABLE,
    *,
    color: bool = False,
) -> str:
    match output_format:
        case OutputFormat.JSON:
            return json.dumps(
                {
                    "ok": report.ok,
                    "checks": [
                        {"name": c.name, "ok": c.ok, "detail": c.detail} for c in report.checks
                    ],
                },
                indent=2,
            )
        case OutputFormat.TABLE | OutputFormat.MARKDOWN as grid_format:
            rows = [("OK" if c.ok else "FAIL", c.name, c.detail) for c in report.checks]
            return "\n".join(
                _format_grid("Pre-flight doctor report", "Check", rows, grid_format, color=color)
            )


def format_fetch_report(
    report: FetchReport,
    output_format: OutputFormat = OutputFormat.TABLE,
    *,
    color: bool = False,
) -> str:
    result = report.result
    match output_format:
        case OutputFormat.JSON:
            return json.dumps(
                {
                    "status": result.status.value,
                    "url": result.url,
                    "output_dir": report.output_dir.as_posix(),
                    "message": result.message,
                    **_finding_texts(result.findings),
                },
                indent=2,
            )
        case OutputFormat.TABLE | OutputFormat.MARKDOWN as grid_format:
            rows = [(result.status.value, report.output_dir.as_posix(), result.message)]
            return "\n".join(
                _format_grid("Fetch summary", "Folder", rows, grid_format, color=color)
            )


def format_status_report(
    report: StatusReport,
    output_format: OutputFormat = OutputFormat.TABLE,
    *,
    color: bool = False,
) -> str:
    match output_format:
        case OutputFormat.JSON:
            results = [
                {
                    "status": result.status.value,
                    "file": result.file.as_posix(),
                    "title": result.title,
                    "message": result.message,
                }
                for result in report.results
            ]
            return json.dumps({"results": results}, indent=2)
        case OutputFormat.TABLE | OutputFormat.MARKDOWN as grid_format:
            rows = [
                (
                    result.status.value,
                    result.file.as_posix(),
                    ": ".join(text for text in (result.title, result.message) if text),
                )
                for result in report.results
            ]
            return "\n".join(
                _format_grid("Status of the originals", "File", rows, grid_format, color=color)
            )


def format_ping_report(
    report: PingReport,
    output_format: OutputFormat = OutputFormat.TABLE,
    *,
    color: bool = False,
) -> str:
    match output_format:
        case OutputFormat.JSON:
            connections = [
                {
                    "status": result.status.value,
                    "connection": result.connection.value,
                    "message": result.message,
                }
                for result in report.results
            ]
            return json.dumps({"connections": connections}, indent=2)
        case OutputFormat.TABLE | OutputFormat.MARKDOWN as grid_format:
            rows = [
                (result.status.value, result.connection.value, result.message)
                for result in report.results
            ]
            return "\n".join(
                _format_grid("Connections", "Connection", rows, grid_format, color=color)
            )


def _use_color(output_format: OutputFormat) -> bool:
    return (
        sys.stdout.isatty()
        and not os.environ.get("NO_COLOR")
        and output_format is OutputFormat.TABLE
    )


@contextmanager
def _exit_codes(output_format: OutputFormat, *, interrupted: str) -> Generator[None]:
    """Turn user errors, Ctrl+C and SIGTERM into a message and an exit code."""

    def _handle_sigterm(_signum: int, _frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    def _emit_json_error(message: str, exit_code: int) -> None:
        if output_format is OutputFormat.JSON:
            typer.echo(
                json.dumps({"ok": False, "error": message, "exit_code": exit_code}, indent=2)
            )

    previous_sigterm = (
        signal.signal(signal.SIGTERM, _handle_sigterm)
        if threading.current_thread() is threading.main_thread()
        else None
    )
    try:
        yield
    except ConfigurationError as exc:
        logger.error("%s", exc)
        _emit_json_error(str(exc), EXIT_CONFIG_ERROR)
        raise typer.Exit(EXIT_CONFIG_ERROR) from exc
    except KeyboardInterrupt:
        logger.error(interrupted)
        _emit_json_error(interrupted, EXIT_INTERRUPTED)
        raise typer.Exit(EXIT_INTERRUPTED) from None
    finally:
        if previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)


def _refuse_options_before(ctx: typer.Context, subcommand: str) -> None:
    """Sync options do nothing for a subcommand, so ignoring them would hide a mistake."""
    for param in ctx.command.params:
        source = ctx.get_parameter_source(param.name) if param.name else None
        if source is not None and source.name != "DEFAULT":
            ctx.fail(f"{param.opts[0]} must come after '{subcommand}'")


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"docvendor {version('docvendor')}")
        raise typer.Exit(EXIT_OK)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    *,
    sources: Annotated[
        Path, typer.Option("--sources", help="Path to the input YAML manifest.")
    ] = DEFAULT_SOURCES,
    metadata: Annotated[
        Path | None,
        typer.Option(
            "--metadata",
            help="Path to the sync state file (defaults to metadata.yaml beside --sources).",
        ),
    ] = None,
    source: Annotated[
        SourceKind | None,
        typer.Option("--source", help="Sync only entries from this source kind."),
    ] = None,
    only: Annotated[
        list[str] | None,
        typer.Option("--only", help="Sync only destination paths matching this glob (repeatable)."),
    ] = None,
    concurrency: Annotated[
        int,
        typer.Option(
            "--concurrency", min=1, help="Max concurrent workers for metadata checks and exports."
        ),
    ] = 1,
    use_system_ca: _SystemCaOption = False,
    doctor: Annotated[
        bool,
        typer.Option(
            "--doctor",
            help=(
                "Validate manifest, collections, metadata, credentials, tooling, and "
                "local source files without syncing."
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report planned changes without writing files.")
    ] = False,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Dry-run CI gate; exit with code 3 if any doc changed or drifted locally.",
        ),
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Re-export every document, ignoring change detection.")
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help=(
                "With --check or --dry-run: compare the files with metadata.yaml only. "
                "Needs no network and no credentials."
            ),
        ),
    ] = False,
    prune_metadata: Annotated[
        bool, typer.Option("--prune-metadata", help="Remove metadata entries not in the manifest.")
    ] = False,
    prune_files: Annotated[
        bool,
        typer.Option(
            "--prune-files",
            help=(
                "Delete the files of documents that left the manifest or moved, with their "
                "metadata entries. Files that someone edited are kept."
            ),
        ),
    ] = False,
    output_format: _FormatOption = OutputFormat.TABLE,
    verbose: _VerboseOption = False,
    quiet: _QuietOption = False,
    show_version: Annotated[  # noqa: ARG001 - the callback uses it
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version and exit."
        ),
    ] = False,
) -> None:
    """Sync documentation sources listed in the manifest into local Markdown files."""
    # A title can have characters that the encoding of a Windows console or file does not have.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    if ctx.invoked_subcommand is not None:
        _refuse_options_before(ctx, ctx.invoked_subcommand)
        return
    configure_logging(verbose=verbose, quiet=quiet, output_format=output_format)

    def _progress(result: DocumentResult, idx: int, total: int) -> None:
        timing = f" ({result.elapsed_seconds:.2f}s)" if result.elapsed_seconds is not None else ""
        progress.show(
            f"[{idx}/{total}] {result.status.value} {result.destination.as_posix()}{timing}"
        )

    progress_cb = _progress if sys.stderr.isatty() else None
    options = RunOptions(
        sources_file=sources,
        metadata_file=metadata,
        dry_run=dry_run or check,
        force=force,
        prune_metadata=prune_metadata,
        prune_files=prune_files,
        offline=offline,
        source_filter=source,
        only_patterns=tuple(only or ()),
        concurrency=concurrency,
        use_system_ca=use_system_ca,
        on_document_done=progress_cb,
    )

    use_color = _use_color(output_format)
    interrupted = "Interrupted; documents completed so far were saved"
    with _exit_codes(output_format, interrupted=interrupted):
        if offline and (doctor or not options.dry_run):
            raise ConfigurationError("--offline works only with --check or --dry-run")
        if doctor:
            doctor_report = run_doctor(options)
            typer.echo(format_doctor_report(doctor_report, output_format, color=use_color))
            raise typer.Exit(EXIT_OK if doctor_report.ok else EXIT_CONFIG_ERROR)
        report = run_sync(options)
    typer.echo(format_report(report, output_format, color=use_color))
    if report.has_failures:
        raise typer.Exit(EXIT_FAILURES)
    if report.index_error is not None:
        raise typer.Exit(EXIT_CONFIG_ERROR)
    if check and report.has_drift_or_changes:
        raise typer.Exit(EXIT_DRIFT_OR_CHANGES)
    raise typer.Exit(EXIT_OK)


@app.command()
def init(
    *,
    sources: Annotated[
        Path, typer.Option("--sources", help="Path of the new manifest.")
    ] = DEFAULT_SOURCES,
) -> None:
    """Create a manifest to start from. Never replaces a file."""
    configure_logging(verbose=False)
    with _exit_codes(OutputFormat.TABLE, interrupted="Interrupted"):
        write_starter_manifest(sources)
    option = "" if sources == DEFAULT_SOURCES else f" --sources {sources}"
    typer.echo(
        f"Created {sources}. Next:\n"
        "  1. Replace the example address with the address of your page.\n"
        "  2. Set the credentials as environment variables, or in a .env file that Git ignores:\n"
        "       Confluence Cloud: CONFLUENCE_BASE_URL, CONFLUENCE_AUTH_TYPE=cloud,\n"
        "                         CONFLUENCE_USERNAME, CONFLUENCE_API_TOKEN\n"
        "       Confluence Data Center: CONFLUENCE_BASE_URL, CONFLUENCE_AUTH_TYPE=datacenter,\n"
        "                               CONFLUENCE_PAT\n"
        "       Azure DevOps: run 'az login', or set AZURE_DEVOPS_PAT\n"
        "  3. docvendor ping         (tries the sign-in; Azure DevOps needs AZURE_DEVOPS_ORG_URL)\n"
        f"  4. docvendor{option} --doctor     (checks the settings)\n"
        f"  5. docvendor{option} --dry-run    (shows what it would write)\n"
        f"  6. docvendor{option}              (copies the documents)"
    )


@app.command()
def ping(
    *,
    use_system_ca: _SystemCaOption = False,
    output_format: _FormatOption = OutputFormat.TABLE,
    verbose: _VerboseOption = False,
    quiet: _QuietOption = False,
) -> None:
    """Try the connections to Confluence and Azure DevOps. Reads no document, writes nothing."""
    configure_logging(verbose=verbose, quiet=quiet, output_format=output_format)
    with _exit_codes(output_format, interrupted="Interrupted"):
        report = run_ping(use_system_ca=use_system_ca)
    typer.echo(format_ping_report(report, output_format, color=_use_color(output_format)))
    raise typer.Exit(EXIT_FAILURES if report.has_failures else EXIT_OK)


def _can_ask() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _confirm(question: str, *, default: bool | None) -> bool:
    try:
        return typer.confirm(question, default=default, err=True)
    except typer.Abort:  # Ctrl+C, or the end of the input
        raise KeyboardInterrupt from None


def _ask_for_default_folder(target: str, source_url: str | None) -> Path:
    """Suggest a folder for the result. An AI agent or a pipeline cannot answer a question."""
    folder = default_fetch_folder(target, source_url)
    if not _can_ask():
        raise ConfigurationError(f'Name a folder for the result, for example: --out "{folder}"')
    question = f"No --out folder is given. docvendor will use this folder:\n{folder}\nDo you agree?"
    if not _confirm(question, default=True):
        raise ConfigurationError("Nothing was fetched. Name a folder for the result with --out")
    return folder


def _ask_to_include(hidden_sheets: Sequence[str]) -> bool:
    """Enter alone is no answer: a wrong yes can publish private data, a wrong no loses content."""
    names = ", ".join(f'"{_one_line(name)}"' for name in hidden_sheets[:_SHEETS_SHOWN])
    if more := len(hidden_sheets[_SHEETS_SHOWN:]):
        names += f" and {more} more"
    question = f"The file has hidden sheets: {names}\nInclude them in the Markdown file?"
    return _confirm(question, default=None)


@app.command()
def fetch(
    target: Annotated[
        str,
        typer.Argument(
            help="URL of one document, also in SharePoint, or the path of a downloaded file."
        ),
    ],
    *,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out", help="Folder for the result. Without it, docvendor suggests one and asks."
        ),
    ] = None,
    source_url: Annotated[
        str | None,
        typer.Option("--source-url", help="Address of the original of a downloaded file."),
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Replace an earlier result in the folder.")
    ] = False,
    skip_hidden_sheets: Annotated[
        bool,
        typer.Option(
            "--skip-hidden-sheets",
            help="Leave out the hidden sheets of an Excel file. Without it, docvendor asks.",
        ),
    ] = False,
    use_system_ca: _SystemCaOption = False,
    output_format: _FormatOption = OutputFormat.TABLE,
    verbose: _VerboseOption = False,
    quiet: _QuietOption = False,
) -> None:
    """Fetch one document into a folder, with its origin and a list of what to check."""
    configure_logging(verbose=verbose, quiet=quiet, output_format=output_format)
    with _exit_codes(output_format, interrupted="Interrupted; run the same command again"):
        options = FetchOptions(
            target,
            out or _ask_for_default_folder(target, source_url),
            source_url=source_url,
            force=force,
            use_system_ca=use_system_ca,
            skip_hidden_sheets=skip_hidden_sheets,
        )
        can_ask = _can_ask()
        report = run_fetch(
            options,
            ask_to_include=_ask_to_include if can_ask else None,
            open_window=can_ask,
        )
    typer.echo(format_fetch_report(report, output_format, color=_use_color(output_format)))
    raise typer.Exit(EXIT_FAILURES if report.result.status is SyncStatus.FAILED else EXIT_OK)


@app.command("sign-out")
def sign_out_command(*, verbose: _VerboseOption = False, quiet: _QuietOption = False) -> None:
    """Delete the browser profile with your SharePoint sign-in that `fetch` made."""
    configure_logging(verbose=verbose, quiet=quiet)
    with _exit_codes(OutputFormat.TABLE, interrupted="Interrupted; run the same command again"):
        folder = sign_out()
    typer.echo(f"Deleted {folder}" if folder else "docvendor keeps no browser sign-in")


@app.command()
def status(
    paths: Annotated[
        list[Path],
        typer.Argument(help="Files with the origin (provenance.json), or folders with them."),
    ],
    *,
    files: Annotated[
        Path | None,
        typer.Option(
            "--files",
            help="Folder with new downloads, to check documents that came from a downloaded file.",
        ),
    ] = None,
    use_system_ca: _SystemCaOption = False,
    output_format: _FormatOption = OutputFormat.TABLE,
    verbose: _VerboseOption = False,
    quiet: _QuietOption = False,
) -> None:
    """Check if the originals of fetched documents changed or are gone. Writes nothing."""
    configure_logging(verbose=verbose, quiet=quiet, output_format=output_format)
    with _exit_codes(output_format, interrupted="Interrupted; run the same command again"):
        report = run_status(StatusOptions(tuple(paths), files, use_system_ca))
    typer.echo(format_status_report(report, output_format, color=_use_color(output_format)))
    if report.has_failures:
        raise typer.Exit(EXIT_FAILURES)
    raise typer.Exit(EXIT_DRIFT_OR_CHANGES if report.has_changes else EXIT_OK)
