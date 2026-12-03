"""Durable deterministic budget/deadline enforcement for the candidate summary policy.

Applies to exactly the Runs bound to the candidate policy
(:func:`workspace_summary_workflow.workspace_summary_candidate_policy_digest`). Whether a Run
is budgeted is read from its stored binding, never passed in, so no caller can opt a
candidate Run out. A v1 Run is untouched: its policy enforces no ceiling and says so.

**Window.** The first reservation of the Run freezes its first-dispatch wall instant, the
deadline 300,000 ms later, and this process's clock continuity identity with a monotonic
anchor (migration 0108). Every later check needs the same continuity identity: a restart or
another process cannot measure the elapsed time, so it is refused `clock_continuity_lost`
rather than reset or inferred from a wall clock. Within the process the window is expired
once monotonic elapsed time reaches it, the monotonic clock reads behind its anchor, or the
wall clock reaches the frozen deadline: a backward wall clock never extends the window and
a forward one can only shorten it. The deadline instant itself is expired.

**Attempts.** Keyed by the runtime attempt; an exact replay returns the stored ordinal and
consumes nothing, a different Run/step for it is `budget_conflict`, ordinals are contiguous
and the ninth is `attempts_exhausted`. Reserved in the caller's fenced transaction that
holds the shared slot and enters the execution, so nothing exists without the others.

**Content.** One observation per reserved attempt and producer source, by digest and
encoded UTF-8 length, sharing one 262,144-byte allowance with every other attempt of the
Run; the total is re-proved by migration 0108 inside the writer lock. An overrun or an
observation after the window stores metadata only and admits nothing.

**Expiry is a checkpoint refusal, not cancellation.** A refused checkpoint stops further
effects and records an idempotent 0025 stop *intent* under Core's internal `core-service`
audit principal (the trigger dispatcher's pattern), naming the exact Run and the attempt
that observed it, once the limit is re-proved from the stored accounting and the clock
inside that fence (the content byte boundary included). That intent is not a settlement, a
cancellation or a termination: the Run, its attempt and the slot stay unsettled and held.
Its one settlement is :mod:`summary_stop_settlement`, after every entered execution proved
its exit, under the lineage migration 0109 admits. `workflow.control` cancel still cannot
settle it (0036/0109 refuse that lineage), so a user cancel over it rolls back. Code that
never returns to a checkpoint is not preempted (no watchdog or subprocess termination exists
here). Tokens: the deterministic route has no provider, so no usage is recorded or implied.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from omnivia_core.contracts.v1 import ATTEMPT_STATUS_RUNNING, RUN_TERMINAL_STATUSES
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.scheduled_run_profile import SCHEDULED_RUN_V2
from omnivia_core_runtime.service.workspace_summary_workflow import (
    workspace_summary_candidate_policy_digest,
)
from omnivia_core_runtime.storage import summary_execution_budget as rows
from omnivia_core_runtime.storage.agent_runtime import read_run
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    read_run_stop_requests,
    read_unsettled_stop_request,
    transaction_local_stop_writer,
)
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    read_runtime_definition_binding,
)

REASON_WINDOW_EXPIRED: Final = "execution_window_expired"
REASON_CONTINUITY_LOST: Final = "clock_continuity_lost"
REASON_ATTEMPTS_EXHAUSTED: Final = "attempts_exhausted"
REASON_CONTENT_EXCEEDED: Final = "content_budget_exceeded"
REASON_BUDGET_CONFLICT: Final = "budget_conflict"
REASON_NOT_RESERVED: Final = "budget_not_reserved"
REASON_NOT_ADMITTED: Final = "content_not_admitted"
REASON_EXECUTION_IN_PROGRESS: Final = "execution_in_progress"
REASON_OBSERVATION_CONFLICT: Final = "observation_conflict"
REASON_PRODUCER_NOT_LIVE: Final = "producer_not_live"
REASON_STOP_UNPROVEN: Final = "stop_reason_unproven"
#: The refusals after which this Run can make no further effect, so a stop is requested.
STOP_REASONS: Final = frozenset(
    {
        REASON_WINDOW_EXPIRED,
        REASON_CONTINUITY_LOST,
        REASON_ATTEMPTS_EXHAUSTED,
        REASON_CONTENT_EXCEEDED,
    }
)

#: Core's internal audit principal, as the trigger dispatcher, ingestion and import write.
AUDIT_PRINCIPAL: Final = "core-service"
AUDIT_OPERATION: Final = "summary.execution.budget"

LIMITS: Final = SCHEDULED_RUN_V2.run
_NS_PER_MS: Final = 1_000_000


class BudgetRefused(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _wall_us() -> int:
    return time.time_ns() // 1000


@dataclass(frozen=True, slots=True)
class ExecutionClock:
    """The clocks one process measures a window with, and that process's identity.

    Only a clock carrying the continuity identity a budget froze may measure its elapsed
    time. :data:`PROCESS_CLOCK` mints its identity once per process.
    """

    continuity_id: str
    monotonic_ns: Callable[[], int] = field(default=time.monotonic_ns)
    wall_us: Callable[[], int] = field(default=_wall_us)


PROCESS_CLOCK: Final = ExecutionClock(continuity_id=f"clock-{secrets.token_hex(16)}")


def candidate_policy_digest() -> str:
    return workspace_summary_candidate_policy_digest()


def is_budgeted(connection: sqlite3.Connection, *, workspace_id: str, run_id: str) -> bool:
    """Whether the Run's stored binding names the candidate policy."""
    stored = read_runtime_definition_binding(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    return (
        stored is not None
        and stored.binding.get("effectivePolicyDigest") == candidate_policy_digest()
    )


def _budget(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> rows.ExecutionBudget:
    budget = rows.read_budget(connection, workspace_id=workspace_id, run_id=run_id)
    if budget is None:
        raise BudgetRefused(REASON_NOT_RESERVED)
    if (
        budget.policy_digest,
        budget.execution_window_ms,
        budget.attempt_limit,
        budget.content_limit_bytes,
    ) != (
        candidate_policy_digest(),
        LIMITS.execution_window_ms,
        LIMITS.generation_attempts,
        LIMITS.generated_content_bytes,
    ):
        raise BudgetRefused(REASON_BUDGET_CONFLICT)
    return budget


def _require_within(budget: rows.ExecutionBudget, clock: ExecutionClock) -> None:
    if clock.continuity_id != budget.clock_continuity_id:
        raise BudgetRefused(REASON_CONTINUITY_LOST)
    elapsed_ns = clock.monotonic_ns() - budget.monotonic_anchor_ns
    if (
        elapsed_ns < 0
        or elapsed_ns >= budget.execution_window_ms * _NS_PER_MS
        or clock.wall_us() >= budget.deadline_at_us
    ):
        raise BudgetRefused(REASON_WINDOW_EXPIRED)


def require_within_window(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    clock: ExecutionClock,
) -> None:
    """Refuse a further effect of a budgeted Run unless its window is provably open."""
    _require_within(_budget(connection, workspace_id=workspace_id, run_id=run_id), clock)


def reserve_attempt(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    run_step_id: str,
    attempt_id: str,
    service_instance_id: str,
    fencing_generation: int,
    clock: ExecutionClock,
) -> rows.AttemptReservation:
    """Reserve (or replay) this attempt, in the caller's fenced transaction.

    The caller already holds the Run's shared summary slot; the first reservation freezes
    the window. A replay of an attempt whose execution has not exited is refused, so it
    never becomes a second concurrent execution authority.
    """
    existing = rows.read_attempt(connection, workspace_id=workspace_id, attempt_id=attempt_id)
    if existing is not None and (existing.run_id, existing.run_step_id) != (
        run_id,
        run_step_id,
    ):
        raise BudgetRefused(REASON_BUDGET_CONFLICT)
    budget = rows.read_budget(connection, workspace_id=workspace_id, run_id=run_id)
    if budget is None:
        wall = clock.wall_us()
        budget = rows.ExecutionBudget(
            workspace_id=workspace_id,
            run_id=run_id,
            policy_digest=candidate_policy_digest(),
            execution_window_ms=LIMITS.execution_window_ms,
            attempt_limit=LIMITS.generation_attempts,
            content_limit_bytes=LIMITS.generated_content_bytes,
            first_dispatch_at_us=wall,
            deadline_at_us=wall + LIMITS.execution_window_ms * 1000,
            clock_continuity_id=clock.continuity_id,
            monotonic_anchor_ns=clock.monotonic_ns(),
            established_by_service_instance_id=service_instance_id,
            established_under_generation=fencing_generation,
        )
        rows.append_budget(connection, budget)
    # Re-proved whether frozen just now or earlier: time read after the anchor counts too.
    _require_within(_budget(connection, workspace_id=workspace_id, run_id=run_id), clock)
    if existing is not None:
        if rows.attempt_has_unexited_entry(
            connection, workspace_id=workspace_id, attempt_id=attempt_id
        ):
            raise BudgetRefused(REASON_EXECUTION_IN_PROGRESS)
        return existing
    used = rows.count_attempts(connection, workspace_id=workspace_id, run_id=run_id)
    if used >= budget.attempt_limit:
        raise BudgetRefused(REASON_ATTEMPTS_EXHAUSTED)
    reservation = rows.AttemptReservation(
        workspace_id=workspace_id,
        attempt_id=attempt_id,
        run_id=run_id,
        run_step_id=run_step_id,
        ordinal=used + 1,
        reserved_at_us=max(clock.wall_us(), 1),
        reserved_by_service_instance_id=service_instance_id,
        reserved_under_generation=fencing_generation,
    )
    rows.append_attempt(connection, reservation)
    return reservation


def digest_of(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def observe_output(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    run_step_id: str,
    attempt_id: str,
    content: bytes,
    clock: ExecutionClock,
) -> rows.OutputObservation:
    """Record what this attempt produced and whether it is admitted; raise if it is not.

    The refusal is committed first (accounting outlives the limits), then raised. An exact
    replay returns the stored decision; other bytes under the same identity conflict.
    """
    if type(content) is not bytes or not content:
        raise ValueError("an observation needs non-empty encoded bytes")
    digest, length = digest_of(content), len(content)
    refusal: str | None = None
    with fenced_transaction(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    ):
        stored = rows.read_observation(
            connection,
            workspace_id=workspace_id,
            attempt_id=attempt_id,
            source_id=rows.SOURCE_SUMMARY_TEXT,
        )
        if stored is not None:
            if (stored.run_id, stored.run_step_id, stored.content_digest) != (
                run_id,
                run_step_id,
                digest,
            ) or stored.observed_length_bytes != length:
                raise BudgetRefused(REASON_OBSERVATION_CONFLICT)
            observation = stored
        else:
            reserved = rows.read_attempt(
                connection, workspace_id=workspace_id, attempt_id=attempt_id
            )
            if reserved is None or (reserved.run_id, reserved.run_step_id) != (
                run_id,
                run_step_id,
            ):
                raise BudgetRefused(REASON_NOT_RESERVED)
            # Admission needs the live open attempt and no pending stop (0108 re-proves it);
            # nothing is recorded for an attempt that is no longer this execution's.
            if (
                _open_attempt_id(
                    connection,
                    workspace_id=workspace_id,
                    run_id=run_id,
                    run_step_id=run_step_id,
                )
                != attempt_id
                or read_unsettled_stop_request(
                    connection, workspace_id=workspace_id, run_id=run_id
                )
                is not None
            ):
                raise BudgetRefused(REASON_PRODUCER_NOT_LIVE)
            budget = _budget(connection, workspace_id=workspace_id, run_id=run_id)
            try:
                _require_within(budget, clock)
                fits = (
                    rows.admitted_bytes(connection, workspace_id=workspace_id, run_id=run_id)
                    + length
                    <= budget.content_limit_bytes
                )
                decision = rows.DECISION_ADMITTED if fits else rows.DECISION_REFUSED_CONTENT
            except BudgetRefused:
                decision = rows.DECISION_REFUSED_WINDOW
            observation = rows.OutputObservation(
                workspace_id=workspace_id,
                attempt_id=attempt_id,
                source_id=rows.SOURCE_SUMMARY_TEXT,
                run_id=run_id,
                run_step_id=run_step_id,
                content_digest=digest,
                observed_length_bytes=length,
                admitted_length_bytes=length if decision == rows.DECISION_ADMITTED else 0,
                decision=decision,
                observed_at_us=max(clock.wall_us(), 1),
                observed_by_service_instance_id=identity.service_instance_id,
                observed_under_generation=fencing_generation,
            )
            rows.append_observation(connection, observation)
        if observation.decision != rows.DECISION_ADMITTED:
            try:
                _require_within(
                    _budget(connection, workspace_id=workspace_id, run_id=run_id), clock
                )
                refusal = (
                    REASON_CONTENT_EXCEEDED
                    if observation.decision == rows.DECISION_REFUSED_CONTENT
                    else REASON_WINDOW_EXPIRED
                )
            except BudgetRefused as refused:
                refusal = refused.reason
    if refusal is not None:
        raise BudgetRefused(refusal)
    return observation


def _open_attempt_id(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str, run_step_id: str
) -> str | None:
    run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
    for step in run.steps if run is not None else ():
        if step.run_step_id == run_step_id and step.attempts:
            last = step.attempts[-1]
            return last.attempt_id if last.status == ATTEMPT_STATUS_RUNNING else None
    return None


def require_publication(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    run_step_id: str,
    content_digest: str,
    content_length_bytes: int,
    clock: ExecutionClock,
    custody_recovery: bool,
) -> None:
    """Prove a budgeted Run may publish exactly these bytes now; nothing for a v1 Run.

    The step's current open attempt must be reserved, the window open under this process's
    continuity, and the bytes admitted for this exact Run and step: by that open attempt
    itself for new content, or (`custody_recovery`, the writer's own recovery path for bytes
    already in custody) by a reserved attempt of the same Run and step.
    """
    if not is_budgeted(connection, workspace_id=workspace_id, run_id=run_id):
        return
    budget = _budget(connection, workspace_id=workspace_id, run_id=run_id)
    attempt_id = _open_attempt_id(
        connection, workspace_id=workspace_id, run_id=run_id, run_step_id=run_step_id
    )
    current = (
        None
        if attempt_id is None
        else rows.read_attempt(connection, workspace_id=workspace_id, attempt_id=attempt_id)
    )
    if current is None or (current.run_id, current.run_step_id) != (run_id, run_step_id):
        raise BudgetRefused(REASON_NOT_RESERVED)
    _require_within(budget, clock)
    admitting = (
        [
            str(row[0])
            for row in connection.execute(
                "SELECT attempt_id FROM omnivia_summary_execution_attempts "
                "WHERE workspace_id = ? AND run_id = ? AND run_step_id = ?",
                (workspace_id, run_id, run_step_id),
            )
        ]
        if custody_recovery
        else [current.attempt_id]
    )
    for candidate in admitting:
        observation = rows.read_observation(
            connection,
            workspace_id=workspace_id,
            attempt_id=candidate,
            source_id=rows.SOURCE_SUMMARY_TEXT,
        )
        if (
            observation is not None
            and observation.decision == rows.DECISION_ADMITTED
            and (observation.run_id, observation.run_step_id) == (run_id, run_step_id)
            and observation.content_digest == content_digest
            and observation.admitted_length_bytes == content_length_bytes
        ):
            return
    raise BudgetRefused(REASON_NOT_ADMITTED)


def _stop_ids(workspace_id: str, run_id: str) -> tuple[str, str]:
    digest = hashlib.sha256(f"{workspace_id}\x1f{run_id}".encode()).hexdigest()[:48]
    return f"stop-summary-budget-{digest}", f"aud-summary-budget-{digest}"


def _proven_stop_reason(
    connection: sqlite3.Connection,
    budget: rows.ExecutionBudget,
    *,
    attempt_id: str,
    clock: ExecutionClock,
) -> str | None:
    """The limit this attempt has provably reached, in the order the checkpoints test them."""
    try:
        _require_within(budget, clock)
    except BudgetRefused as refused:
        return refused.reason
    workspace_id, run_id = budget.workspace_id, budget.run_id
    if (
        rows.read_attempt(connection, workspace_id=workspace_id, attempt_id=attempt_id) is None
        and rows.count_attempts(connection, workspace_id=workspace_id, run_id=run_id)
        >= budget.attempt_limit
    ):
        return REASON_ATTEMPTS_EXHAUSTED
    observation = rows.read_observation(
        connection,
        workspace_id=workspace_id,
        attempt_id=attempt_id,
        source_id=rows.SOURCE_SUMMARY_TEXT,
    )
    if observation is not None and observation.decision == rows.DECISION_REFUSED_CONTENT:
        return REASON_CONTENT_EXCEEDED
    return None


def request_budget_stop(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    run_step_id: str,
    attempt_id: str,
    reason: str,
    clock: ExecutionClock,
) -> RunStopRequest | None:
    """Record one idempotent stop intent for a budgeted Run that reached a limit.

    Only under the exact authority that observed the limit: the current fence, a budgeted
    Run with a frozen budget, still live, whose step's open attempt is `attempt_id`. The
    named `reason` must be the limit re-proved here from the stored budget, attempts and
    observations and the clock; anything else is refused `stop_reason_unproven`. The
    audit event is Core's own (`core-service`, an internal operation outside the
    catalogue), never a user's grant. `None` when another stop is already pending, this
    Run's budget stop was already recorded, or the authority no longer holds. Settles
    nothing (see the module's **Expiry**): the Run stays live and the slot held.
    """
    if reason not in STOP_REASONS:
        raise ValueError(f"{reason!r} is not a budget stop reason")
    stop_id, audit_ref = _stop_ids(workspace_id, run_id)
    with fenced_transaction(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    ):
        run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
        if (
            run is None
            or run.status in RUN_TERMINAL_STATUSES
            or not is_budgeted(connection, workspace_id=workspace_id, run_id=run_id)
            or rows.read_budget(connection, workspace_id=workspace_id, run_id=run_id) is None
            or _open_attempt_id(
                connection, workspace_id=workspace_id, run_id=run_id, run_step_id=run_step_id
            )
            != attempt_id
            or read_unsettled_stop_request(connection, workspace_id=workspace_id, run_id=run_id)
            is not None
            or any(
                request.stop_request_id == stop_id
                for request in read_run_stop_requests(
                    connection, workspace_id=workspace_id, run_id=run_id
                )
            )
        ):
            return None
        if (
            _proven_stop_reason(
                connection,
                _budget(connection, workspace_id=workspace_id, run_id=run_id),
                attempt_id=attempt_id,
                clock=clock,
            )
            != reason
        ):
            raise BudgetRefused(REASON_STOP_UNPROVEN)
        now = max(clock.wall_us(), 1)
        connection.execute(
            "INSERT INTO omnivia_application_audit_events "
            "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
            "correlation_id, trace_id, granted_authority_json, outcome_class, error_code, "
            "recorded_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 'succeeded', NULL, ?)",
            (
                audit_ref,
                workspace_id,
                AUDIT_PRINCIPAL,
                AUDIT_OPERATION,
                AUDIT_OPERATION,
                audit_ref,
                audit_ref,
                audit_ref,
                now,
            ),
        )
        return transaction_local_stop_writer(
            connection, workspace_id=workspace_id
        ).record_stop_intent(
            RunStopRequest(
                stop_request_id=stop_id,
                run_id=run_id,
                requested_at_us=now,
                requested_by=AUDIT_PRINCIPAL,
                reason=f"summary.{reason}",
                audit_ref=audit_ref,
            )
        )
