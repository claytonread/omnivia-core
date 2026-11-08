"""Append-only B2 execution-deadline expiry facts (migration 0098)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "B2RunDeadlineConflict",
    "RunDeadlineExpiry",
    "RunDeadlineWriter",
    "read_run_deadline_expiry",
    "transaction_local_writer",
]


class B2RunDeadlineConflict(StorageError):
    """An immutable B2 deadline expiry was replayed with different identity."""


@dataclass(frozen=True, slots=True)
class RunDeadlineExpiry:
    workspace_id: str
    workflow_run_id: str
    generation_job_id: str
    policy_digest: str
    deadline_at_us: int
    handling_started_at_us: int
    reason: str = "execution_window_expired"
    schema_version: int = 1


def read_run_deadline_expiry(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> RunDeadlineExpiry | None:
    row = connection.execute(
        "SELECT workspace_id, workflow_run_id, generation_job_id, policy_digest, "
        "deadline_at_us, handling_started_at_us, reason, schema_version "
        "FROM omnivia_b2_run_deadline_expiries "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return None if row is None else RunDeadlineExpiry(*row)


@dataclass(frozen=True, slots=True)
class RunDeadlineWriter:
    """Writes deadline facts inside a caller-held fenced transaction."""

    connection: sqlite3.Connection
    workspace_id: str

    def append_expiry(self, expiry: RunDeadlineExpiry) -> RunDeadlineExpiry:
        if expiry.workspace_id != self.workspace_id:
            raise StorageError("a B2 deadline expiry cannot cross its writer workspace")
        existing = read_run_deadline_expiry(
            self.connection,
            workspace_id=self.workspace_id,
            workflow_run_id=expiry.workflow_run_id,
        )
        if existing is not None:
            # A replay observes the first handling instant.  A later clock reading cannot
            # rewrite an append-only fact, but every immutable identity field must agree.
            if (
                replace(existing, handling_started_at_us=expiry.handling_started_at_us)
                != expiry
            ):
                raise B2RunDeadlineConflict(
                    f"Workflow Run {expiry.workflow_run_id!r} already has a different "
                    "B2 deadline expiry"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_run_deadline_expiries "
            "(workspace_id, workflow_run_id, generation_job_id, policy_digest, "
            "deadline_at_us, handling_started_at_us, reason, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                expiry.workspace_id,
                expiry.workflow_run_id,
                expiry.generation_job_id,
                expiry.policy_digest,
                expiry.deadline_at_us,
                expiry.handling_started_at_us,
                expiry.reason,
                expiry.schema_version,
            ),
        )
        return expiry


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> RunDeadlineWriter:
    """A deadline writer for a caller already inside a fenced transaction."""
    return RunDeadlineWriter(connection, workspace_id)
