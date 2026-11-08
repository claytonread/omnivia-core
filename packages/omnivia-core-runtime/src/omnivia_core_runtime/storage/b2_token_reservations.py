"""Append-only storage for B2 provider-token reservations (migration 0094).

The service layer decides whether allowance exists. This module only persists the exact
reservation inside a caller-held fenced transaction and makes identical replay idempotent.
It never updates or releases a row: provider-reported usage reconciles exposure at read time.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace

from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "ProviderTokenReservation",
    "ProviderTokenReservationConflict",
    "TokenReservationWriter",
    "read_provider_token_reservation",
    "transaction_local_writer",
]


class ProviderTokenReservationConflict(StorageError):
    """An invocation already has a different immutable token reservation."""


@dataclass(frozen=True, slots=True)
class ProviderTokenReservation:
    workspace_id: str
    reservation_id: str
    workflow_run_id: str
    generation_job_id: str
    generation_attempt_id: str
    provider_invocation_id: str
    policy_digest: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    reserved_at_us: int
    schema_version: int = 1


def read_provider_token_reservation(
    connection: sqlite3.Connection, *, workspace_id: str, provider_invocation_id: str
) -> ProviderTokenReservation | None:
    row = connection.execute(
        "SELECT workspace_id, reservation_id, workflow_run_id, generation_job_id, "
        "generation_attempt_id, provider_invocation_id, policy_digest, input_tokens, "
        "output_tokens, total_tokens, reserved_at_us, schema_version "
        "FROM omnivia_provider_token_reservations "
        "WHERE workspace_id = ? AND provider_invocation_id = ?",
        (workspace_id, provider_invocation_id),
    ).fetchone()
    return None if row is None else ProviderTokenReservation(*row)


@dataclass(frozen=True, slots=True)
class TokenReservationWriter:
    """The reservation write inside a transaction whose service fence is already open."""

    connection: sqlite3.Connection
    workspace_id: str

    def append(self, reservation: ProviderTokenReservation) -> ProviderTokenReservation:
        if reservation.workspace_id != self.workspace_id:
            raise StorageError("a token reservation cannot cross its writer workspace")
        if reservation.total_tokens != reservation.input_tokens + reservation.output_tokens:
            raise StorageError("a token reservation total must equal input plus output")
        existing = read_provider_token_reservation(
            self.connection,
            workspace_id=self.workspace_id,
            provider_invocation_id=reservation.provider_invocation_id,
        )
        if existing is not None:
            if replace(existing, reserved_at_us=reservation.reserved_at_us) != reservation:
                raise ProviderTokenReservationConflict(
                    f"provider invocation {reservation.provider_invocation_id!r} "
                    "already has a different token reservation"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_provider_token_reservations "
            "(workspace_id, reservation_id, workflow_run_id, generation_job_id, "
            "generation_attempt_id, provider_invocation_id, policy_digest, input_tokens, "
            "output_tokens, total_tokens, reserved_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                reservation.workspace_id,
                reservation.reservation_id,
                reservation.workflow_run_id,
                reservation.generation_job_id,
                reservation.generation_attempt_id,
                reservation.provider_invocation_id,
                reservation.policy_digest,
                reservation.input_tokens,
                reservation.output_tokens,
                reservation.total_tokens,
                reservation.reserved_at_us,
                reservation.schema_version,
            ),
        )
        return reservation


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> TokenReservationWriter:
    """A writer for a caller already inside :func:`fenced_transaction`."""
    return TokenReservationWriter(connection, workspace_id)
