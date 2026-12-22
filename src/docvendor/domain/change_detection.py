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


def decide(
    *,
    remote: RemoteDocument,
    record: SyncRecord | None,
    destination: PurePosixPath,
    destination_exists: bool,
    force: bool,
    local_sha256: str | None = None,
) -> Decision:
    """Return EXPORT, DRIFT, or SKIP. Rules are checked in this exact order."""
    if force:
        return Decision(Action.EXPORT, "forced (--force)")
    if record is None:
        return Decision(Action.EXPORT, "not synced before")
    if record.destination != destination:
        return Decision(Action.EXPORT, f"destination changed (was {record.destination})")
    if not destination_exists:
        return Decision(Action.EXPORT, "local file missing")

    local_drifted = (
        record.content_sha256 is not None
        and local_sha256 is not None
        and local_sha256 != record.content_sha256
    )
    if reason := source_change(remote, record):
        if local_drifted:
            reason += "; local edits will be overwritten"
        return Decision(Action.EXPORT, reason, local_drifted=local_drifted)
    return (
        Decision(
            Action.DRIFT,
            "local file modified since last sync "
            "(inspect with 'git diff'; use --force to overwrite)",
            local_drifted=True,
        )
        if local_drifted
        else Decision(Action.SKIP, "unchanged")
    )
