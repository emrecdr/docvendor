"""Pure change-detection rule: should a document be exported or skipped?"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from docvendor.domain.models import RemoteDocument, SyncRecord


class Action(StrEnum):
    SKIP = "skip"
    EXPORT = "export"
    DRIFT = "drift"


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    reason: str
    local_drifted: bool = False


def source_change(remote: RemoteDocument, record: SyncRecord) -> str | None:
    """Return how the source differs from `record`, or None. It ignores the local file."""
    if record.revision == remote.revision and (
        remote.content_addressed or record.last_modified == remote.last_modified
    ):
        return None
    return f"changed at source (revision {record.revision} -> {remote.revision})"


def _local_edit(
    record: SyncRecord,
    destination: PurePosixPath,
    local_sha256: str | None,
    local_assets_sha256: str | None,
) -> str | None:
    """Return what a person edited since the last sync, or None.

    Only what `record` describes can be edited: a moved document has another file, and it has the
    same attachments only when it stays in its folder.
    """
    if (
        record.destination == destination
        and record.content_sha256 is not None
        and local_sha256 not in {None, record.content_sha256}
    ):
        return "local file"
    if (
        record.destination.parent == destination.parent
        and record.assets_sha256 is not None
        and local_assets_sha256 not in {None, record.assets_sha256}
    ):
        return "attachments"
    return None


def decide(
    *,
    remote: RemoteDocument,
    record: SyncRecord | None,
    destination: PurePosixPath,
    destination_exists: bool,
    force: bool,
    local_sha256: str | None = None,
    local_assets_sha256: str | None = None,
    settings: str | None = None,
) -> Decision:
    """Return EXPORT, DRIFT, or SKIP. Rules are checked in this exact order.

    `local_assets_sha256` is None when the attachments are gone. A value that `record` does not
    have is not compared: older versions of docvendor did not save it.
    """
    if force:
        return Decision(Action.EXPORT, "forced (--force)")
    if record is None:
        return Decision(Action.EXPORT, "not synced before")
    edited = _local_edit(record, destination, local_sha256, local_assets_sha256)
    changed = source_change(remote, record)
    # RULE-003: this comes before every reason to export that is not a change at the source.
    if edited and changed is None:
        return Decision(
            Action.DRIFT,
            f"{edited} modified since last sync "
            "(inspect with 'git diff'; use --force to overwrite)",
            local_drifted=True,
        )
    if record.destination != destination:
        reason = f"destination changed (was {record.destination})"
    elif not destination_exists:
        reason = "local file missing"
    elif changed is not None:
        reason = changed
    elif record.assets_sha256 is not None and local_assets_sha256 is None:
        reason = "attachments missing"
    elif record.settings not in {None, settings}:
        reason = f"settings changed ({record.settings} -> {settings})"
    else:
        return Decision(Action.SKIP, "unchanged")
    if edited:
        reason += "; local edits will be overwritten"
    return Decision(Action.EXPORT, reason, local_drifted=edited is not None)
