"""Append-only B2 generated-content observations (migration 0096)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "GeneratedContentObservation",
    "GeneratedContentObservationConflict",
    "GeneratedContentObservationWriter",
    "count_run_content_observations",
    "read_generated_content_observation",
    "read_run_admitted_content_bytes",
    "read_run_content_observations",
    "transaction_local_writer",
]


class GeneratedContentObservationConflict(StorageError):
    """A stable producer source was replayed with different immutable content."""


@dataclass(frozen=True, slots=True)
class GeneratedContentObservation:
    workspace_id: str
    source_id: str
    workflow_run_id: str
    content_ordinal: int
    generation_job_id: str
    generation_attempt_id: str
    content_kind: str
    content_digest: str
    observed_bytes: int
    admitted_bytes: int
    admitted_total_bytes: int
    overshoot_bytes: int
    outcome: str
    observed_at_us: int
    schema_version: int = 1


def read_generated_content_observation(
    connection: sqlite3.Connection, *, workspace_id: str, source_id: str
) -> GeneratedContentObservation | None:
    row = connection.execute(
        "SELECT workspace_id, source_id, workflow_run_id, content_ordinal, generation_job_id, "
        "generation_attempt_id, content_kind, content_digest, observed_bytes, "
        "admitted_bytes, admitted_total_bytes, overshoot_bytes, outcome, observed_at_us, "
        "schema_version FROM omnivia_b2_generated_content_observations "
        "WHERE workspace_id = ? AND source_id = ?",
        (workspace_id, source_id),
    ).fetchone()
    return None if row is None else GeneratedContentObservation(*row)


def read_run_content_observations(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> tuple[GeneratedContentObservation, ...]:
    rows = connection.execute(
        "SELECT workspace_id, source_id, workflow_run_id, content_ordinal, generation_job_id, "
        "generation_attempt_id, content_kind, content_digest, observed_bytes, "
        "admitted_bytes, admitted_total_bytes, overshoot_bytes, outcome, observed_at_us, "
        "schema_version FROM omnivia_b2_generated_content_observations "
        "WHERE workspace_id = ? AND workflow_run_id = ? "
        "ORDER BY content_ordinal",
        (workspace_id, workflow_run_id),
    ).fetchall()
    return tuple(GeneratedContentObservation(*row) for row in rows)


def count_run_content_observations(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> int:
    row = connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_generated_content_observations "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return int(row[0])


def read_run_admitted_content_bytes(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> int:
    row = connection.execute(
        "SELECT COALESCE(SUM(admitted_bytes), 0) "
        "FROM omnivia_b2_generated_content_observations "
        "WHERE workspace_id = ? AND workflow_run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return int(row[0])


@dataclass(frozen=True, slots=True)
class GeneratedContentObservationWriter:
    """Writes inside a caller-held fenced transaction."""

    connection: sqlite3.Connection
    workspace_id: str

    def append(
        self, observation: GeneratedContentObservation
    ) -> GeneratedContentObservation:
        if observation.workspace_id != self.workspace_id:
            raise StorageError("a B2 content observation cannot cross its writer workspace")
        existing = read_generated_content_observation(
            self.connection,
            workspace_id=self.workspace_id,
            source_id=observation.source_id,
        )
        if existing is not None:
            if existing != observation:
                raise GeneratedContentObservationConflict(
                    f"generated-content source {observation.source_id!r} already has a "
                    "different immutable observation"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_generated_content_observations "
            "(workspace_id, source_id, workflow_run_id, content_ordinal, generation_job_id, "
            "generation_attempt_id, content_kind, content_digest, observed_bytes, "
            "admitted_bytes, admitted_total_bytes, overshoot_bytes, outcome, "
            "observed_at_us, schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                observation.workspace_id,
                observation.source_id,
                observation.workflow_run_id,
                observation.content_ordinal,
                observation.generation_job_id,
                observation.generation_attempt_id,
                observation.content_kind,
                observation.content_digest,
                observation.observed_bytes,
                observation.admitted_bytes,
                observation.admitted_total_bytes,
                observation.overshoot_bytes,
                observation.outcome,
                observation.observed_at_us,
                observation.schema_version,
            ),
        )
        return observation


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> GeneratedContentObservationWriter:
    """A writer for a caller already inside :func:`fenced_transaction`."""
    return GeneratedContentObservationWriter(connection, workspace_id)
