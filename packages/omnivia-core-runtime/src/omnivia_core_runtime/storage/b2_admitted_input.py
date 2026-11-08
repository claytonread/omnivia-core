"""Append-only B2 admitted-input qualifications (migration 0097)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "AdmittedInputQualification",
    "AdmittedInputQualificationConflict",
    "AdmittedInputQualificationWriter",
    "read_admitted_input_qualification",
    "transaction_local_writer",
]


class AdmittedInputQualificationConflict(StorageError):
    """An invocation already has a different immutable input qualification."""


@dataclass(frozen=True, slots=True)
class AdmittedInputQualification:
    workspace_id: str
    qualification_id: str
    workflow_run_id: str
    generation_job_id: str
    generation_attempt_id: str
    provider_invocation_id: str
    request_manifest_id: str
    request_manifest_digest: str
    policy_digest: str
    count_kind: str
    input_tokens: int
    counter_id: str
    counter_version: str
    evidence_ref: str
    qualified_at_us: int
    schema_version: int = 1


def read_admitted_input_qualification(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    provider_invocation_id: str,
) -> AdmittedInputQualification | None:
    row = connection.execute(
        "SELECT workspace_id, qualification_id, workflow_run_id, generation_job_id, "
        "generation_attempt_id, provider_invocation_id, request_manifest_id, "
        "request_manifest_digest, policy_digest, count_kind, input_tokens, counter_id, "
        "counter_version, evidence_ref, qualified_at_us, schema_version "
        "FROM omnivia_b2_admitted_input_qualifications "
        "WHERE workspace_id = ? AND provider_invocation_id = ?",
        (workspace_id, provider_invocation_id),
    ).fetchone()
    return None if row is None else AdmittedInputQualification(*row)


@dataclass(frozen=True, slots=True)
class AdmittedInputQualificationWriter:
    """Writes inside a caller-held fenced transaction."""

    connection: sqlite3.Connection
    workspace_id: str

    def append(
        self, qualification: AdmittedInputQualification
    ) -> AdmittedInputQualification:
        if qualification.workspace_id != self.workspace_id:
            raise StorageError(
                "an admitted-input qualification cannot cross its writer workspace"
            )
        existing = read_admitted_input_qualification(
            self.connection,
            workspace_id=self.workspace_id,
            provider_invocation_id=qualification.provider_invocation_id,
        )
        if existing is not None:
            if existing != qualification:
                raise AdmittedInputQualificationConflict(
                    f"provider invocation {qualification.provider_invocation_id!r} "
                    "already has a different admitted-input qualification"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_b2_admitted_input_qualifications "
            "(workspace_id, qualification_id, workflow_run_id, generation_job_id, "
            "generation_attempt_id, provider_invocation_id, request_manifest_id, "
            "request_manifest_digest, policy_digest, count_kind, input_tokens, "
            "counter_id, counter_version, evidence_ref, qualified_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                qualification.workspace_id,
                qualification.qualification_id,
                qualification.workflow_run_id,
                qualification.generation_job_id,
                qualification.generation_attempt_id,
                qualification.provider_invocation_id,
                qualification.request_manifest_id,
                qualification.request_manifest_digest,
                qualification.policy_digest,
                qualification.count_kind,
                qualification.input_tokens,
                qualification.counter_id,
                qualification.counter_version,
                qualification.evidence_ref,
                qualification.qualified_at_us,
                qualification.schema_version,
            ),
        )
        return qualification


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> AdmittedInputQualificationWriter:
    """A writer for a caller already inside :func:`fenced_transaction`."""
    return AdmittedInputQualificationWriter(connection, workspace_id)
