"""Append-only storage for the shared workspace execution slot (migration 0107).

Writes run inside a caller-held fenced transaction. Migration 0107's guards re-prove, for
every writer, that the acquirer is the current guard, that no other slot is occupied, the
summary lineage, the token behind every execution exit, and each release's evidence:
0095's reconciled exposure for Chat, a terminal Run whose every entered local execution
proved its exit for summary.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "WORKLOAD_CHAT_B2",
    "WORKLOAD_SUMMARY",
    "SlotRelease",
    "WorkspaceExecutionSlot",
    "append_entry",
    "append_exit",
    "append_release",
    "append_slot",
    "read_active_slot",
    "read_release",
    "read_slot",
    "unexited_entries",
]

WORKLOAD_CHAT_B2: Final = "chat_b2"
WORKLOAD_SUMMARY: Final = "workspace_activity_summary"

_SLOT_COLUMNS: Final = (
    "workspace_id, run_id, workload_kind, policy_digest, acquired_at_us, "
    "acquired_by_service_instance_id, acquired_under_generation, "
    "acquired_by_run_step_id, acquired_by_attempt_id, schema_version"
)
_RELEASE_COLUMNS: Final = (
    "workspace_id, run_id, release_reason, released_at_us, "
    "released_by_service_instance_id, released_under_generation, schema_version"
)


@dataclass(frozen=True, slots=True)
class WorkspaceExecutionSlot:
    workspace_id: str
    run_id: str
    workload_kind: str
    policy_digest: str
    acquired_at_us: int
    #: `None` only for a 0095 window backfilled by migration 0107: acquirer unknown.
    acquired_by_service_instance_id: str | None
    acquired_under_generation: int | None
    acquired_by_run_step_id: str | None = None
    acquired_by_attempt_id: str | None = None
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class SlotRelease:
    workspace_id: str
    run_id: str
    release_reason: str
    released_at_us: int
    released_by_service_instance_id: str
    released_under_generation: int
    schema_version: int = 1


def read_slot(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> WorkspaceExecutionSlot | None:
    row = connection.execute(
        f"SELECT {_SLOT_COLUMNS} FROM omnivia_workspace_execution_slots "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return None if row is None else WorkspaceExecutionSlot(*row)


def read_release(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> SlotRelease | None:
    row = connection.execute(
        f"SELECT {_RELEASE_COLUMNS} FROM omnivia_workspace_execution_slot_releases "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return None if row is None else SlotRelease(*row)


def read_active_slot(
    connection: sqlite3.Connection, *, workspace_id: str
) -> WorkspaceExecutionSlot | None:
    rows = connection.execute(
        f"SELECT {', '.join('s.' + c.strip() for c in _SLOT_COLUMNS.split(','))} "
        "FROM omnivia_workspace_execution_slots AS s "
        "WHERE s.workspace_id = ? AND NOT EXISTS ("
        "SELECT 1 FROM omnivia_workspace_execution_slot_releases AS r "
        "WHERE r.workspace_id = s.workspace_id AND r.run_id = s.run_id)",
        (workspace_id,),
    ).fetchall()
    if len(rows) > 1:  # Migration 0107's insert guard makes this unrepresentable.
        raise StorageError("more than one unreleased workspace execution slot exists")
    return None if not rows else WorkspaceExecutionSlot(*rows[0])


def append_slot(connection: sqlite3.Connection, slot: WorkspaceExecutionSlot) -> None:
    connection.execute(
        f"INSERT INTO omnivia_workspace_execution_slots ({_SLOT_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            slot.workspace_id,
            slot.run_id,
            slot.workload_kind,
            slot.policy_digest,
            slot.acquired_at_us,
            slot.acquired_by_service_instance_id,
            slot.acquired_under_generation,
            slot.acquired_by_run_step_id,
            slot.acquired_by_attempt_id,
            slot.schema_version,
        ),
    )


def append_release(connection: sqlite3.Connection, release: SlotRelease) -> None:
    connection.execute(
        f"INSERT INTO omnivia_workspace_execution_slot_releases ({_RELEASE_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            release.workspace_id,
            release.run_id,
            release.release_reason,
            release.released_at_us,
            release.released_by_service_instance_id,
            release.released_under_generation,
            release.schema_version,
        ),
    )


def append_entry(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    exit_token_digest: str,
    run_id: str,
    attempt_id: str,
    service_instance_id: str,
    fencing_generation: int,
    entered_at_us: int,
) -> None:
    connection.execute(
        "INSERT INTO omnivia_workspace_execution_entries (workspace_id, exit_token_digest, "
        "run_id, attempt_id, service_instance_id, fencing_generation, entered_at_us, "
        "schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (
            workspace_id,
            exit_token_digest,
            run_id,
            attempt_id,
            service_instance_id,
            fencing_generation,
            entered_at_us,
        ),
    )


def append_exit(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    exit_token_digest: str,
    exit_token: str,
    exited_at_us: int,
) -> None:
    connection.execute(
        "INSERT INTO omnivia_workspace_execution_exits (workspace_id, exit_token_digest, "
        "exit_token, exited_at_us, schema_version) VALUES (?, ?, ?, ?, 1)",
        (workspace_id, exit_token_digest, exit_token, exited_at_us),
    )


def unexited_entries(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> int | None:
    """How many of the Run's entered executions have no exit; `None` if none entered."""
    row = connection.execute(
        "SELECT COUNT(*), SUM(NOT EXISTS (SELECT 1 FROM omnivia_workspace_execution_exits x "
        "WHERE x.workspace_id = e.workspace_id AND x.exit_token_digest = e.exit_token_digest)) "
        "FROM omnivia_workspace_execution_entries e WHERE e.workspace_id = ? AND e.run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return None if int(row[0]) == 0 else int(row[1])
