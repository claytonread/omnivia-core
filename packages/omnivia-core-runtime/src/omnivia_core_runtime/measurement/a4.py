"""A4 measurement extractor: report what the workspace already recorded.

Why this exists
---------------
The owner authorised measurement before any budget ceiling is proposed: a
ceiling has to cite measured workloads, not a guess. This module reads an
existing ``workspace.sqlite`` and emits one JSON document. It is read-only
tooling. The database is opened through the runtime's ``OpenMode.READ_ONLY``
(``file:...?mode=ro`` plus ``PRAGMA query_only=ON``) and nothing here writes a
row. Everything is read in one transaction, so the numbers describe one
snapshot.

What it measures, and from where
--------------------------------
- **Turn elapsed** -- ``omnivia_chat_turns.created_at_us`` to the turn's own
  ``finished_at_us`` when Core recorded one; otherwise to its attempt's recorded
  terminal outcome. Settlement writes the turn's own end from 0083 onward, so the
  fallback is what historic rows (and a turn whose attempt ended without one) use.
  The report counts which end basis was used. No end is inferred from the current
  wall clock.
- **Active time** -- ``omnivia_chat_generation_attempts.started_at_us`` to the
  attempt's ``ended_at_us`` when written, otherwise to
  ``omnivia_chat_generation_attempt_outcomes.occurred_at_us``. Settlement writes
  ``ended_at_us`` from 0083 onward; the fallback covers rows that ended before it,
  and the basis is reported so neither case is hidden.
- **Queue vs active** -- ``omnivia_chat_generation_jobs.created_at_us``
  (queued) to ``started_at_us`` (claimed/running). The queue's own row does not
  retain a claim timestamp, so the job's recorded start is the honest boundary
  between waiting and running.
- **Tool calls and their durations** -- rows in
  ``omnivia_chat_tool_calls``, and the lifecycle ledger's first and terminal
  ``occurred_at_us`` per call. A duration therefore includes policy and review
  time, not only execution.
- **Output size** -- ``length(CAST(payload_json AS BLOB))`` of the committed
  assistant message parts attributed to the generation job. That is the byte
  length of the canonical payload the database stores, not the model's prose
  alone.
- **Retries** -- attempts per job, turns per job, and outcomes marked
  retryable.
- **Terminal states** -- reported separately per layer: attempt outcomes, the
  retry-aware job status projection, the 0029 generation-job row, queued
  submissions, tool-call rows and the tool ledger. The layers do not always
  agree, and pretending they do would be the bug: a retried job's 0029 row
  keeps its first terminal state while the 0030 projection carries the current
  one.
- **Concurrency** -- half-open overlap of settled attempt execution windows in
  one workspace.

What it cannot measure -- reported as unmeasured, never estimated
-----------------------------------------------------------------
- **Memory, CPU and child-process counts.** No column, ledger row or telemetry
  in the workspace schema records them. They are listed in ``unmeasured`` with
  ``reason_code: "not_recorded_by_core"``. They are never derived from elapsed
  time, tokens or output size.
- **Context size** (the plan's "large context" stratum). The request manifest
  stores message identities and digests, not byte or token counts.
- **Provider token usage, route and model.** Usage is recorded in
  ``omnivia_provider_invocations.usage_json`` and route identities are recorded
  on the job row, but this first extractor neither parses the usage document
  nor reports the route. That is a scope limit, stated rather than filled with
  an invented sum.
- **Device, OS, Core/Platform build and contract digest.** None of those are
  recorded in the workspace database, so the report carries only the database
  schema version and the SQLite version.
- **Delegation and background continuation.** The plan defers those strata
  until such runs exist; nothing here distinguishes them.

The report deliberately proposes no ceiling and no enforcement evidence.
Choosing a number is the plan's later step, for the runtime owner to accept or
amend; a measurement tool that proposed one would be certifying its own guess.

Honest limits of the sample
---------------------------
- A turn row is created only when a provider tool call is recorded, so
  turn-level dimensions cover tool-calling attempts only. Attempt-level counts
  cover every attempt. ``coverage`` and ``gaps`` say this out loud.
- Below ``min_samples_for_distribution`` observations a dimension reports
  ``insufficient_samples`` and **no percentile at all**. A handful of turns can
  guide a pilot; it cannot establish a production tail.
- A run cut off by a limit is a **censored** observation: it is listed under
  ``limit_hits``, excluded from every completed distribution, and never
  reported as a requirement. Detection is lexical over recorded
  failure/reason/sanitized codes containing ``limit``, ``budget`` or
  ``quota``. Core writes no ceiling-hit code today, so a detected case is
  evidence of a code, not proof of which ceiling was hit.
- A genuine observed zero is a value: an attempt with no tool calls, a message
  with no parts, a job started in the microsecond it was queued. Missing data
  is excluded and counted under ``excluded`` with a reason, never reported as
  zero.
- ``large_output_bytes`` and ``many_tool_calls_threshold`` are **display
  bands**, not policy ceilings. The plan defines no cut-offs, so they are
  parameters, echoed in the report, and can be changed without changing the
  measurements.
- Percentiles use nearest-rank on the sorted observations, with no
  interpolation. ``outliers`` names the largest observations; it is not an
  IQR test, because a sample this small cannot support one.

Usage
-----
::

    python -m omnivia_core_runtime.measurement.a4 \
        --database /path/to/workspace.sqlite > report.json

    python -m omnivia_core_runtime.measurement.a4 \
        --database /path/to/workspace.sqlite \
        --workspace-id ws-... --conversation-id conv-...

Only stdout is written. Note that SQLite itself may create its zero-length
``-wal`` and shared-memory ``-shm`` sidecars next to a live WAL-mode database
while taking a read snapshot. The database file is not written; for a
completely inert read, point the extractor at a copied snapshot.

Report shape
------------
``report``, ``report_version``, ``generated_at_us``, ``source`` (database,
read-only mode, SQLite and schema versions), ``scope``, ``parameters``,
``coverage``, ``recorded_terminal_states``, ``dimensions`` (each with
``status``, ``sample_count``, ``zero_count``, ``distribution``, ``outliers``,
``excluded`` and per-stratum summaries), ``retries``, ``concurrency``,
``limit_hits``, ``censoring``, ``gaps`` and the explicit ``unmeasured`` list.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    open_database,
)

REPORT_KIND: Final = "omnivia.a4.measurement"
REPORT_VERSION: Final = 1

#: Below this many observations, a dimension reports that it cannot say anything
#: rather than a percentile. Five is a reporting threshold, not a claim about
#: statistical power: even five observations do not establish a production tail.
MIN_SAMPLES_FOR_DISTRIBUTION: Final = 5

#: A display band for the plan's "large output" stratum. Not a ceiling.
DEFAULT_LARGE_OUTPUT_BYTES: Final = 32_768

#: A display band for the plan's "many tool calls" stratum. Not a ceiling.
DEFAULT_MANY_TOOL_CALLS: Final = 4

OUTLIERS_REPORTED: Final = 5
CENSORED_CASES_REPORTED: Final = 100
PERCENTILE_METHOD: Final = "nearest-rank on the sorted observations, no interpolation"

#: The closed terminal states of a generation job / attempt.
TERMINAL_STATES: Final = frozenset({"succeeded", "failed", "cancelled"})
#: Terminal for a TURN or ATTEMPT row. 0084 adds `continued`: the attempt ended at a
#: boundary that continued the same work in an identified successor. It is an end, not an
#: outcome -- a continued attempt neither succeeded nor failed, and counting it as either
#: would misreport the work.
TERMINAL_RECORD_STATES: Final = TERMINAL_STATES | {"continued"}

#: Ledger states after which no further tool-call event can be appended.
LEDGER_TERMINAL_STATES: Final = frozenset(
    {"succeeded", "failed", "cancelled", "interrupted", "outcome_unknown"}
)

#: A terminal ledger state whose recorded time is an observed end of the call.
LEDGER_OBSERVED_END_STATES: Final = frozenset(
    {"succeeded", "failed", "cancelled", "interrupted"}
)

#: Codes whose presence marks a run as cut off by a limit. This is lexical and
#: deliberately conservative: Core writes no ceiling-hit code today, so the
#: report lists every match for a reader to judge instead of inferring a limit.
LIMIT_CODE_MARKERS: Final = ("limit", "budget", "quota")

TURNS_TABLE: Final = "omnivia_chat_turns"
JOBS_TABLE: Final = "omnivia_chat_generation_jobs"
PROJECTIONS_TABLE: Final = "omnivia_chat_generation_job_status_projection"
ATTEMPTS_TABLE: Final = "omnivia_chat_generation_attempts"
OUTCOMES_TABLE: Final = "omnivia_chat_generation_attempt_outcomes"
MESSAGES_TABLE: Final = "omnivia_chat_messages"
PARTS_TABLE: Final = "omnivia_chat_message_parts"
CALLS_TABLE: Final = "omnivia_chat_tool_calls"
LIFECYCLE_TABLE: Final = "omnivia_chat_tool_lifecycle_events"
QUEUE_TABLE: Final = "omnivia_chat_queued_submissions"

EXPECTED_TABLES: Final = (
    TURNS_TABLE,
    JOBS_TABLE,
    PROJECTIONS_TABLE,
    ATTEMPTS_TABLE,
    OUTCOMES_TABLE,
    MESSAGES_TABLE,
    PARTS_TABLE,
    CALLS_TABLE,
    LIFECYCLE_TABLE,
    QUEUE_TABLE,
)

#: Subject ids are turn, attempt, job or tool-call identities. A stratum with no
#: matching subject is reported with ``status: "no_observations"`` rather than
#: disappearing, so an empty stratum is visible.
TURN_STRATA: Final = (
    "outcome.succeeded",
    "outcome.failed",
    "outcome.cancelled",
    "outcome.continued",
    "outcome.unsettled",
    "attempt.first",
    "attempt.retry",
    "attempt.no_row",
    "tools.none",
    "tools.some",
    "tools.many",
    "tools.unsettled",
    "output.under_large",
    "output.large",
    "output.unmeasured",
)
ATTEMPT_STRATA: Final = (
    "outcome.succeeded",
    "outcome.failed",
    "outcome.cancelled",
    "outcome.continued",
    "outcome.unsettled",
    "attempt.first",
    "attempt.retry",
    "tools.none",
    "tools.some",
    "tools.many",
    "tools.unsettled",
    "output.under_large",
    "output.large",
    "output.unmeasured",
)
JOB_STRATA: Final = (
    "job.succeeded",
    "job.failed",
    "job.cancelled",
    "job.unsettled",
    "attempts.none",
    "attempts.single",
    "attempts.retried",
    "output.under_large",
    "output.large",
    "output.unmeasured",
)
CALL_STRATA: Final = (
    "ledger.succeeded",
    "ledger.failed",
    "ledger.cancelled",
    "ledger.interrupted",
    "ledger.outcome_unknown",
    "ledger.open",
    "outcome.succeeded",
    "outcome.failed",
    "outcome.cancelled",
    "outcome.unsettled",
)


class MeasurementError(Exception):
    """The extractor cannot produce an honest report from this input.

    Raised for a missing or unreadable database, an ambiguous workspace scope,
    or a parameter that would make the report misleading. It is never raised to
    turn missing data into a number; missing data is reported as missing.
    """


@contextmanager
def open_read_only(database: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a workspace database for inspection and nothing else.

    ``OpenMode.READ_ONLY`` is the runtime's own read-only mode: a ``file:`` URI
    with ``mode=ro`` and ``PRAGMA query_only=ON``. A write is refused by SQLite,
    not by convention.
    """
    path = Path(database)
    try:
        connection = open_database(path, OpenMode.READ_ONLY)
    except StorageError as error:
        raise MeasurementError(str(error)) from error
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Durable rows. Field order matches each SELECT exactly.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Turn:
    turn_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    state: str
    created_at_us: int
    updated_at_us: int
    finished_at_us: int | None


@dataclass(frozen=True)
class Job:
    generation_job_id: str
    conversation_id: str
    state: str
    created_at_us: int
    started_at_us: int | None
    finished_at_us: int | None
    updated_at_us: int
    heartbeat_at_us: int | None
    result_message_id: str | None
    sanitized_error_code: str | None


@dataclass(frozen=True)
class Projection:
    generation_job_id: str
    state: str
    updated_at_us: int
    finished_at_us: int | None
    result_message_id: str | None
    sanitized_error_code: str | None
    version: int


@dataclass(frozen=True)
class Attempt:
    generation_attempt_id: str
    generation_job_id: str
    conversation_id: str
    attempt_number: int
    retry_of_attempt_id: str | None
    state: str
    started_at_us: int
    ended_at_us: int | None


@dataclass(frozen=True)
class Outcome:
    generation_attempt_id: str
    generation_job_id: str
    terminal_state: str
    occurred_at_us: int
    retryable: bool
    sanitized_error_code: str | None
    result_message_id: str | None


@dataclass(frozen=True)
class AssistantMessage:
    message_id: str
    generation_job_id: str
    part_count: int
    payload_bytes: int
    completion_status: str
    tombstoned_at_us: int | None


@dataclass(frozen=True)
class ToolCall:
    tool_call_id: str
    conversation_id: str
    turn_id: str
    generation_job_id: str
    generation_attempt_id: str
    state: str
    failure_code: str | None
    created_at_us: int
    finished_at_us: int | None


@dataclass(frozen=True)
class LedgerEvent:
    tool_call_id: str
    lifecycle_sequence: int
    state: str
    reason_code: str | None
    occurred_at_us: int


@dataclass(frozen=True)
class QueuedSubmission:
    queued_submission_id: str
    conversation_id: str
    state: str
    created_at_us: int
    updated_at_us: int
    sanitized_error_code: str | None
    submitted_generation_job_id: str | None


@dataclass(frozen=True)
class Snapshot:
    tables: frozenset[str]
    schema_user_version: int
    workspace_id: str | None
    turns: tuple[Turn, ...]
    jobs: tuple[Job, ...]
    projections: tuple[Projection, ...]
    attempts: tuple[Attempt, ...]
    outcomes: tuple[Outcome, ...]
    messages: tuple[AssistantMessage, ...]
    calls: tuple[ToolCall, ...]
    lifecycle: tuple[LedgerEvent, ...]
    queue: tuple[QueuedSubmission, ...]

    @property
    def missing_tables(self) -> tuple[str, ...]:
        return tuple(table for table in EXPECTED_TABLES if table not in self.tables)

    @property
    def present_tables(self) -> tuple[str, ...]:
        return tuple(table for table in EXPECTED_TABLES if table in self.tables)


# ---------------------------------------------------------------------------
# Loading. Every query is scoped; every loader degrades to an empty tuple when
# its table is absent, so an older workspace is reported as unmeasured rather
# than crashing or showing a fabricated zero.
# ---------------------------------------------------------------------------

_SCOPE = (
    "(:workspace_id IS NULL OR {alias}workspace_id = :workspace_id) "
    "AND (:conversation_id IS NULL OR {alias}conversation_id = :conversation_id)"
)


def _scope(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return _SCOPE.format(alias=prefix)


_TABLES_SQL: Final = "SELECT name FROM sqlite_master WHERE type = 'table'"


def _load_tables(connection: sqlite3.Connection) -> frozenset[str]:
    return frozenset(
        str(row[0])
        for row in connection.execute(_TABLES_SQL).fetchall()
        if not str(row[0]).startswith("sqlite_")
    )


def _resolve_workspace(
    connection: sqlite3.Connection, tables: Collection[str], requested: str | None
) -> str | None:
    """The workspace the report describes.

    With no explicit scope, one workspace is inferred from the rows. More than
    one is refused: silently mixing two workspaces would make every distribution
    a blend of two workloads with no way to tell.
    """
    if requested is not None:
        return requested
    ids: set[str] = set()
    for table in (
        TURNS_TABLE,
        JOBS_TABLE,
        PROJECTIONS_TABLE,
        ATTEMPTS_TABLE,
        MESSAGES_TABLE,
        CALLS_TABLE,
        QUEUE_TABLE,
    ):
        if table in tables:
            ids.update(
                str(row[0])
                for row in connection.execute(f"SELECT DISTINCT workspace_id FROM {table}")
            )
    if len(ids) > 1:
        shown = ", ".join(sorted(ids)[:5])
        more = "" if len(ids) <= 5 else f" and {len(ids) - 5} more"
        raise MeasurementError(
            "the database holds more than one workspace "
            f"({shown}{more}); pass --workspace-id to choose one"
        )
    return next(iter(ids)) if ids else None


def _load_snapshot(
    connection: sqlite3.Connection,
    *,
    requested_workspace_id: str | None,
    conversation_id: str | None,
) -> Snapshot:
    tables = _load_tables(connection)
    workspace_id = _resolve_workspace(connection, tables, requested_workspace_id)
    schema_user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    params = {"workspace_id": workspace_id, "conversation_id": conversation_id}

    turns: tuple[Turn, ...] = ()
    if TURNS_TABLE in tables:
        turns = tuple(
            Turn(*row)
            for row in connection.execute(
                "SELECT turn_id, conversation_id, generation_job_id, "
                "generation_attempt_id, state, created_at_us, updated_at_us, "
                f"finished_at_us FROM {TURNS_TABLE} WHERE {_scope()} "
                "ORDER BY created_at_us, turn_id",
                params,
            ).fetchall()
        )

    jobs: tuple[Job, ...] = ()
    if JOBS_TABLE in tables:
        jobs = tuple(
            Job(*row)
            for row in connection.execute(
                "SELECT generation_job_id, conversation_id, state, created_at_us, "
                "started_at_us, finished_at_us, updated_at_us, heartbeat_at_us, "
                f"result_message_id, sanitized_error_code FROM {JOBS_TABLE} "
                f"WHERE {_scope()} ORDER BY created_at_us, generation_job_id",
                params,
            ).fetchall()
        )

    projections: tuple[Projection, ...] = ()
    if PROJECTIONS_TABLE in tables:
        projections = tuple(
            Projection(*row)
            for row in connection.execute(
                "SELECT generation_job_id, state, updated_at_us, finished_at_us, "
                "result_message_id, sanitized_error_code, version "
                f"FROM {PROJECTIONS_TABLE} WHERE {_scope()} "
                "ORDER BY updated_at_us, generation_job_id",
                params,
            ).fetchall()
        )

    attempts: tuple[Attempt, ...] = ()
    if ATTEMPTS_TABLE in tables:
        attempts = tuple(
            Attempt(*row)
            for row in connection.execute(
                "SELECT generation_attempt_id, generation_job_id, conversation_id, "
                "attempt_number, retry_of_attempt_id, state, started_at_us, "
                f"ended_at_us FROM {ATTEMPTS_TABLE} WHERE {_scope()} "
                "ORDER BY started_at_us, attempt_number, generation_attempt_id",
                params,
            ).fetchall()
        )

    outcomes: tuple[Outcome, ...] = ()
    if OUTCOMES_TABLE in tables:
        outcomes = tuple(
            Outcome(row[0], row[1], row[2], row[3], bool(row[4]), row[5], row[6])
            for row in connection.execute(
                "SELECT generation_attempt_id, generation_job_id, terminal_state, "
                "occurred_at_us, retryable, sanitized_error_code, result_message_id "
                f"FROM {OUTCOMES_TABLE} WHERE {_scope()} "
                "ORDER BY occurred_at_us, generation_attempt_id",
                params,
            ).fetchall()
        )

    messages: tuple[AssistantMessage, ...] = ()
    if MESSAGES_TABLE in tables and PARTS_TABLE in tables:
        messages = tuple(
            AssistantMessage(*row)
            for row in connection.execute(
                "SELECT m.message_id, m.generation_job_id, COUNT(p.part_id), "
                "COALESCE(SUM(length(CAST(p.payload_json AS BLOB))), 0), "
                "m.completion_status, m.tombstoned_at_us "
                f"FROM {MESSAGES_TABLE} AS m LEFT JOIN {PARTS_TABLE} AS p "
                "ON p.workspace_id = m.workspace_id AND p.message_id = m.message_id "
                "WHERE m.role = 'assistant' AND m.generation_job_id IS NOT NULL "
                "AND (:workspace_id IS NULL OR m.workspace_id = :workspace_id) "
                "AND (:conversation_id IS NULL OR m.conversation_id = :conversation_id) "
                "GROUP BY m.workspace_id, m.message_id "
                "ORDER BY m.created_at_us, m.message_id",
                params,
            ).fetchall()
        )

    calls: tuple[ToolCall, ...] = ()
    if CALLS_TABLE in tables:
        calls = tuple(
            ToolCall(*row)
            for row in connection.execute(
                "SELECT tool_call_id, conversation_id, turn_id, generation_job_id, "
                "generation_attempt_id, state, failure_code, created_at_us, "
                f"finished_at_us FROM {CALLS_TABLE} WHERE {_scope()} "
                "ORDER BY created_at_us, tool_call_id",
                params,
            ).fetchall()
        )

    lifecycle: tuple[LedgerEvent, ...] = ()
    if LIFECYCLE_TABLE in tables and CALLS_TABLE in tables:
        lifecycle = tuple(
            LedgerEvent(*row)
            for row in connection.execute(
                "SELECT e.tool_call_id, e.lifecycle_sequence, e.state, "
                "e.reason_code, e.occurred_at_us "
                f"FROM {LIFECYCLE_TABLE} AS e JOIN {CALLS_TABLE} AS c "
                "ON c.workspace_id = e.workspace_id AND c.tool_call_id = e.tool_call_id "
                "WHERE (:workspace_id IS NULL OR c.workspace_id = :workspace_id) "
                "AND (:conversation_id IS NULL OR c.conversation_id = :conversation_id) "
                "ORDER BY e.tool_call_id, e.lifecycle_sequence",
                params,
            ).fetchall()
        )

    queue: tuple[QueuedSubmission, ...] = ()
    if QUEUE_TABLE in tables:
        queue = tuple(
            QueuedSubmission(*row)
            for row in connection.execute(
                "SELECT queued_submission_id, conversation_id, state, created_at_us, "
                "updated_at_us, sanitized_error_code, submitted_generation_job_id "
                f"FROM {QUEUE_TABLE} WHERE {_scope()} "
                "ORDER BY created_at_us, queued_submission_id",
                params,
            ).fetchall()
        )

    return Snapshot(
        tables=tables,
        schema_user_version=schema_user_version,
        workspace_id=workspace_id,
        turns=turns,
        jobs=jobs,
        projections=projections,
        attempts=attempts,
        outcomes=outcomes,
        messages=messages,
        calls=calls,
        lifecycle=lifecycle,
        queue=queue,
    )


# ---------------------------------------------------------------------------
# The model: indices, retry-aware settlement, limit detection and output size.
# ---------------------------------------------------------------------------


def _grouped(items: Sequence[Any], key: str) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {}
    for item in items:
        grouped.setdefault(getattr(item, key), []).append(item)
    return grouped


@dataclass
class Model:
    snapshot: Snapshot
    jobs_by_id: dict[str, Job]
    attempts_by_id: dict[str, Attempt]
    attempts_by_job: dict[str, list[Attempt]]
    turns_by_attempt: dict[str, list[Turn]]
    turns_by_job: dict[str, list[Turn]]
    outcomes_by_attempt: dict[str, Outcome]
    projections_by_job: dict[str, Projection]
    calls_by_turn: dict[str, list[ToolCall]]
    calls_by_attempt: dict[str, list[ToolCall]]
    events_by_call: dict[str, list[LedgerEvent]]
    messages_by_job: dict[str, list[AssistantMessage]]
    limit_job_ids: set[str]
    limit_attempt_ids: set[str]
    limit_turn_ids: set[str]
    limit_cases: list[dict[str, Any]]
    settled: dict[str, tuple[str | None, str | None]]
    output_by_job: dict[str, int]
    output_excluded: dict[str, str]


def _latest_attempt(attempts: Sequence[Attempt]) -> Attempt | None:
    if not attempts:
        return None
    return max(attempts, key=lambda attempt: (attempt.attempt_number, attempt.generation_attempt_id))


def _settled_state(
    job: Job,
    projection: Projection | None,
    attempts: Sequence[Attempt],
    outcomes: Mapping[str, Outcome],
) -> tuple[str | None, str | None]:
    """The job's retry-aware outcome, and which layer recorded it.

    The 0029 job row is not the final state of a retried job: it stops at the
    first terminal transition, while the 0030 projection and the attempt
    outcomes carry the retry. The projection is preferred, then the latest
    attempt outcome, then the job row for data written before the projection
    existed.
    """
    if projection is not None:
        if projection.state in TERMINAL_STATES:
            return projection.state, "job_status_projection"
        return None, "job_status_projection"
    latest = _latest_attempt(attempts)
    if latest is not None:
        outcome = outcomes.get(latest.generation_attempt_id)
        if outcome is not None:
            return outcome.terminal_state, "latest_attempt_outcome"
    if job.state in TERMINAL_STATES:
        return job.state, "generation_job_row"
    return None, "unsettled"


def _is_limit_code(code: str | None) -> bool:
    if not code:
        return False
    lowered = code.lower()
    return any(marker in lowered for marker in LIMIT_CODE_MARKERS)


def _find_limit_hits(model: Model) -> None:
    """Classify runs cut off by a recorded limit code, and exclude them.

    Every match is attributed to the job (a run) so one case lists all codes
    that named the same truncation. The sets propagate from job to attempt to
    turn: if any part of a run cites a limit, the run's workload is censored.
    """
    cases: dict[str, dict[str, Any]] = {}

    def note(
        *, job_id: str | None, attempt_id: str | None, source: str, code: str
    ) -> None:
        key = job_id or (f"attempt:{attempt_id}" if attempt_id else f"{source}:{code}")
        case = cases.setdefault(
            key,
            {
                "job_id": job_id,
                "attempt_ids": set(),
                "turn_ids": set(),
                "codes": [],
            },
        )
        if attempt_id is not None:
            case["attempt_ids"].add(attempt_id)
        entry = {"source": source, "code": code}
        if entry not in case["codes"]:
            case["codes"].append(entry)

    for job in model.snapshot.jobs:
        if _is_limit_code(job.sanitized_error_code):
            note(
                job_id=job.generation_job_id,
                attempt_id=None,
                source="generation_job",
                code=job.sanitized_error_code or "",
            )
    for projection in model.snapshot.projections:
        if _is_limit_code(projection.sanitized_error_code):
            note(
                job_id=projection.generation_job_id,
                attempt_id=None,
                source="job_status_projection",
                code=projection.sanitized_error_code or "",
            )
    for outcome in model.snapshot.outcomes:
        if _is_limit_code(outcome.sanitized_error_code):
            note(
                job_id=outcome.generation_job_id,
                attempt_id=outcome.generation_attempt_id,
                source="attempt_outcome",
                code=outcome.sanitized_error_code or "",
            )
    for call in model.snapshot.calls:
        if _is_limit_code(call.failure_code):
            note(
                job_id=call.generation_job_id,
                attempt_id=call.generation_attempt_id,
                source="tool_call",
                code=call.failure_code or "",
            )
        for event in model.events_by_call.get(call.tool_call_id, ()):
            if _is_limit_code(event.reason_code):
                note(
                    job_id=call.generation_job_id,
                    attempt_id=call.generation_attempt_id,
                    source="tool_call_lifecycle",
                    code=event.reason_code or "",
                )
    for submission in model.snapshot.queue:
        if _is_limit_code(submission.sanitized_error_code) and submission.submitted_generation_job_id:
            note(
                job_id=submission.submitted_generation_job_id,
                attempt_id=None,
                source="queued_submission",
                code=submission.sanitized_error_code or "",
            )

    limit_job_ids = {
        case["job_id"] for case in cases.values() if case["job_id"] is not None
    }
    limit_attempt_ids: set[str] = set()
    for case in cases.values():
        limit_attempt_ids.update(case["attempt_ids"])
    for attempt_id in tuple(limit_attempt_ids):
        attempt = model.attempts_by_id.get(attempt_id)
        if attempt is not None:
            limit_job_ids.add(attempt.generation_job_id)
    for job_id in limit_job_ids:
        limit_attempt_ids.update(
            attempt.generation_attempt_id
            for attempt in model.attempts_by_job.get(job_id, ())
        )
    limit_turn_ids = {
        turn.turn_id
        for turn in model.snapshot.turns
        if turn.generation_attempt_id in limit_attempt_ids
        or turn.generation_job_id in limit_job_ids
    }

    for case in cases.values():
        job_id = case["job_id"]
        if job_id is not None:
            case["attempt_ids"] = sorted(
                attempt.generation_attempt_id
                for attempt in model.attempts_by_job.get(job_id, ())
            )
        else:
            case["attempt_ids"] = sorted(case["attempt_ids"])
        case["turn_ids"] = sorted(
            {
                turn.turn_id
                for turn in model.snapshot.turns
                if turn.generation_attempt_id in case["attempt_ids"]
                or (job_id is not None and turn.generation_job_id == job_id)
            }
        )
        case["codes"] = sorted(case["codes"], key=lambda entry: (entry["source"], entry["code"]))
        case["censored"] = True
    model.limit_job_ids = limit_job_ids
    model.limit_attempt_ids = limit_attempt_ids
    model.limit_turn_ids = limit_turn_ids
    model.limit_cases = sorted(
        cases.values(),
        key=lambda case: (case["job_id"] or "", case["attempt_ids"]),
    )


def _measure_output(model: Model) -> None:
    """Committed output bytes per job, or the reason a job has none.

    Output is job-level because a message records its job, not its attempt. A
    job with a committed assistant message that has no parts is a genuine zero;
    a job with no committed message is missing output, not zero bytes.
    """
    for job in model.snapshot.jobs:
        job_id = job.generation_job_id
        if job_id in model.limit_job_ids:
            model.output_excluded[job_id] = "limit_hit_censored"
            continue
        state, _ = model.settled[job_id]
        if state is None:
            model.output_excluded[job_id] = "job_not_settled"
            continue
        messages = model.messages_by_job.get(job_id, ())
        if not messages:
            model.output_excluded[job_id] = "no_committed_assistant_message"
            continue
        model.output_by_job[job_id] = sum(message.payload_bytes for message in messages)


def _build_model(snapshot: Snapshot) -> Model:
    attempts_by_job = _grouped(snapshot.attempts, "generation_job_id")
    turns_by_attempt = _grouped(snapshot.turns, "generation_attempt_id")
    turns_by_job = _grouped(snapshot.turns, "generation_job_id")
    calls_by_turn = _grouped(snapshot.calls, "turn_id")
    calls_by_attempt = _grouped(snapshot.calls, "generation_attempt_id")
    messages_by_job = _grouped(snapshot.messages, "generation_job_id")
    events_by_call = _grouped(snapshot.lifecycle, "tool_call_id")
    jobs_by_id = {job.generation_job_id: job for job in snapshot.jobs}
    attempts_by_id = {attempt.generation_attempt_id: attempt for attempt in snapshot.attempts}
    outcomes_by_attempt = {
        outcome.generation_attempt_id: outcome for outcome in snapshot.outcomes
    }
    projections_by_job = {
        projection.generation_job_id: projection for projection in snapshot.projections
    }
    settled: dict[str, tuple[str | None, str | None]] = {}
    for job in snapshot.jobs:
        settled[job.generation_job_id] = _settled_state(
            job,
            projections_by_job.get(job.generation_job_id),
            attempts_by_job.get(job.generation_job_id, ()),
            outcomes_by_attempt,
        )
    model = Model(
        snapshot=snapshot,
        jobs_by_id=jobs_by_id,
        attempts_by_id=attempts_by_id,
        attempts_by_job=attempts_by_job,
        turns_by_attempt=turns_by_attempt,
        turns_by_job=turns_by_job,
        outcomes_by_attempt=outcomes_by_attempt,
        projections_by_job=projections_by_job,
        calls_by_turn=calls_by_turn,
        calls_by_attempt=calls_by_attempt,
        events_by_call=events_by_call,
        messages_by_job=messages_by_job,
        limit_job_ids=set(),
        limit_attempt_ids=set(),
        limit_turn_ids=set(),
        limit_cases=[],
        settled=settled,
        output_by_job={},
        output_excluded={},
    )
    _find_limit_hits(model)
    _measure_output(model)
    return model


# ---------------------------------------------------------------------------
# Observations and their summaries.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Observation:
    """One subject's value for one dimension, or why it has none.

    ``value is None`` never means zero. It means the dimension was not measured
    for this subject, and ``excluded_reason`` says why. A measured zero has
    ``value == 0``.
    """

    subject_id: str
    value: int | None = None
    excluded_reason: str | None = None


def _percentile(sorted_values: Sequence[int], fraction: float) -> int:
    """Nearest-rank percentile: no interpolation, so a reported value is real."""
    rank = math.ceil(fraction * len(sorted_values))
    index = min(max(rank - 1, 0), len(sorted_values) - 1)
    return sorted_values[index]


def _summarise(
    observations: Sequence[Observation],
    *,
    min_samples: int,
    note: str = "No observation in this scope.",
) -> dict[str, Any]:
    measured = [(item.subject_id, item.value) for item in observations if item.value is not None]
    excluded = Counter(
        item.excluded_reason for item in observations if item.value is None
    )
    values = sorted(value for _, value in measured if value is not None)
    summary: dict[str, Any] = {
        "sample_count": len(values),
        "zero_count": sum(1 for value in values if value == 0),
        "excluded": {
            "count": sum(excluded.values()),
            "reasons": dict(sorted(excluded.items())),
        },
        "status": "no_observations",
        "distribution": None,
        "outliers": [],
    }
    if not values:
        summary["note"] = note
        return summary
    if len(values) < min_samples:
        summary["status"] = "insufficient_samples"
        summary["note"] = (
            f"{len(values)} observation(s); at least {min_samples} are required before a "
            "percentile is reported. This count cannot establish a production tail."
        )
        return summary
    summary["status"] = "measured"
    summary["distribution"] = {
        "min": values[0],
        "p50": _percentile(values, 0.50),
        "p90": _percentile(values, 0.90),
        "p99": _percentile(values, 0.99),
        "max": values[-1],
    }
    ordered = sorted(measured, key=lambda pair: (-(pair[1] or 0), pair[0]))
    summary["outliers"] = [
        {"subject_id": subject_id, "value": value}
        for subject_id, value in ordered[:OUTLIERS_REPORTED]
    ]
    return summary


def _with_strata(
    observations: Sequence[Observation],
    strata: Mapping[str, Collection[str]],
    *,
    min_samples: int,
) -> dict[str, Any]:
    by_subject = {item.subject_id: item for item in observations}
    summary = _summarise(observations, min_samples=min_samples)
    summary["strata"] = {
        name: _summarise(
            [by_subject[subject_id] for subject_id in sorted(ids) if subject_id in by_subject],
            min_samples=min_samples,
        )
        for name, ids in strata.items()
    }
    return summary


def _dimension(
    *,
    unit: str,
    definition: str,
    observations: Sequence[Observation],
    strata: Mapping[str, Collection[str]],
    source_tables: Sequence[str],
    missing_tables: Collection[str],
    min_samples: int,
    extras: Mapping[str, Any] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "unit": unit,
        "definition": definition,
        "source_tables": list(source_tables),
    }
    missing = [table for table in source_tables if table in set(missing_tables)]
    if missing:
        document.update(
            {
                "status": "unmeasured",
                "reason_code": "schema_missing",
                "sample_count": 0,
                "zero_count": 0,
                "excluded": {"count": 0, "reasons": {}},
                "distribution": None,
                "outliers": [],
                "strata": {},
                "note": "The workspace schema does not contain: " + ", ".join(missing) + ".",
            }
        )
        return document
    document.update(_with_strata(observations, strata, min_samples=min_samples))
    if note:
        existing = document.get("note")
        document["note"] = f"{existing} {note}".strip() if existing else note
    if extras:
        document.update(extras)
    return document


# ---------------------------------------------------------------------------
# Strata. Each maps a name to the subjects that belong to it; the subject unit
# is the dimension's own unit.
# ---------------------------------------------------------------------------


def _attempt_end(model: Model, attempt: Attempt) -> tuple[int | None, str | None]:
    if attempt.ended_at_us is not None:
        return attempt.ended_at_us, "attempt.ended_at_us"
    outcome = model.outcomes_by_attempt.get(attempt.generation_attempt_id)
    if outcome is not None:
        return outcome.occurred_at_us, "attempt_outcome.occurred_at_us"
    return None, None


def _turn_end(model: Model, turn: Turn) -> tuple[int | None, str | None]:
    if turn.finished_at_us is not None:
        return turn.finished_at_us, "turn.finished_at_us"
    attempt = model.attempts_by_id.get(turn.generation_attempt_id)
    if attempt is not None:
        return _attempt_end(model, attempt)
    return None, None


def _attempt_outcome_state(model: Model, attempt: Attempt | None) -> str | None:
    if attempt is None:
        return None
    outcome = model.outcomes_by_attempt.get(attempt.generation_attempt_id)
    return None if outcome is None else outcome.terminal_state


def _turn_outcome_state(model: Model, turn: Turn) -> str | None:
    return _attempt_outcome_state(model, model.attempts_by_id.get(turn.generation_attempt_id))


def _output_band(
    model: Model, job_id: str, large_output_bytes: int
) -> str:
    value = model.output_by_job.get(job_id)
    if value is None:
        return "output.unmeasured"
    return "output.large" if value >= large_output_bytes else "output.under_large"


def _tool_band(count: int, *, settled: bool, many_tool_calls: int) -> str:
    if not settled:
        return "tools.unsettled"
    if count == 0:
        return "tools.none"
    if count < many_tool_calls:
        return "tools.some"
    return "tools.many"


def _turn_strata(
    model: Model, *, many_tool_calls: int, large_output_bytes: int
) -> dict[str, frozenset[str]]:
    strata: dict[str, set[str]] = {name: set() for name in TURN_STRATA}
    for turn in model.snapshot.turns:
        subject = turn.turn_id
        outcome = _turn_outcome_state(model, turn)
        if outcome in TERMINAL_RECORD_STATES:
            strata[f"outcome.{outcome}"].add(subject)
        else:
            strata["outcome.unsettled"].add(subject)
        attempt = model.attempts_by_id.get(turn.generation_attempt_id)
        if attempt is None:
            strata["attempt.no_row"].add(subject)
        elif attempt.attempt_number <= 1:
            strata["attempt.first"].add(subject)
        else:
            strata["attempt.retry"].add(subject)
        count = len(model.calls_by_turn.get(subject, ()))
        settled = attempt is not None and _attempt_end(model, attempt)[0] is not None
        strata[_tool_band(count, settled=settled, many_tool_calls=many_tool_calls)].add(subject)
        strata[_output_band(model, turn.generation_job_id, large_output_bytes)].add(subject)
    return {name: frozenset(subjects) for name, subjects in strata.items()}


def _attempt_strata(
    model: Model, *, many_tool_calls: int, large_output_bytes: int
) -> dict[str, frozenset[str]]:
    strata: dict[str, set[str]] = {name: set() for name in ATTEMPT_STRATA}
    for attempt in model.snapshot.attempts:
        subject = attempt.generation_attempt_id
        outcome = _attempt_outcome_state(model, attempt)
        if outcome in TERMINAL_RECORD_STATES:
            strata[f"outcome.{outcome}"].add(subject)
        else:
            strata["outcome.unsettled"].add(subject)
        strata["attempt.first" if attempt.attempt_number <= 1 else "attempt.retry"].add(subject)
        count = len(model.calls_by_attempt.get(subject, ()))
        settled = _attempt_end(model, attempt)[0] is not None
        strata[_tool_band(count, settled=settled, many_tool_calls=many_tool_calls)].add(subject)
        strata[_output_band(model, attempt.generation_job_id, large_output_bytes)].add(subject)
    return {name: frozenset(subjects) for name, subjects in strata.items()}


def _job_strata(
    model: Model, *, only_outcome_and_retry: bool, large_output_bytes: int
) -> dict[str, frozenset[str]]:
    strata: dict[str, set[str]] = {name: set() for name in JOB_STRATA}
    for job in model.snapshot.jobs:
        subject = job.generation_job_id
        state, _ = model.settled[subject]
        if state in TERMINAL_STATES:
            strata[f"job.{state}"].add(subject)
        else:
            strata["job.unsettled"].add(subject)
        count = len(model.attempts_by_job.get(subject, ()))
        if count == 0:
            strata["attempts.none"].add(subject)
        elif count == 1:
            strata["attempts.single"].add(subject)
        else:
            strata["attempts.retried"].add(subject)
        if not only_outcome_and_retry:
            strata[_output_band(model, subject, large_output_bytes)].add(subject)
    return {name: frozenset(subjects) for name, subjects in strata.items()}


def _call_strata(model: Model) -> dict[str, frozenset[str]]:
    strata: dict[str, set[str]] = {name: set() for name in CALL_STRATA}
    for call in model.snapshot.calls:
        subject = call.tool_call_id
        events = model.events_by_call.get(subject, ())
        if not events:
            strata["ledger.open"].add(subject)
        else:
            final = events[-1].state
            if final in LEDGER_TERMINAL_STATES:
                strata[f"ledger.{final}"].add(subject)
            else:
                strata["ledger.open"].add(subject)
        outcome = _attempt_outcome_state(
            model, model.attempts_by_id.get(call.generation_attempt_id)
        )
        if outcome in TERMINAL_STATES:
            strata[f"outcome.{outcome}"].add(subject)
        else:
            strata["outcome.unsettled"].add(subject)
    return {name: frozenset(subjects) for name, subjects in strata.items()}


# ---------------------------------------------------------------------------
# Dimension builders.
# ---------------------------------------------------------------------------


def _turn_elapsed(
    model: Model, *, min_samples: int, large_output_bytes: int, many_tool_calls: int
) -> dict[str, Any]:
    observations: list[Observation] = []
    bases: Counter[str] = Counter(
        {
            "turn.finished_at_us": 0,
            "attempt.ended_at_us": 0,
            "attempt_outcome.occurred_at_us": 0,
        }
    )
    for turn in model.snapshot.turns:
        if turn.turn_id in model.limit_turn_ids:
            observations.append(Observation(turn.turn_id, None, "limit_hit_censored"))
            continue
        end, basis = _turn_end(model, turn)
        if end is None or basis is None:
            observations.append(Observation(turn.turn_id, None, "no_recorded_end"))
            continue
        bases[basis] += 1
        value = end - turn.created_at_us
        if value < 0:
            observations.append(Observation(turn.turn_id, None, "inconsistent_timestamps"))
            continue
        observations.append(Observation(turn.turn_id, value))
    strata = _turn_strata(
        model,
        many_tool_calls=many_tool_calls,
        large_output_bytes=large_output_bytes,
    )
    return _dimension(
        unit="microseconds",
        definition=(
            "Turn created to its recorded end: the turn's own finished_at_us when Core wrote "
            "one, otherwise its attempt's terminal outcome, which is the recorded end of the "
            "work the turn names. No end is inferred from the current clock. Active time is "
            "a separate dimension."
        ),
        observations=observations,
        strata=strata,
        source_tables=(TURNS_TABLE, ATTEMPTS_TABLE, OUTCOMES_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        extras={"end_basis_counts": dict(sorted(bases.items()))},
        note=(
            "Settlement writes the turn's own finished_at_us from 0083 onward, so the "
            "attempt-outcome basis belongs to rows that ended before it."
        ),
    )


def _attempt_active(
    model: Model, *, min_samples: int, large_output_bytes: int, many_tool_calls: int
) -> dict[str, Any]:
    observations: list[Observation] = []
    bases: Counter[str] = Counter({"attempt.ended_at_us": 0, "attempt_outcome.occurred_at_us": 0})
    for attempt in model.snapshot.attempts:
        subject = attempt.generation_attempt_id
        if subject in model.limit_attempt_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        end, basis = _attempt_end(model, attempt)
        if end is None or basis is None:
            observations.append(Observation(subject, None, "no_recorded_end"))
            continue
        bases[basis] += 1
        value = end - attempt.started_at_us
        if value < 0:
            observations.append(Observation(subject, None, "inconsistent_timestamps"))
            continue
        observations.append(Observation(subject, value))
    return _dimension(
        unit="microseconds",
        definition=(
            "Generation attempt started to its recorded end. ended_at_us is used when written; "
            "the attempt's terminal outcome occurred_at_us otherwise."
        ),
        observations=observations,
        strata=_attempt_strata(
            model,
            many_tool_calls=many_tool_calls,
            large_output_bytes=large_output_bytes,
        ),
        source_tables=(ATTEMPTS_TABLE, OUTCOMES_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        extras={"end_basis_counts": dict(sorted(bases.items()))},
        note=(
            "Settlement writes this column from 0083 onward; the outcome timestamp is the "
            "recorded terminal fact for attempts that ended before it."
        ),
    )


def _queue_wait(model: Model, *, min_samples: int) -> dict[str, Any]:
    observations: list[Observation] = []
    for job in model.snapshot.jobs:
        subject = job.generation_job_id
        if subject in model.limit_job_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        if job.started_at_us is None:
            observations.append(Observation(subject, None, "job_not_started"))
            continue
        value = job.started_at_us - job.created_at_us
        if value < 0:
            observations.append(Observation(subject, None, "inconsistent_timestamps"))
            continue
        observations.append(Observation(subject, value))
    return _dimension(
        unit="microseconds",
        definition=(
            "Time a generation job spent queued: created_at_us to started_at_us. The queue "
            "row keeps no claim timestamp, so the job's recorded start is the boundary."
        ),
        observations=observations,
        strata=_job_strata(
            model, only_outcome_and_retry=True, large_output_bytes=DEFAULT_LARGE_OUTPUT_BYTES
        ),
        source_tables=(JOBS_TABLE,),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        note=(
            "A job that never started is not included in this distribution; its recorded "
            "lifetime appears as a lower bound under censoring.unstarted_jobs. It is never "
            "reported as a zero-second queue wait."
        ),
    )


def _output_bytes(model: Model, *, min_samples: int) -> dict[str, Any]:
    observations: list[Observation] = []
    for job in model.snapshot.jobs:
        subject = job.generation_job_id
        value = model.output_by_job.get(subject)
        if value is None:
            observations.append(
                Observation(
                    subject,
                    None,
                    model.output_excluded.get(subject, "job_not_settled"),
                )
            )
        else:
            observations.append(Observation(subject, value))
    return _dimension(
        unit="bytes",
        definition=(
            "Sum of length(CAST(payload_json AS BLOB)) over the parts of every committed "
            "assistant message attributed to the generation job. The canonical stored "
            "payload is counted, not the model's text alone."
        ),
        observations=observations,
        strata=_job_strata(
            model, only_outcome_and_retry=True, large_output_bytes=DEFAULT_LARGE_OUTPUT_BYTES
        ),
        source_tables=(MESSAGES_TABLE, PARTS_TABLE, JOBS_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        extras={
            "zero_is_observed": (
                "A committed assistant message with no parts is reported as 0 bytes. A job "
                "with no committed assistant message is excluded as missing, never as 0."
            )
        },
        note=(
            "Attribution is job-level: a message records its job, not its attempt, so a "
            "retried job's output is counted once, against the job."
        ),
    )


def _tool_calls_per_turn(
    model: Model, *, min_samples: int, large_output_bytes: int, many_tool_calls: int
) -> dict[str, Any]:
    observations: list[Observation] = []
    for turn in model.snapshot.turns:
        subject = turn.turn_id
        if subject in model.limit_turn_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        attempt = model.attempts_by_id.get(turn.generation_attempt_id)
        if attempt is None:
            observations.append(Observation(subject, None, "no_attempt_row"))
            continue
        if _attempt_end(model, attempt)[0] is None:
            observations.append(Observation(subject, None, "attempt_unsettled"))
            continue
        observations.append(Observation(subject, len(model.calls_by_turn.get(subject, ()))))
    return _dimension(
        unit="calls",
        definition=(
            "Count of tool-call rows whose turn_id is this turn. An unsettled attempt's "
            "count is a lower bound, so it is excluded rather than reported."
        ),
        observations=observations,
        strata=_turn_strata(
            model,
            many_tool_calls=many_tool_calls,
            large_output_bytes=large_output_bytes,
        ),
        source_tables=(TURNS_TABLE, CALLS_TABLE, ATTEMPTS_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        extras={
            "zero_is_observed": (
                "A settled turn with no call rows is a genuine observed zero. Current Core "
                "opens a turn only when a provider tool call is recorded, so in production "
                "the zero stratum is expected to be empty by construction, not missing."
            )
        },
    )


def _tool_calls_per_attempt(
    model: Model, *, min_samples: int, large_output_bytes: int, many_tool_calls: int
) -> dict[str, Any]:
    observations: list[Observation] = []
    for attempt in model.snapshot.attempts:
        subject = attempt.generation_attempt_id
        if subject in model.limit_attempt_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        if _attempt_end(model, attempt)[0] is None:
            observations.append(Observation(subject, None, "attempt_unsettled"))
            continue
        observations.append(Observation(subject, len(model.calls_by_attempt.get(subject, ()))))
    return _dimension(
        unit="calls",
        definition=(
            "Count of tool-call rows for the attempt. Unlike the per-turn view this covers "
            "every attempt, including attempts that recorded no call at all."
        ),
        observations=observations,
        strata=_attempt_strata(
            model,
            many_tool_calls=many_tool_calls,
            large_output_bytes=large_output_bytes,
        ),
        source_tables=(ATTEMPTS_TABLE, CALLS_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        extras={
            "zero_is_observed": (
                "An attempt with no call rows is a genuine observed zero; an unsettled "
                "attempt's count is a lower bound and is excluded."
            )
        },
    )


def _tool_call_duration(model: Model, *, min_samples: int) -> dict[str, Any]:
    observations: list[Observation] = []
    for call in model.snapshot.calls:
        subject = call.tool_call_id
        if (
            call.generation_attempt_id in model.limit_attempt_ids
            or call.generation_job_id in model.limit_job_ids
        ):
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        events = model.events_by_call.get(subject, ())
        if not events:
            observations.append(Observation(subject, None, "no_lifecycle_events"))
            continue
        final = events[-1].state
        if final in LEDGER_OBSERVED_END_STATES:
            value = events[-1].occurred_at_us - events[0].occurred_at_us
            if value < 0:
                observations.append(Observation(subject, None, "inconsistent_timestamps"))
                continue
            observations.append(Observation(subject, value))
            continue
        if final == "outcome_unknown":
            observations.append(Observation(subject, None, "outcome_unknown"))
            continue
        observations.append(Observation(subject, None, "open_tool_call"))
    return _dimension(
        unit="microseconds",
        definition=(
            "First to terminal occurred_at_us in the tool-call lifecycle ledger. This spans "
            "proposal, policy and execution, not execution alone."
        ),
        observations=observations,
        strata=_call_strata(model),
        source_tables=(CALLS_TABLE, LIFECYCLE_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        note=(
            "outcome_unknown is terminal but its recorded time is not an observed end, so it "
            "is censored rather than measured."
        ),
    )


def _attempts_per_job(model: Model, *, min_samples: int) -> dict[str, Any]:
    observations: list[Observation] = []
    for job in model.snapshot.jobs:
        subject = job.generation_job_id
        if subject in model.limit_job_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        state, _ = model.settled[subject]
        if state is None:
            observations.append(Observation(subject, None, "job_not_settled"))
            continue
        observations.append(Observation(subject, len(model.attempts_by_job.get(subject, ()))))
    return _dimension(
        unit="attempts",
        definition=(
            "Attempt rows per generation job. A retried job has more than one; a job that "
            "failed before starting has a genuine observed zero."
        ),
        observations=observations,
        strata=_job_strata(
            model, only_outcome_and_retry=True, large_output_bytes=DEFAULT_LARGE_OUTPUT_BYTES
        ),
        source_tables=(JOBS_TABLE, ATTEMPTS_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        note="Only jobs with a recorded retry-aware terminal outcome are counted.",
    )


def _turns_per_job(model: Model, *, min_samples: int) -> dict[str, Any]:
    observations: list[Observation] = []
    for job in model.snapshot.jobs:
        subject = job.generation_job_id
        if subject in model.limit_job_ids:
            observations.append(Observation(subject, None, "limit_hit_censored"))
            continue
        state, _ = model.settled[subject]
        if state is None:
            observations.append(Observation(subject, None, "job_not_settled"))
            continue
        observations.append(Observation(subject, len(model.turns_by_job.get(subject, ()))))
    return _dimension(
        unit="turns",
        definition="Turn rows per generation job. At most one turn exists per attempt.",
        observations=observations,
        strata=_job_strata(
            model, only_outcome_and_retry=True, large_output_bytes=DEFAULT_LARGE_OUTPUT_BYTES
        ),
        source_tables=(JOBS_TABLE, TURNS_TABLE),
        missing_tables=model.snapshot.missing_tables,
        min_samples=min_samples,
        note=(
            "Every attempt that reached a provider opens exactly one turn, so a text-only "
            "generation reports one turn with no steps. An attempt that never started opens "
            "none, and a job with no started attempt legitimately reports zero turns."
        ),
    )


# ---------------------------------------------------------------------------
# Concurrency, censoring and the rest of the report.
# ---------------------------------------------------------------------------


def _concurrency(model: Model) -> dict[str, Any]:
    intervals: list[tuple[int, int, str]] = []
    open_attempts = 0
    inconsistent = 0
    for attempt in model.snapshot.attempts:
        end, _ = _attempt_end(model, attempt)
        if end is None:
            open_attempts += 1
            continue
        if end < attempt.started_at_us:
            inconsistent += 1
            continue
        intervals.append((attempt.started_at_us, end, attempt.generation_attempt_id))

    events: list[tuple[int, int, str]] = []
    for start, end, subject in intervals:
        events.append((start, 1, subject))
        events.append((end, 0, subject))
    # Ends sort before starts at the same timestamp: a half-open interval that
    # ends exactly when another begins is not an overlap.
    events.sort(key=lambda event: (event[0], event[1]))
    active: set[str] = set()
    overlapping: set[str] = set()
    pairs = 0
    maximum = 0
    maximum_at: list[int] = []
    for moment, kind, subject in events:
        if kind == 0:
            active.discard(subject)
            continue
        pairs += len(active)
        if active:
            overlapping.add(subject)
            overlapping.update(active)
        active.add(subject)
        if len(active) > maximum:
            maximum = len(active)
            maximum_at = [moment]
        elif len(active) == maximum and maximum > 0:
            maximum_at.append(moment)

    return {
        "unit": "generation attempts",
        "basis": (
            "Half-open [started_at_us, recorded end) execution windows of settled attempts in "
            "the report scope. Limit-hit attempts are included: they occupied the runtime "
            "until settlement even though their workload is censored."
        ),
        "settled_attempts_considered": len(intervals),
        "open_attempts_excluded": open_attempts,
        "inconsistent_intervals_excluded": inconsistent,
        "max_concurrent_attempts": maximum,
        "max_concurrency_at_us": sorted(set(maximum_at))[:10],
        "overlapping_attempt_pairs": pairs,
        "attempts_with_overlap": len(overlapping),
        "note": (
            "The plan asks for overlapping turn intervals. A turn now exists for every "
            "attempt that reached a provider, and its window is the attempt's own by "
            "construction (the turn is opened at the attempt's start and settled with its "
            "end), so these attempt windows are those turn windows -- and they also name "
            "the claimed attempts a turn does not cover."
        ),
    }


def _last_recorded_for_attempt(model: Model, attempt: Attempt) -> int:
    moments = [attempt.started_at_us]
    job = model.jobs_by_id.get(attempt.generation_job_id)
    if job is not None:
        moments.append(job.updated_at_us)
        if job.heartbeat_at_us is not None:
            moments.append(job.heartbeat_at_us)
    for turn in model.turns_by_attempt.get(attempt.generation_attempt_id, ()):
        moments.append(turn.updated_at_us)
    for call in model.calls_by_attempt.get(attempt.generation_attempt_id, ()):
        for event in model.events_by_call.get(call.tool_call_id, ()):
            moments.append(event.occurred_at_us)
    return max(moments)


def _censoring(model: Model) -> dict[str, Any]:
    open_attempts = []
    for attempt in model.snapshot.attempts:
        if _attempt_end(model, attempt)[0] is not None:
            continue
        last = _last_recorded_for_attempt(model, attempt)
        open_attempts.append(
            {
                "attempt_id": attempt.generation_attempt_id,
                "lower_bound_active_us": max(0, last - attempt.started_at_us),
            }
        )

    unstarted_jobs = [
        {
            "job_id": job.generation_job_id,
            "lower_bound_queue_wait_us": max(0, job.updated_at_us - job.created_at_us),
        }
        for job in model.snapshot.jobs
        if job.started_at_us is None
    ]

    unsettled_turns = []
    for turn in model.snapshot.turns:
        if _turn_end(model, turn)[0] is not None:
            continue
        last = turn.updated_at_us
        turn_attempt = model.attempts_by_id.get(turn.generation_attempt_id)
        if turn_attempt is not None:
            last = max(last, _last_recorded_for_attempt(model, turn_attempt))
        unsettled_turns.append(
            {
                "turn_id": turn.turn_id,
                "lower_bound_elapsed_us": max(0, last - turn.created_at_us),
            }
        )

    open_calls = []
    for call in model.snapshot.calls:
        events = model.events_by_call.get(call.tool_call_id, ())
        if events and events[-1].state in LEDGER_OBSERVED_END_STATES:
            continue
        lower = 0 if not events else max(0, events[-1].occurred_at_us - events[0].occurred_at_us)
        open_calls.append(
            {
                "tool_call_id": call.tool_call_id,
                "ledger_state": events[-1].state if events else "open",
                "lower_bound_duration_us": lower,
            }
        )

    def capped(cases: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "count": len(cases),
            "cases": cases[:CENSORED_CASES_REPORTED],
            "truncated": len(cases) > CENSORED_CASES_REPORTED,
        }

    return {
        "policy": (
            "An observation whose end is not recorded is never reported as a duration. It is "
            "excluded from the distribution and listed here with a recorded lower bound: the "
            "work needed at least that much, not exactly that much."
        ),
        "open_attempts": capped(open_attempts),
        "unstarted_jobs": capped(unstarted_jobs),
        "unsettled_turns": capped(unsettled_turns),
        "tool_calls_without_recorded_end": capped(open_calls),
        "limit_hit_runs": {
            "count": len(model.limit_cases),
            "note": "See limit_hits. These are censored observations of required work.",
        },
    }


def _limit_hits(model: Model) -> dict[str, Any]:
    codes = sorted(
        {
            entry["code"]
            for case in model.limit_cases
            for entry in case["codes"]
        }
    )
    return {
        "definition": (
            "A run cut off by a recorded limit. It proves the work needed at least what was "
            "observed, never how much it needed."
        ),
        "detection": (
            "Lexical match on recorded generation-job, job-status-projection, attempt-outcome, "
            "tool-call, tool-ledger and queued-submission codes containing one of "
            + ", ".join(repr(marker) for marker in LIMIT_CODE_MARKERS)
            + ". Core writes no ceiling-hit code today, so a case is evidence of a code, not "
            "of which ceiling it names. Cases with no job or attempt identity are not "
            "classified."
        ),
        "count": len(model.limit_cases),
        "codes": codes,
        "affected_jobs": sorted(model.limit_job_ids),
        "affected_attempts": sorted(model.limit_attempt_ids),
        "affected_turns": sorted(model.limit_turn_ids),
        "excluded_from_completed_distributions": True,
        "cases": model.limit_cases[:CENSORED_CASES_REPORTED],
        "truncated": len(model.limit_cases) > CENSORED_CASES_REPORTED,
    }


def _counts(values: Collection[str | None]) -> dict[str, int]:
    return dict(sorted(Counter(value for value in values if value is not None).items()))


def _recorded_terminal_states(model: Model) -> dict[str, Any]:
    final_ledger: list[str] = []
    for call in model.snapshot.calls:
        events = model.events_by_call.get(call.tool_call_id, ())
        if not events:
            final_ledger.append("open")
        elif events[-1].state in LEDGER_TERMINAL_STATES:
            final_ledger.append(events[-1].state)
        else:
            final_ledger.append("open")
    return {
        "turn_rows": _counts([turn.state for turn in model.snapshot.turns]),
        "generation_job_rows": _counts([job.state for job in model.snapshot.jobs]),
        "generation_job_status_projections": _counts(
            [projection.state for projection in model.snapshot.projections]
        ),
        "generation_attempt_rows": _counts(
            [attempt.state for attempt in model.snapshot.attempts]
        ),
        "attempt_outcomes": _counts(
            [outcome.terminal_state for outcome in model.snapshot.outcomes]
        ),
        "queued_submissions": _counts([submission.state for submission in model.snapshot.queue]),
        "tool_call_rows": _counts([call.state for call in model.snapshot.calls]),
        "tool_call_ledger_final": _counts(final_ledger),
        "generation_job_error_codes": _counts(
            [job.sanitized_error_code for job in model.snapshot.jobs]
        ),
        "job_status_projection_error_codes": _counts(
            [projection.sanitized_error_code for projection in model.snapshot.projections]
        ),
        "attempt_outcome_error_codes": _counts(
            [outcome.sanitized_error_code for outcome in model.snapshot.outcomes]
        ),
        "queued_submission_error_codes": _counts(
            [submission.sanitized_error_code for submission in model.snapshot.queue]
        ),
        "tool_call_failure_codes": _counts([call.failure_code for call in model.snapshot.calls]),
        "tool_lifecycle_reason_codes": _counts(
            [event.reason_code for event in model.snapshot.lifecycle]
        ),
    }


def _coverage(model: Model) -> dict[str, Any]:
    snapshot = model.snapshot
    turn_attempts = {turn.generation_attempt_id for turn in snapshot.turns}
    conversations = {turn.conversation_id for turn in snapshot.turns}
    conversations.update(job.conversation_id for job in snapshot.jobs)
    conversations.update(call.conversation_id for call in snapshot.calls)
    conversations.update(submission.conversation_id for submission in snapshot.queue)
    return {
        "turns": len(snapshot.turns),
        "generation_jobs": len(snapshot.jobs),
        "generation_job_status_projections": len(snapshot.projections),
        "generation_attempts": len(snapshot.attempts),
        "attempt_outcomes": len(snapshot.outcomes),
        "assistant_messages": len(snapshot.messages),
        "assistant_message_parts": sum(message.part_count for message in snapshot.messages),
        "tombstoned_assistant_messages": sum(
            1 for message in snapshot.messages if message.tombstoned_at_us is not None
        ),
        "tool_calls": len(snapshot.calls),
        "tool_lifecycle_events": len(snapshot.lifecycle),
        "queued_submissions": len(snapshot.queue),
        "distinct_conversations": len(conversations),
        "attempts_with_turn": len(turn_attempts),
        "attempts_without_turn": sum(
            1 for attempt in snapshot.attempts if attempt.generation_attempt_id not in turn_attempts
        ),
        "job_settlement_basis": dict(
            sorted(Counter(basis for _, basis in model.settled.values() if basis is not None).items())
        ),
        "missing_tables": list(snapshot.missing_tables),
        "present_table_count": len(snapshot.present_tables),
        "notes": [
            "Every count is a row count in the report scope, not an estimate.",
            (
                "A turn row is created only when a provider tool call is recorded; attempt "
                "counts cover every claimed generation."
            ),
            (
                "Turn, attempt and job terminal states are recorded on different layers and "
                "are reported separately; the settled outcome uses the retry-aware projection "
                "first."
            ),
        ],
    }


def _retries(model: Model) -> dict[str, Any]:
    return {
        "generation_jobs": len(model.snapshot.jobs),
        "generation_attempts": len(model.snapshot.attempts),
        "jobs_with_retry": sum(
            1
            for job in model.snapshot.jobs
            if len(model.attempts_by_job.get(job.generation_job_id, ())) > 1
        ),
        "retry_attempts": sum(
            1 for attempt in model.snapshot.attempts if attempt.attempt_number > 1
        ),
        "outcomes_marked_retryable": sum(
            1 for outcome in model.snapshot.outcomes if outcome.retryable
        ),
        "jobs_without_attempt": sum(
            1
            for job in model.snapshot.jobs
            if not model.attempts_by_job.get(job.generation_job_id)
        ),
    }


def _unmeasured(dimensions: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = [
        {
            "dimension": "memory",
            "unit": "bytes",
            "reason_code": "not_recorded_by_core",
            "why": (
                "No column, ledger row or telemetry in the workspace schema records RSS, peak "
                "or working-set memory for a turn, attempt or tool call. Deriving it from "
                "elapsed time or tokens would be an invention."
            ),
        },
        {
            "dimension": "cpu",
            "unit": "microseconds",
            "reason_code": "not_recorded_by_core",
            "why": (
                "No CPU-time value is recorded for any chat row. Wall time is not CPU time "
                "and is not substituted for it."
            ),
        },
        {
            "dimension": "child_process_count",
            "unit": "count",
            "reason_code": "not_recorded_by_core",
            "why": (
                "No column, ledger row or telemetry records child processes spawned by a "
                "generation or tool call."
            ),
        },
        {
            "dimension": "context_size",
            "unit": "bytes_or_tokens",
            "reason_code": "not_recorded_by_core",
            "why": (
                "The request manifest stores message identities and digests, not the byte or "
                "token size of the model-visible context. The plan's large-context stratum "
                "cannot be measured from the current data."
            ),
        },
    ]
    for name, dimension in dimensions.items():
        status = dimension.get("status")
        if status == "unmeasured":
            entries.append(
                {
                    "dimension": name,
                    "reason_code": "schema_missing",
                    "why": dimension.get("note"),
                }
            )
        elif status == "no_observations":
            entries.append(
                {
                    "dimension": name,
                    "reason_code": "no_observations_in_scope",
                    "why": dimension.get("note"),
                }
            )
    return entries


def _gaps(model: Model, dimensions: Mapping[str, Mapping[str, Any]], min_samples: int) -> list[str]:
    gaps = [
        (
            "A turn is opened for every attempt that reached a provider, so turn-level "
            "dimensions cover every started generation. A claimed attempt that never started "
            "has no turn and no end, so it is outside both turn and active-time dimensions; "
            "settlement writes a turn's end but deliberately creates no turn."
        ),
        (
            "Attempts and turns that ended before settlement existed have no recorded end of "
            "their own; the report falls back to the attempt outcome and counts which basis it "
            "used, so the fallback stays visible rather than being read as a missing column."
        ),
        (
            "Output size is job-level: a message records its job, not its attempt, so a "
            "retried job's output is attributed once, to the job."
        ),
        (
            "A partial (failed or interrupted) message's bytes are what was committed before "
            "the interruption, not the output size the work would have produced."
        ),
        (
            "Provider token usage, route and model are not extracted. Usage is recorded in "
            "omnivia_provider_invocations.usage_json and route identities on the job row, but "
            "this first report neither parses nor reports them; that is a scope limit, not a "
            "measurement."
        ),
        (
            "Device, OS, Core/Platform build versions and the contract digest are not recorded "
            "in the workspace database; only the schema and SQLite versions are reported."
        ),
        (
            "Delegation and background-continuation strata are deferred by the plan until such "
            "runs exist; nothing in this report distinguishes them."
        ),
        (
            "No ceiling and no enforcement evidence are proposed. Choosing a number is the "
            "plan's later step and belongs to the runtime owner, not to the extractor."
        ),
        (
            "SQLite may create its -wal and -shm sidecars next to a live WAL-mode database "
            "while a read-only connection takes a snapshot; the database file itself is not "
            "written."
        ),
    ]
    underpowered = [
        name
        for name, dimension in dimensions.items()
        if dimension.get("status") == "insufficient_samples"
    ]
    if underpowered:
        gaps.append(
            f"{len(underpowered)} dimension(s) had fewer than {min_samples} observations and "
            "report no percentile: " + ", ".join(sorted(underpowered)) + "."
        )
    return gaps


# ---------------------------------------------------------------------------
# Report assembly and CLI.
# ---------------------------------------------------------------------------


def _dimensions(
    model: Model,
    *,
    min_samples: int,
    large_output_bytes: int,
    many_tool_calls: int,
) -> dict[str, dict[str, Any]]:
    return {
        "turn_elapsed_us": _turn_elapsed(
            model,
            min_samples=min_samples,
            large_output_bytes=large_output_bytes,
            many_tool_calls=many_tool_calls,
        ),
        "attempt_active_us": _attempt_active(
            model,
            min_samples=min_samples,
            large_output_bytes=large_output_bytes,
            many_tool_calls=many_tool_calls,
        ),
        "queue_wait_us": _queue_wait(model, min_samples=min_samples),
        "output_bytes": _output_bytes(model, min_samples=min_samples),
        "tool_calls_per_turn": _tool_calls_per_turn(
            model,
            min_samples=min_samples,
            large_output_bytes=large_output_bytes,
            many_tool_calls=many_tool_calls,
        ),
        "tool_calls_per_attempt": _tool_calls_per_attempt(
            model,
            min_samples=min_samples,
            large_output_bytes=large_output_bytes,
            many_tool_calls=many_tool_calls,
        ),
        "tool_call_duration_us": _tool_call_duration(model, min_samples=min_samples),
        "attempts_per_job": _attempts_per_job(model, min_samples=min_samples),
        "turns_per_job": _turns_per_job(model, min_samples=min_samples),
    }


def _validate_parameters(
    *,
    min_samples: int,
    large_output_bytes: int,
    many_tool_calls: int,
) -> None:
    if min_samples < 1:
        raise MeasurementError("--min-samples must be at least 1")
    if large_output_bytes < 0:
        raise MeasurementError("--large-output-bytes must not be negative")
    if many_tool_calls < 1:
        raise MeasurementError("--many-tool-calls must be at least 1")


def extract_a4_report(
    database: Path | str,
    *,
    workspace_id: str | None = None,
    conversation_id: str | None = None,
    min_samples: int = MIN_SAMPLES_FOR_DISTRIBUTION,
    large_output_bytes: int = DEFAULT_LARGE_OUTPUT_BYTES,
    many_tool_calls: int = DEFAULT_MANY_TOOL_CALLS,
    generated_at_us: int | None = None,
) -> dict[str, Any]:
    """Read one workspace database and return the A4 measurement report.

    The database is opened read-only; this function has no write path. See the
    module docstring for what each dimension measures and what it deliberately
    leaves unmeasured.
    """
    _validate_parameters(
        min_samples=min_samples,
        large_output_bytes=large_output_bytes,
        many_tool_calls=many_tool_calls,
    )
    database_path = Path(database)
    generated = time.time_ns() // 1_000 if generated_at_us is None else int(generated_at_us)

    try:
        with open_read_only(database_path) as connection:
            in_transaction = False
            try:
                connection.execute("BEGIN")
                in_transaction = True
                snapshot = _load_snapshot(
                    connection,
                    requested_workspace_id=workspace_id,
                    conversation_id=conversation_id,
                )
            finally:
                if in_transaction:
                    try:
                        connection.execute("ROLLBACK")
                    except sqlite3.DatabaseError:
                        # The snapshot already failed; a rollback error on a
                        # read-only connection must not mask the real reason.
                        pass
    except sqlite3.DatabaseError as error:
        raise MeasurementError(
            f"cannot read {database_path} read-only: {error}"
        ) from error

    model = _build_model(snapshot)
    dimensions = _dimensions(
        model,
        min_samples=min_samples,
        large_output_bytes=large_output_bytes,
        many_tool_calls=many_tool_calls,
    )

    return {
        "report": REPORT_KIND,
        "report_version": REPORT_VERSION,
        "generated_at_us": generated,
        "source": {
            "database": database_path.name,
            "read_only": True,
            "open_mode": "file:...?mode=ro with PRAGMA query_only=ON",
            "sqlite_version": sqlite3.sqlite_version,
            "schema_user_version": snapshot.schema_user_version,
            "snapshot": "one read transaction",
        },
        "scope": {
            "workspace_id": snapshot.workspace_id,
            "conversation_id": conversation_id,
        },
        "parameters": {
            "min_samples_for_distribution": min_samples,
            "large_output_bytes": large_output_bytes,
            "many_tool_calls_threshold": many_tool_calls,
            "percentile_method": PERCENTILE_METHOD,
            "outliers_reported": OUTLIERS_REPORTED,
            "bands_note": (
                "large_output_bytes and many_tool_calls_threshold are display bands, not "
                "policy ceilings; the plan defines none."
            ),
        },
        "coverage": _coverage(model),
        "recorded_terminal_states": _recorded_terminal_states(model),
        "dimensions": dimensions,
        "retries": _retries(model),
        "concurrency": _concurrency(model),
        "limit_hits": _limit_hits(model),
        "censoring": _censoring(model),
        "gaps": _gaps(model, dimensions, min_samples),
        "unmeasured": _unmeasured(dimensions),
    }


def render_report(report: Mapping[str, Any]) -> str:
    """The canonical JSON text of a report."""
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m omnivia_core_runtime.measurement.a4",
        description=(
            "Read a workspace.sqlite read-only and emit the A4 measurement report as JSON "
            "on stdout."
        ),
    )
    parser.add_argument("--database", required=True, type=Path, help="workspace.sqlite path")
    parser.add_argument("--workspace-id", default=None, help="restrict to one workspace")
    parser.add_argument("--conversation-id", default=None, help="restrict to one conversation")
    parser.add_argument(
        "--min-samples",
        type=int,
        default=MIN_SAMPLES_FOR_DISTRIBUTION,
        help="observations required before a percentile is reported (default: 5)",
    )
    parser.add_argument(
        "--large-output-bytes",
        type=int,
        default=DEFAULT_LARGE_OUTPUT_BYTES,
        help="display band for the large-output stratum (default: 32768)",
    )
    parser.add_argument(
        "--many-tool-calls",
        type=int,
        default=DEFAULT_MANY_TOOL_CALLS,
        help="display band for the many-tool-calls stratum (default: 4)",
    )
    parser.add_argument(
        "--generated-at-us",
        type=int,
        default=None,
        help="override the report timestamp, for a reproducible report",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        report = extract_a4_report(
            arguments.database,
            workspace_id=arguments.workspace_id,
            conversation_id=arguments.conversation_id,
            min_samples=arguments.min_samples,
            large_output_bytes=arguments.large_output_bytes,
            many_tool_calls=arguments.many_tool_calls,
            generated_at_us=arguments.generated_at_us,
        )
    except MeasurementError as error:
        print(f"a4-measurement: {error}", file=sys.stderr)
        return 2
    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
