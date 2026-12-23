"""Unit tests for domain change-detection rules."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import PurePosixPath

import pytest

from docvendor.domain.change_detection import Action, decide
from docvendor.domain.models import (
    RemoteDocument,
    SourceKind,
    SyncRecord,
    is_safe_relative_id,
)

BASE_MODIFIED = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
DEST = PurePosixPath("docs/a.md")


def _remote(
    *,
    revision: str = "5",
    last_modified: datetime | None = BASE_MODIFIED,
) -> RemoteDocument:
    return RemoteDocument(
        document_id="1",
        title="T",
        revision=revision,
        last_modified=last_modified,
    )


def _record(
    *,
    destination: PurePosixPath = DEST,
    revision: str = "5",
    last_modified: datetime | None = BASE_MODIFIED,
) -> SyncRecord:
    return SyncRecord(
        source=SourceKind.CONFLUENCE,
        document_id="1",
        title="T",
        destination=destination,
        revision=revision,
        last_modified=last_modified,
        last_synced_at=BASE_MODIFIED,
    )


@pytest.mark.parametrize(
    ("remote", "record", "destination_exists", "force", "expected"),
    [
        (_remote(), _record(), True, True, (Action.EXPORT, "forced")),
        (_remote(), None, False, False, (Action.EXPORT, "not synced before")),
        (
            _remote(),
            _record(destination=PurePosixPath("docs/old.md")),
            True,
            False,
            (Action.EXPORT, "destination changed"),
        ),
        (_remote(), _record(), False, False, (Action.EXPORT, "local file missing")),
        (_remote(revision="6"), _record(), True, False, (Action.EXPORT, "5 -> 6")),
        (
            _remote(last_modified=BASE_MODIFIED + timedelta(minutes=1)),
            _record(),
            True,
            False,
            (Action.EXPORT, "changed at source"),
        ),
        (_remote(), _record(), True, False, (Action.SKIP, "unchanged")),
        (
            _remote(last_modified=BASE_MODIFIED.astimezone(timezone(timedelta(hours=1)))),
            _record(),
            True,
            False,
            (Action.SKIP, "unchanged"),
        ),
    ],
)
def test_decide(
    remote: RemoteDocument,
    record: SyncRecord | None,
    destination_exists: bool,
    force: bool,
    expected: tuple[Action, str],
) -> None:
    expected_action, reason_part = expected
    decision = decide(
        remote=remote,
        record=record,
        destination=DEST,
        destination_exists=destination_exists,
        force=force,
    )
    assert decision.action is expected_action
    assert reason_part in decision.reason


def test_decide_content_addressed_ignores_timestamp_cache_lag() -> None:
    remote_same_blob = RemoteDocument(
        document_id="proj/repo/docs/a.md",
        title="a.md",
        revision="abc123",
        last_modified=BASE_MODIFIED + timedelta(minutes=5),
        content_addressed=True,
    )
    record = _record(revision="abc123", last_modified=BASE_MODIFIED)
    assert (
        decide(
            remote=remote_same_blob,
            record=record,
            destination=DEST,
            destination_exists=True,
            force=False,
        ).action
        is Action.SKIP
    )

    remote_new_blob = RemoteDocument(
        document_id="proj/repo/docs/a.md",
        title="a.md",
        revision="def456",
        last_modified=BASE_MODIFIED,
        content_addressed=True,
    )
    assert (
        decide(
            remote=remote_new_blob,
            record=record,
            destination=DEST,
            destination_exists=True,
            force=False,
        ).action
        is Action.EXPORT
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("123456", True),
        ("proj/repo/docs/guide.md", True),
        ("proj/.github/README.md", True),
        ("", False),
        ("/abs/path", False),
        ("../escape", False),
        ("proj/../escape", False),
        (".", False),
        ("a//b", False),
        ("a\\b", False),
        ("bad\x00id", False),
    ],
)
def test_is_safe_relative_id(value: str, expected: bool) -> None:
    assert is_safe_relative_id(value) is expected


# Guards RULE-003 in docs/project-records/HARD_RULES.md.
def test_decide_local_drift_detection_and_overwrite_rules() -> None:
    record_with_sha = SyncRecord(
        source=SourceKind.CONFLUENCE,
        document_id="1",
        title="T",
        destination=DEST,
        revision="5",
        last_modified=BASE_MODIFIED,
        last_synced_at=BASE_MODIFIED,
        content_sha256="expected-sha",
        size_bytes=120,
    )

    # Local SHA mismatch with unchanged remote -> DRIFT
    drift = decide(
        remote=_remote(),
        record=record_with_sha,
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="modified-sha",
    )
    assert drift.action is Action.DRIFT
    assert drift.local_drifted is True
    assert "local file modified" in drift.reason
    assert "git diff" in drift.reason

    # Upstream revision also changed -> EXPORT with overwrite warning
    both_changed = decide(
        remote=_remote(revision="6"),
        record=record_with_sha,
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="modified-sha",
    )
    assert both_changed.action is Action.EXPORT
    assert both_changed.local_drifted is True
    assert "local edits will be overwritten" in both_changed.reason

    # Remote-only change has local_drifted == False
    remote_only = decide(
        remote=_remote(revision="6"),
        record=record_with_sha,
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="expected-sha",
    )
    assert remote_only.action is Action.EXPORT
    assert remote_only.local_drifted is False

    # Unchanged local & remote -> SKIP with local_drifted == False
    unchanged = decide(
        remote=_remote(),
        record=record_with_sha,
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="expected-sha",
    )
    assert unchanged.action is Action.SKIP
    assert unchanged.local_drifted is False

    # --force overrides drift -> EXPORT
    forced = decide(
        remote=_remote(),
        record=record_with_sha,
        destination=DEST,
        destination_exists=True,
        force=True,
        local_sha256="modified-sha",
    )
    assert forced.action is Action.EXPORT
    assert forced.local_drifted is False


SETTINGS = "attachments=referenced, provenance=off"
SYNCED = replace(_record(), content_sha256="md", assets_sha256="png", settings=SETTINGS)


@pytest.mark.parametrize(
    ("changes", "action", "reason"),
    [
        ({}, Action.SKIP, "unchanged"),
        ({"local_assets_sha256": None}, Action.EXPORT, "attachments missing"),
        ({"local_assets_sha256": "edited"}, Action.DRIFT, "attachments modified since last sync"),
        ({"settings": "new"}, Action.EXPORT, f"settings changed ({SETTINGS} -> new)"),
        # RULE-003: only the source may replace a local edit. A missing image or a setting may not.
        ({"local_sha256": "edited", "local_assets_sha256": None}, Action.DRIFT, "local file"),
        ({"local_sha256": "edited", "settings": "new"}, Action.DRIFT, "local file modified"),
        ({"local_assets_sha256": "edited", "settings": "new"}, Action.DRIFT, "attachments"),
    ],
)
def test_decide_compares_attachments_and_settings(
    changes: dict[str, str | None], action: Action, reason: str
) -> None:
    current = {"local_sha256": "md", "local_assets_sha256": "png", "settings": SETTINGS} | changes
    decision = decide(
        remote=_remote(),
        record=SYNCED,
        destination=DEST,
        destination_exists=True,
        force=False,
        **current,
    )
    assert decision.action is action
    assert reason in decision.reason
    assert decision.local_drifted is (action is Action.DRIFT)


def test_decide_warns_that_a_source_change_overwrites_edited_attachments() -> None:
    decision = decide(
        remote=_remote(revision="6"),
        record=SYNCED,
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="md",
        local_assets_sha256="edited",
        settings=SETTINGS,
    )
    assert decision.action is Action.EXPORT
    assert decision.local_drifted
    assert "local edits will be overwritten" in decision.reason


def test_decide_does_not_compare_what_an_older_record_does_not_have() -> None:
    decision = decide(
        remote=_remote(),
        record=_record(),
        destination=DEST,
        destination_exists=True,
        force=False,
        local_sha256="md",
        local_assets_sha256=None,
        settings=SETTINGS,
    )
    assert decision.action is Action.SKIP


# Guards RULE-003 in docs/project-records/HARD_RULES.md.
@pytest.mark.parametrize(
    ("old_destination", "destination_exists", "revision", "expected"),
    [
        ("docs/old.md", False, "5", Action.DRIFT),
        ("docs/old.md", False, "6", Action.EXPORT),
        ("docs/a.md", False, "5", Action.DRIFT),
        # Another folder has other attachments, for example what an earlier move left there.
        ("old/a.md", False, "5", Action.EXPORT),
    ],
)
def test_edited_attachments_stay_when_only_the_markdown_file_moved_or_is_gone(
    old_destination: str, destination_exists: bool, revision: str, expected: Action
) -> None:
    record = replace(_record(destination=PurePosixPath(old_destination)), assets_sha256="saved")
    decision = decide(
        remote=_remote(revision=revision),
        record=record,
        destination=DEST,
        destination_exists=destination_exists,
        force=False,
        local_assets_sha256="edited",
    )
    assert decision.action is expected
    assert decision.local_drifted is (old_destination != "old/a.md")
