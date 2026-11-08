"""Append-only storage for B2 Run-dispatch reservations (migration 0095)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "B2RunDispatchConflict",
    "RunDispatchAttempt",
    "RunDispatchSlotRelease",
    "RunDispatchWindow",
    "RunDispatchWriter",
    "count_run_dispatch_attempts",
    "read_active_dispatch_window",
    "read_run_dispatch_attempt",
    "read_run_dispatch_slot_release",
    "read_run_dispatch_window",
    "transaction_local_writer",
]


class B2RunDispatchConflict(StorageError):
    """An immutable B2 dispatch identity was replayed with different fields."""


@dataclass(frozen=True, slots=True)
class RunDispatchWindow:
    workspace_id: str
    workflow_run_id: str
    generation_job_id: str
    policy_digest: str
    first_dispatch_at_us: int
    deadline_at_us: int
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class RunDispatchAttempt:
    workspace_id: str
    workflow_run_id: str
    generation_job_id: str
    generation_attempt_id: str
    dispatch_ordinal: int
    reserved_at_us: int
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class RunDispatchSlotRelease:
    workspace_id: str
    workflow_run_id: str
    release_reason: str
    released_at_us: int
    schema_version: int = 1


def read_run_dispatch_window(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> RunDispatchWindow | None:
    row = connection.execute(
        "SELECT workspace_id, workflow_run_id, generation_job_id, policy_digest, "
        "first_dispatch_at_us, deadline_at_us, schema_version "
        "FROM omnivia_b2_run_dispatch_windows "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return None if row is None else RunDispatchWindow(*row)


def read_active_dispatch_window(
    connection: sqlite3.Connection, *, workspace_id: str
) -> RunDispatchWindow | None:
    rows = connection.execute(
        "SELECT active.workspace_id, active.workflow_run_id, active.generation_job_id, "
        "active.policy_digest, active.first_dispatch_at_us, active.deadline_at_us, "
        "active.schema_version FROM omnivia_b2_run_dispatch_windows AS active "
        "LEFT JOIN omnivia_b2_run_dispatch_slot_releases AS released "
        "ON released.workspace_id = active.workspace_id "
        "AND released.workflow_run_id = active.workflow_run_id "
        "WHERE active.workspace_id = ? AND released.workflow_run_id IS NULL",
        (workspace_id,),
    ).fetchall()
    if len(rows) > 1:  # The insert trigger makes this unrepresentable for service writes.
        raise StorageError("more than one unreleased B2 workspace execution slot exists")
    return None if not rows else RunDispatchWindow(*rows[0])


def read_run_dispatch_attempt(
    connection: sqlite3.Connection, *, workspace_id: str, generation_attempt_id: str
) -> RunDispatchAttempt | None:
    row = connection.execute(
        "SELECT workspace_id, workflow_run_id, generation_job_id, generation_attempt_id, "
        "dispatch_ordinal, reserved_at_us, schema_version "
        "FROM omnivia_b2_run_dispatch_attempts "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (workspace_id, generation_attempt_id),
    ).fetchone()
    return None if row is None else RunDispatchAttempt(*row)


def read_run_dispatch_slot_release(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> RunDispatchSlotRelease | None:
    row = connection.execute(
        "SELECT workspace_id, workflow_run_id, release_reason, released_at_us, "
        "schema_version FROM omnivia_b2_run_dispatch_slot_releases "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return None if row is None else RunDispatchSlotRelease(*row)


def count_run_dispatch_attempts(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> int:
    row = connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return int(row[0])


@dataclass(frozen=True, slots=True)
class RunDispatchWriter:
    """Writes inside a caller-held fenced transaction."""

    connection: sqlite3.Connection
    workspace_id: str

    def append_window(self, window: RunDispatchWindow) -> RunDispatchWindow:
        if window.workspace_id != self.workspace_id:
            raise StorageError("a B2 dispatch window cannot cross its writer workspace")
        existing = read_run_dispatch_window(
            self.connection,
            workspace_id=self.workspace_id,
            workflow_run_id=window.workflow_run_id,
        )
        if existing is not None:
            if existing != window:
                raise B2RunDispatchConflict(
                    f"Workflow Run {window.workflow_run_id!r} already has a different "
                    "B2 dispatch window"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_run_dispatch_windows "
            "(workspace_id, workflow_run_id, generation_job_id, policy_digest, "
            "first_dispatch_at_us, deadline_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                window.workspace_id,
                window.workflow_run_id,
                window.generation_job_id,
                window.policy_digest,
                window.first_dispatch_at_us,
                window.deadline_at_us,
                window.schema_version,
            ),
        )
        return window

    def append_attempt(self, attempt: RunDispatchAttempt) -> RunDispatchAttempt:
        if attempt.workspace_id != self.workspace_id:
            raise StorageError("a B2 dispatch attempt cannot cross its writer workspace")
        existing = read_run_dispatch_attempt(
            self.connection,
            workspace_id=self.workspace_id,
            generation_attempt_id=attempt.generation_attempt_id,
        )
        if existing is not None:
            if existing != attempt:
                raise B2RunDispatchConflict(
                    f"generation attempt {attempt.generation_attempt_id!r} already has a "
                    "different B2 dispatch reservation"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_run_dispatch_attempts "
            "(workspace_id, workflow_run_id, generation_job_id, generation_attempt_id, "
            "dispatch_ordinal, reserved_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                attempt.workspace_id,
                attempt.workflow_run_id,
                attempt.generation_job_id,
                attempt.generation_attempt_id,
                attempt.dispatch_ordinal,
                attempt.reserved_at_us,
                attempt.schema_version,
            ),
        )
        return attempt

    def append_slot_release(
        self, release: RunDispatchSlotRelease
    ) -> RunDispatchSlotRelease:
        if release.workspace_id != self.workspace_id:
            raise StorageError("a B2 dispatch slot release cannot cross its writer workspace")
        existing = read_run_dispatch_slot_release(
            self.connection,
            workspace_id=self.workspace_id,
            workflow_run_id=release.workflow_run_id,
        )
        if existing is not None:
            # A retry observes the first reconciliation instant. Its later clock reading
            # cannot revise an append-only release fact.
            if replace(existing, released_at_us=release.released_at_us) != release:
                raise B2RunDispatchConflict(
                    f"Workflow Run {release.workflow_run_id!r} already has a different "
                    "B2 dispatch slot release"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_run_dispatch_slot_releases "
            "(workspace_id, workflow_run_id, release_reason, released_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                release.workspace_id,
                release.workflow_run_id,
                release.release_reason,
                release.released_at_us,
                release.schema_version,
            ),
        )
        return release


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> RunDispatchWriter:
    """A writer for a caller already inside :func:`fenced_transaction`."""
    return RunDispatchWriter(connection, workspace_id)
