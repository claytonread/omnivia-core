"""Settle the deterministic summary's own budget stop once its execution provably ended.

:func:`summary_execution_budget.request_budget_stop` records a stop *intent* under Core's
internal `core-service` principal. This module is the one supported settlement of exactly
that stop: one fenced transaction that cancels the same Run under the same stop request
(never a new stop or a new Run) and settles its open runtime attempt and step, its durable
job and application attempt, and the job's terminal observation, under a settlement audit
of its own. Migration 0109 admits that terminal observation only through this lineage.

**Authority, re-proved inside the fence.** The current fence. A Run bound to exactly the
adopted summary release under the candidate policy, with its frozen budget. The Run's one
unsettled stop is its own budget stop: the derived identifier and audit reference,
`core-service`, a `summary.<limit>` reason, and its succeeded internal audit at the
request's own instant. The limit still holds: a content refusal is recorded, the attempt
allowance is spent, or (window reasons) the window is not provably open to this clock. A
user's, operator's or any other pending stop is not this module's to settle, and a v1 Run
has no budget to settle under.

**Exit, not absence.** At least one execution entered the Run and every entered execution
has its 0107 exit proof (zero entries proves nothing); the settlement instant is no earlier
than any exit, the stop request or the Run's and job's last events. An attempt the
scheduler opened but the budget refused before reservation (the ninth) entered nothing, and
it is closed without a reservation or exit being invented. No pending wait (this step has
none, and a wait's disposition is its owner's) may remain, and no effect of the Run may
still be an obligation (its effect head unresolved or branched over an `unknown`
settlement). Anything else refuses, writes nothing and leaves the slot held.

:data:`EXPECTED_REFUSALS` are the ordinary answers for a Run that is not, or not yet,
this settlement's (no own budget stop, an exit not yet proved, a Run already terminal).
Every other refusal means the Run's own budget stop meets history that should not exist.

The request's actor, instant and audit are kept; the settlement carries its own
`core-service` audit and the instant its clock read. No process or provider cleanup receipt
is written: process exit is what 0107's exit rows prove. This runs only after the
in-process call returned; nothing here interrupts a formatter that never returns.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Final

from omnivia_core.contracts.v1 import (
    ATTEMPT_STATUS_CANCELLED,
    ATTEMPT_STATUS_RUNNING,
    RUN_TERMINAL_STATUSES,
    WAIT_STATUS_PENDING,
)
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service.handlers.workflow import _cancel_durable_job
from omnivia_core_runtime.service.summary_producer_driver import is_adopted_summary_step
from omnivia_core_runtime.storage import summary_execution_budget as rows
from omnivia_core_runtime.storage.agent_runtime import (
    read_run,
    transaction_local_writer,
)
from omnivia_core_runtime.storage.runtime_stop import (
    STOP_OUTCOME_ACCEPTED,
    RunStopOutcome,
    RunStopRequest,
    read_run_effect_obligations,
    read_run_stop_outcome,
    read_unsettled_stop_request,
    transaction_local_stop_writer,
)
from omnivia_core_runtime.storage.workspace_execution_slots import unexited_entries

SETTLEMENT_OPERATION: Final = "summary.execution.budget.settlement"

REFUSED_NOT_BUDGET_STOP: Final = "not_budget_stop"
REFUSED_NOT_CANDIDATE: Final = "not_candidate"
REFUSED_RUN_TERMINAL: Final = "run_terminal"
REFUSED_REASON_UNPROVEN: Final = "stop_reason_unproven"
REFUSED_EXIT_UNPROVEN: Final = "execution_exit_unproven"
REFUSED_WAIT_UNRESOLVED: Final = "wait_unresolved"
REFUSED_EFFECTS_UNRESOLVED: Final = "effects_unresolved"
REFUSED_CLOCK_REGRESSED: Final = "clock_regressed"
REFUSED_HISTORY_INCOHERENT: Final = "history_incoherent"
EXPECTED_REFUSALS: Final = frozenset(
    {REFUSED_NOT_BUDGET_STOP, REFUSED_EXIT_UNPROVEN, REFUSED_RUN_TERMINAL}
)

_WINDOW_REASONS: Final = frozenset({budget.REASON_WINDOW_EXPIRED, budget.REASON_CONTINUITY_LOST})


class SettlementRefused(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def settlement_ids(workspace_id: str, run_id: str) -> tuple[str, str]:
    """The settlement's audit reference and its cancelled runtime event id, per Run."""
    digest = hashlib.sha256(f"{workspace_id}\x1f{run_id}".encode()).hexdigest()[:48]
    return f"aud-summary-budget-settled-{digest}", f"rtev-summary-budget-settled-{digest}"


def _latest(connection: sqlite3.Connection, sql: str, *args: object) -> int:
    row = connection.execute(sql, args).fetchone()
    return 0 if row is None or row[0] is None else int(row[0])


def _own_budget_stop(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[RunStopRequest, str]:
    """The Run's pending stop, proved to be its own budget stop, and the limit it names."""
    stop_id, audit_ref = budget._stop_ids(workspace_id, run_id)
    stop = read_unsettled_stop_request(connection, workspace_id=workspace_id, run_id=run_id)
    limit = "" if stop is None else stop.reason.removeprefix("summary.")
    if (
        stop is None
        or (stop.stop_request_id, stop.audit_ref, stop.requested_by)
        != (stop_id, audit_ref, budget.AUDIT_PRINCIPAL)
        or stop.reason != f"summary.{limit}"
        or limit not in budget.STOP_REASONS
        or connection.execute(
            "SELECT 1 FROM omnivia_application_audit_events WHERE workspace_id = ? "
            "AND audit_ref = ? AND principal_id = ? AND operation = ? AND purpose = ? "
            "AND outcome_class = 'succeeded' AND error_code IS NULL AND recorded_at_us = ?",
            (
                workspace_id,
                audit_ref,
                budget.AUDIT_PRINCIPAL,
                budget.AUDIT_OPERATION,
                budget.AUDIT_OPERATION,
                stop.requested_at_us,
            ),
        ).fetchone()
        is None
    ):
        raise SettlementRefused(REFUSED_NOT_BUDGET_STOP)
    return stop, limit


def _limit_still_holds(
    connection: sqlite3.Connection,
    frozen: rows.ExecutionBudget,
    *,
    limit: str,
    clock: budget.ExecutionClock,
) -> bool:
    if limit in _WINDOW_REASONS:
        try:
            budget._require_within(frozen, clock)
        except budget.BudgetRefused:
            return True
        return False
    workspace_id, run_id = frozen.workspace_id, frozen.run_id
    if limit == budget.REASON_ATTEMPTS_EXHAUSTED:
        return (
            rows.count_attempts(connection, workspace_id=workspace_id, run_id=run_id)
            >= frozen.attempt_limit
        )
    return (
        connection.execute(
            "SELECT 1 FROM omnivia_summary_execution_observations "
            "WHERE workspace_id = ? AND run_id = ? AND decision = ?",
            (workspace_id, run_id, rows.DECISION_REFUSED_CONTENT),
        ).fetchone()
        is not None
    )


def settle_budget_stop(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    clock: budget.ExecutionClock,
) -> RunStopOutcome:
    """Cancel the Run under its own pending budget stop, or raise :class:`SettlementRefused`.

    Idempotent: a stop this settlement already accepted returns its stored outcome and
    writes nothing. A refusal, or a failure part-way, rolls the whole transaction back.
    """
    stop_id, _ = budget._stop_ids(workspace_id, run_id)
    settlement_audit, event_id = settlement_ids(workspace_id, run_id)
    with fenced_transaction(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    ):
        stored = read_run_stop_outcome(connection, workspace_id=workspace_id, stop_request_id=stop_id)
        if stored is not None:
            if (stored.outcome, stored.audit_ref) == (STOP_OUTCOME_ACCEPTED, settlement_audit):
                return stored
            raise SettlementRefused(REFUSED_NOT_BUDGET_STOP)
        run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
        if run is None:
            raise SettlementRefused(REFUSED_NOT_BUDGET_STOP)
        if run.status in RUN_TERMINAL_STATUSES:
            raise SettlementRefused(REFUSED_RUN_TERMINAL)
        stop, limit = _own_budget_stop(connection, workspace_id=workspace_id, run_id=run_id)
        if not budget.is_budgeted(connection, workspace_id=workspace_id, run_id=run_id) or not any(
            is_adopted_summary_step(
                connection, workspace_id=workspace_id, run_id=run_id, run_step_id=step.run_step_id
            )
            for step in run.steps
        ):
            raise SettlementRefused(REFUSED_NOT_CANDIDATE)
        try:
            frozen = budget._budget(connection, workspace_id=workspace_id, run_id=run_id)
        except budget.BudgetRefused as refused:
            raise SettlementRefused(REFUSED_NOT_CANDIDATE) from refused
        if not _limit_still_holds(connection, frozen, limit=limit, clock=clock):
            raise SettlementRefused(REFUSED_REASON_UNPROVEN)
        # `None` (nothing entered) is not zero unexited.
        if unexited_entries(connection, workspace_id=workspace_id, run_id=run_id) != 0:
            raise SettlementRefused(REFUSED_EXIT_UNPROVEN)
        if any(wait.status == WAIT_STATUS_PENDING for wait in run.waits):
            raise SettlementRefused(REFUSED_WAIT_UNRESOLVED)
        if read_run_effect_obligations(connection, workspace_id=workspace_id, run_id=run_id):
            raise SettlementRefused(REFUSED_EFFECTS_UNRESOLVED)
        running = [
            (step.run_step_id, attempt.attempt_id)
            for step in run.steps
            for attempt in step.attempts
            if attempt.status == ATTEMPT_STATUS_RUNNING
        ]
        job = connection.execute(
            "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", (run.job_id,)
        ).fetchone()
        if len(running) > 1 or job is None or str(job[0]) not in ("queued", "claimed"):
            raise SettlementRefused(REFUSED_HISTORY_INCOHERENT)
        settled_at_us = clock.wall_us()
        if settled_at_us < max(
            stop.requested_at_us,
            _latest(
                connection,
                "SELECT MAX(x.exited_at_us) FROM omnivia_workspace_execution_exits x "
                "JOIN omnivia_workspace_execution_entries e ON e.workspace_id = x.workspace_id "
                "AND e.exit_token_digest = x.exit_token_digest "
                "WHERE e.workspace_id = ? AND e.run_id = ?",
                workspace_id,
                run_id,
            ),
            _latest(
                connection,
                "SELECT MAX(occurred_at_us) FROM omnivia_runtime_events "
                "WHERE workspace_id = ? AND run_id = ?",
                workspace_id,
                run_id,
            ),
            _latest(
                connection,
                "SELECT MAX(occurred_at_us) FROM omnivia_job_events "
                "WHERE workspace_id = ? AND job_id = ?",
                workspace_id,
                run.job_id,
            ),
        ):
            raise SettlementRefused(REFUSED_CLOCK_REGRESSED)
        connection.execute(
            "INSERT INTO omnivia_application_audit_events "
            "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
            "correlation_id, trace_id, granted_authority_json, outcome_class, error_code, "
            "recorded_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 'succeeded', NULL, ?)",
            (
                settlement_audit,
                workspace_id,
                budget.AUDIT_PRINCIPAL,
                SETTLEMENT_OPERATION,
                SETTLEMENT_OPERATION,
                settlement_audit,
                settlement_audit,
                settlement_audit,
                settled_at_us,
            ),
        )
        writer = transaction_local_writer(connection, workspace_id=workspace_id)
        for run_step_id, attempt_id in running:
            writer.finish_attempt(
                attempt_id=attempt_id, status=ATTEMPT_STATUS_CANCELLED, finished_at_us=settled_at_us
            )
            writer.record_step_status(
                run_step_id=run_step_id, status="cancelled", observed_at_us=settled_at_us
            )
        outcome = transaction_local_stop_writer(connection, workspace_id=workspace_id).stop_run(
            stop,
            runtime_event_id=event_id,
            occurred_at_us=settled_at_us,
            completed_at_us=settled_at_us,
            outcome_audit_ref=settlement_audit,
        )
        if outcome.outcome != STOP_OUTCOME_ACCEPTED:  # pragma: no cover - the Run is live
            raise SettlementRefused(REFUSED_HISTORY_INCOHERENT)
        _cancel_durable_job(
            connection,
            workspace_id=workspace_id,
            job_id=run.job_id,
            at_us=settled_at_us,
            reason=stop.reason,
            service_instance_id=identity.service_instance_id,
            fencing_generation=fencing_generation,
        )
        return outcome
