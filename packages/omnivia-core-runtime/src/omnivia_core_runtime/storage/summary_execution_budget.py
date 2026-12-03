"""Append-only storage for the deterministic summary execution budget (migration 0101).

Writes run inside a caller-held fenced transaction. Migration 0101's guards re-prove, for
every writer, the current guard, the held summary slot under the same policy, the running
attempt of the Run's step, contiguous ordinals within the limit, and the aggregate admitted
total. Only digests and lengths are stored, never summary content.
"""

from __future__ import annotations

import sqlite3
from dataclasses import astuple, dataclass
from typing import Final

__all__ = [
    "DECISION_ADMITTED",
    "DECISION_REFUSED_CONTENT",
    "DECISION_REFUSED_WINDOW",
    "SOURCE_SUMMARY_TEXT",
    "AttemptReservation",
    "ExecutionBudget",
    "OutputObservation",
    "admitted_bytes",
    "append_attempt",
    "append_budget",
    "append_observation",
    "attempt_has_unexited_entry",
    "count_attempts",
    "read_attempt",
    "read_budget",
    "read_observation",
]

SOURCE_SUMMARY_TEXT: Final = "summary_text"
DECISION_ADMITTED: Final = "admitted"
DECISION_REFUSED_CONTENT: Final = "refused_content_budget"
DECISION_REFUSED_WINDOW: Final = "refused_window"

_BUDGETS: Final = "omnivia_summary_execution_budgets"
_ATTEMPTS: Final = "omnivia_summary_execution_attempts"
_OBSERVATIONS: Final = "omnivia_summary_execution_observations"


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    workspace_id: str
    run_id: str
    policy_digest: str
    execution_window_ms: int
    attempt_limit: int
    content_limit_bytes: int
    first_dispatch_at_us: int
    deadline_at_us: int
    clock_continuity_id: str
    monotonic_anchor_ns: int
    established_by_service_instance_id: str
    established_under_generation: int
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class AttemptReservation:
    workspace_id: str
    attempt_id: str
    run_id: str
    run_step_id: str
    ordinal: int
    reserved_at_us: int
    reserved_by_service_instance_id: str
    reserved_under_generation: int
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class OutputObservation:
    workspace_id: str
    attempt_id: str
    source_id: str
    run_id: str
    run_step_id: str
    content_digest: str
    observed_length_bytes: int
    admitted_length_bytes: int
    decision: str
    observed_at_us: int
    observed_by_service_instance_id: str
    observed_under_generation: int
    schema_version: int = 1


def _columns(record: type) -> str:
    return ", ".join(record.__dataclass_fields__)  # type: ignore[attr-defined]


def _insert(connection: sqlite3.Connection, table: str, record: object) -> None:
    values = astuple(record)  # type: ignore[call-overload]
    connection.execute(
        f"INSERT INTO {table} ({_columns(type(record))}) "
        f"VALUES ({', '.join('?' * len(values))})",
        values,
    )


def read_budget(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> ExecutionBudget | None:
    row = connection.execute(
        f"SELECT {_columns(ExecutionBudget)} FROM {_BUDGETS} "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return None if row is None else ExecutionBudget(*row)


def read_attempt(
    connection: sqlite3.Connection, *, workspace_id: str, attempt_id: str
) -> AttemptReservation | None:
    row = connection.execute(
        f"SELECT {_columns(AttemptReservation)} FROM {_ATTEMPTS} "
        "WHERE workspace_id = ? AND attempt_id = ?",
        (workspace_id, attempt_id),
    ).fetchone()
    return None if row is None else AttemptReservation(*row)


def count_attempts(connection: sqlite3.Connection, *, workspace_id: str, run_id: str) -> int:
    row = connection.execute(
        f"SELECT COUNT(*) FROM {_ATTEMPTS} WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return int(row[0])


def read_observation(
    connection: sqlite3.Connection, *, workspace_id: str, attempt_id: str, source_id: str
) -> OutputObservation | None:
    row = connection.execute(
        f"SELECT {_columns(OutputObservation)} FROM {_OBSERVATIONS} "
        "WHERE workspace_id = ? AND attempt_id = ? AND source_id = ?",
        (workspace_id, attempt_id, source_id),
    ).fetchone()
    return None if row is None else OutputObservation(*row)


def admitted_bytes(connection: sqlite3.Connection, *, workspace_id: str, run_id: str) -> int:
    """The Run's aggregate admitted bytes across every attempt."""
    row = connection.execute(
        f"SELECT COALESCE(SUM(admitted_length_bytes), 0) FROM {_OBSERVATIONS} "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    return int(row[0])


def attempt_has_unexited_entry(
    connection: sqlite3.Connection, *, workspace_id: str, attempt_id: str
) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM omnivia_workspace_execution_entries e "
            "WHERE e.workspace_id = ? AND e.attempt_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM omnivia_workspace_execution_exits x "
            "WHERE x.workspace_id = e.workspace_id "
            "AND x.exit_token_digest = e.exit_token_digest)",
            (workspace_id, attempt_id),
        ).fetchone()
        is not None
    )


def append_budget(connection: sqlite3.Connection, budget: ExecutionBudget) -> None:
    _insert(connection, _BUDGETS, budget)


def append_attempt(connection: sqlite3.Connection, attempt: AttemptReservation) -> None:
    _insert(connection, _ATTEMPTS, attempt)


def append_observation(
    connection: sqlite3.Connection, observation: OutputObservation
) -> None:
    _insert(connection, _OBSERVATIONS, observation)
