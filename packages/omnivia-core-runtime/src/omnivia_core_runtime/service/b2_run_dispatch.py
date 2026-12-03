"""Reserve B2's Run clock, workspace slot, and attempt before provider dispatch.

This is an available but inactive prerequisite. It has no production caller and does not
change the current observed-only Chat binding. Final B2 wiring must combine it with adapter
qualification, trustworthy input counting, token reservation, generated-content accounting,
and reconciled slot release before it may authorise an external call.

The workspace slot is the shared one (:mod:`workspace_execution_slot`, migration 0100):
a new window acquires it in this same fenced transaction before 0095 records anything,
and a later attempt needs it still held. 0095's own window and attempt rows remain
subordinate Chat accounting, and migration 0100 refuses either without the shared slot
whatever writer issues it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core.contracts.v1.semantics_runtime import is_terminal_run_status
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.storage import b2_run_dispatch
<<<<<<< HEAD
from omnivia_core_runtime.storage.workspace_execution_slots import WORKLOAD_CHAT_B2
=======
from omnivia_core_runtime.storage.projections.runtime_run_summary import (
    read_runtime_run_summary,
)
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_heads
>>>>>>> codex/core-r151-task-record

__all__ = [
    "REASON_ATTEMPTS_EXHAUSTED",
    "REASON_EFFECT_EXPOSURE_UNRESOLVED",
    "REASON_EXECUTION_WINDOW_EXPIRED",
<<<<<<< HEAD
    "REASON_WORKSPACE_SLOT_CONFLICT",
=======
    "REASON_PROVIDER_EXPOSURE_UNRESOLVED",
    "REASON_RELEASE_PRECEDES_RECONCILIATION",
    "REASON_RUN_NOT_TERMINAL",
    "REASON_TOOL_EXPOSURE_UNRESOLVED",
    "REASON_WAIT_UNRESOLVED",
>>>>>>> codex/core-r151-task-record
    "REASON_WORKSPACE_SLOT_OCCUPIED",
    "REASON_WORKSPACE_SLOT_RELEASED",
    "B2RunDispatchRefused",
    "B2RunDispatchReleaseRefused",
    "RunDispatchReservation",
    "prepare_run_dispatch",
    "release_reconciled_run_dispatch_slot",
]

REASON_ATTEMPTS_EXHAUSTED: Final = "attempts_exhausted"
REASON_EFFECT_EXPOSURE_UNRESOLVED: Final = "effect_exposure_unresolved"
REASON_EXECUTION_WINDOW_EXPIRED: Final = "execution_window_expired"
<<<<<<< HEAD
REASON_WORKSPACE_SLOT_OCCUPIED: Final = shared.REASON_WORKSPACE_SLOT_OCCUPIED
REASON_WORKSPACE_SLOT_RELEASED: Final = shared.REASON_WORKSPACE_SLOT_RELEASED
REASON_WORKSPACE_SLOT_CONFLICT: Final = shared.REASON_WORKSPACE_SLOT_CONFLICT
=======
REASON_PROVIDER_EXPOSURE_UNRESOLVED: Final = "provider_exposure_unresolved"
REASON_RELEASE_PRECEDES_RECONCILIATION: Final = "release_precedes_reconciliation"
REASON_RUN_NOT_TERMINAL: Final = "run_not_terminal"
REASON_TOOL_EXPOSURE_UNRESOLVED: Final = "tool_exposure_unresolved"
REASON_WAIT_UNRESOLVED: Final = "wait_unresolved"
REASON_WORKSPACE_SLOT_OCCUPIED: Final = "workspace_slot_occupied"
>>>>>>> codex/core-r151-task-record


class B2RunDispatchRefused(ValueError):
    """The requested dispatch cannot reserve one of B2's finite resources."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class B2RunDispatchReleaseRefused(ValueError):
    """The workspace slot cannot yet be released from durable evidence."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class RunDispatchReservation:
    window: b2_run_dispatch.RunDispatchWindow
    attempt: b2_run_dispatch.RunDispatchAttempt
    #: True only for the transaction that created the attempt reservation. Replays are
    #: reconciliation-only and must not cause another external invocation.
    newly_reserved: bool


def _positive_instant(name: str, value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, found {value!r}")
    return value


def _assert_window_identity(
    window: b2_run_dispatch.RunDispatchWindow,
    *,
    generation_job_id: str,
    policy_digest: str,
) -> None:
    if window.generation_job_id != generation_job_id or window.policy_digest != policy_digest:
        raise b2_run_dispatch.B2RunDispatchConflict(
            f"Workflow Run {window.workflow_run_id!r} already has a different immutable "
            "B2 dispatch identity"
        )


def prepare_run_dispatch(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    workflow_run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    dispatch_at_us: int,
) -> RunDispatchReservation:
    """Atomically reserve B2's one Run window, workspace slot, and next attempt.

    A crash after this commit but before an external call conservatively consumes the
    reservation. An identical replay returns ``newly_reserved=False``; it is evidence for
    reconciliation, never fresh authority to call a provider again.
    """
    dispatch_at = _positive_instant("dispatch_at_us", dispatch_at_us)
    policy_digest = f"sha256:{B2_PILOT_V1.digest()}"

    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        existing_attempt = b2_run_dispatch.read_run_dispatch_attempt(
            connection,
            workspace_id=workspace_id,
            generation_attempt_id=generation_attempt_id,
        )
        if existing_attempt is not None:
            if (
                existing_attempt.workflow_run_id != workflow_run_id
                or existing_attempt.generation_job_id != generation_job_id
            ):
                raise b2_run_dispatch.B2RunDispatchConflict(
                    f"generation attempt {generation_attempt_id!r} already belongs to a "
                    "different B2 dispatch identity"
                )
            window = b2_run_dispatch.read_run_dispatch_window(
                connection,
                workspace_id=workspace_id,
                workflow_run_id=workflow_run_id,
            )
            if window is None:  # pragma: no cover - migration 0095's foreign key
                raise b2_run_dispatch.B2RunDispatchConflict(
                    f"generation attempt {generation_attempt_id!r} has no B2 dispatch window"
                )
            _assert_window_identity(
                window,
                generation_job_id=generation_job_id,
                policy_digest=policy_digest,
            )
            return RunDispatchReservation(window, existing_attempt, False)

        window = b2_run_dispatch.read_run_dispatch_window(
            connection,
            workspace_id=workspace_id,
            workflow_run_id=workflow_run_id,
        )
        writer = b2_run_dispatch.transaction_local_writer(
            connection, workspace_id=workspace_id
        )
        if window is not None:
            _assert_window_identity(
                window,
                generation_job_id=generation_job_id,
                policy_digest=policy_digest,
            )
        try:
            if window is None:
                shared.hold_in_transaction(
                    connection,
                    workspace_id=workspace_id,
                    run_id=workflow_run_id,
                    workload_kind=WORKLOAD_CHAT_B2,
                    policy_digest=policy_digest,
                    acquired_at_us=dispatch_at,
                    service_instance_id=identity.service_instance_id,
                    fencing_generation=fencing_generation,
                )
            else:
                shared.require_held(
                    connection,
                    workspace_id=workspace_id,
                    run_id=workflow_run_id,
                    workload_kind=WORKLOAD_CHAT_B2,
                    policy_digest=policy_digest,
                )
        except shared.WorkspaceSlotRefused as refused:
            raise B2RunDispatchRefused(refused.reason) from refused
        if window is None:
            active = b2_run_dispatch.read_active_dispatch_window(
                connection, workspace_id=workspace_id
            )
            if active is not None:  # A legacy 0095 window always holds a shared slot.
                raise B2RunDispatchRefused(REASON_WORKSPACE_SLOT_OCCUPIED)
            window = writer.append_window(
                b2_run_dispatch.RunDispatchWindow(
                    workspace_id=workspace_id,
                    workflow_run_id=workflow_run_id,
                    generation_job_id=generation_job_id,
                    policy_digest=policy_digest,
                    first_dispatch_at_us=dispatch_at,
                    deadline_at_us=(
                        dispatch_at + B2_PILOT_V1.execution_window_ms * 1000
                    ),
                )
            )
        elif dispatch_at >= window.deadline_at_us:
            raise B2RunDispatchRefused(REASON_EXECUTION_WINDOW_EXPIRED)

        attempts = b2_run_dispatch.count_run_dispatch_attempts(
            connection,
            workspace_id=workspace_id,
            workflow_run_id=workflow_run_id,
        )
        if attempts >= B2_PILOT_V1.generation_attempts:
            raise B2RunDispatchRefused(REASON_ATTEMPTS_EXHAUSTED)
        attempt = writer.append_attempt(
            b2_run_dispatch.RunDispatchAttempt(
                workspace_id=workspace_id,
                workflow_run_id=workflow_run_id,
                generation_job_id=generation_job_id,
                generation_attempt_id=generation_attempt_id,
                dispatch_ordinal=attempts + 1,
                reserved_at_us=dispatch_at,
            )
        )
        return RunDispatchReservation(window, attempt, True)


def _provider_exposure_resolved(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    workflow_run_id: str,
    generation_job_id: str,
) -> bool:
    """Every reserved attempt has one observed invocation, and none bypassed B2."""
    attempts = connection.execute(
        "SELECT reserved.generation_attempt_id, COUNT(invocation.invocation_id), "
        "COUNT(usage.provider_invocation_id), "
        "SUM(CASE WHEN usage.workflow_run_id IS ? THEN 0 ELSE 1 END) "
        "FROM omnivia_b2_run_dispatch_attempts AS reserved "
        "LEFT JOIN omnivia_provider_invocations AS invocation "
        "ON invocation.workspace_id = reserved.workspace_id "
        "AND invocation.job_id = reserved.generation_job_id "
        "AND invocation.generation_attempt_id = reserved.generation_attempt_id "
        "LEFT JOIN omnivia_provider_usage_observations AS usage "
        "ON usage.workspace_id = invocation.workspace_id "
        "AND usage.provider_invocation_id = invocation.invocation_id "
        "WHERE reserved.workspace_id = ? AND reserved.workflow_run_id = ? "
        "GROUP BY reserved.generation_attempt_id",
        (workflow_run_id, workspace_id, workflow_run_id),
    ).fetchall()
    if not attempts or any(tuple(row[1:]) != (1, 1, 0) for row in attempts):
        return False
    unreserved = connection.execute(
        "SELECT 1 FROM omnivia_provider_invocations AS invocation "
        "WHERE invocation.workspace_id = ? AND invocation.job_id = ? "
        "AND NOT EXISTS (SELECT 1 FROM omnivia_b2_run_dispatch_attempts AS reserved "
        "WHERE reserved.workspace_id = invocation.workspace_id "
        "AND reserved.workflow_run_id = ? "
        "AND reserved.generation_job_id = invocation.job_id "
        "AND reserved.generation_attempt_id = invocation.generation_attempt_id) LIMIT 1",
        (workspace_id, generation_job_id, workflow_run_id),
    ).fetchone()
    return unreserved is None


def _tool_exposure_resolved(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> bool:
    rows = connection.execute(
        "SELECT call.state, call.finished_at_us, "
        "(SELECT lifecycle.state FROM omnivia_chat_tool_lifecycle_events AS lifecycle "
        "WHERE lifecycle.workspace_id = call.workspace_id "
        "AND lifecycle.tool_call_id = call.tool_call_id "
        "ORDER BY lifecycle.lifecycle_sequence DESC LIMIT 1) "
        "FROM omnivia_chat_tool_calls AS call "
        "WHERE call.workspace_id = ? AND call.generation_job_id = ?",
        (workspace_id, generation_job_id),
    ).fetchall()
    terminal_calls = {"succeeded", "failed", "denied", "cancelled"}
    resolved_heads = {"succeeded", "failed", "cancelled"}
    return all(
        str(row[0]) in terminal_calls
        and row[1] is not None
        and str(row[2]) in resolved_heads
        for row in rows
    )


def _effect_exposure_resolved(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> bool:
    intent_ids = tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT effect_intent_id FROM omnivia_runtime_effect_intents "
            "WHERE workspace_id = ? AND run_id = ? ORDER BY effect_intent_id",
            (workspace_id, workflow_run_id),
        )
    )
    return all(
        head.settled
        for head in read_effect_heads(
            connection,
            workspace_id=workspace_id,
            effect_intent_ids=intent_ids,
        ).values()
    )


def _latest_reconciliation_at_us(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    workflow_run_id: str,
    generation_job_id: str,
) -> int:
    row = connection.execute(
        "SELECT COALESCE(MAX(at_us), 0) FROM ("
        "SELECT occurred_at_us AS at_us FROM omnivia_runtime_events "
        "WHERE workspace_id = ? AND run_id = ? UNION ALL "
        "SELECT reported_at_us FROM omnivia_provider_usage_observations "
        "WHERE workspace_id = ? AND workflow_run_id = ? UNION ALL "
        "SELECT lifecycle.occurred_at_us FROM omnivia_chat_tool_lifecycle_events AS lifecycle "
        "JOIN omnivia_chat_tool_calls AS call "
        "ON call.workspace_id = lifecycle.workspace_id "
        "AND call.tool_call_id = lifecycle.tool_call_id "
        "WHERE call.workspace_id = ? AND call.generation_job_id = ? UNION ALL "
        "SELECT settled_at_us FROM omnivia_runtime_effect_settlements "
        "WHERE workspace_id = ? AND run_id = ? UNION ALL "
        "SELECT reconciled_at_us FROM omnivia_runtime_effect_reconciliations "
        "WHERE workspace_id = ? AND run_id = ?)",
        (
            workspace_id,
            workflow_run_id,
            workspace_id,
            workflow_run_id,
            workspace_id,
            generation_job_id,
            workspace_id,
            workflow_run_id,
            workspace_id,
            workflow_run_id,
        ),
    ).fetchone()
    return int(row[0])


def release_reconciled_run_dispatch_slot(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    workflow_run_id: str,
    released_at_us: int,
) -> b2_run_dispatch.RunDispatchSlotRelease:
    """Release B2's workspace slot only from complete durable reconciliation facts.

    A terminal local Run is necessary but insufficient. Every reserved provider attempt
    must have a terminal observation under this Run, every tool lifecycle and material
    effect must have a resolved head, and no Review wait may remain open. A crash between
    reservation and durable provider identity therefore keeps the slot occupied.
    """
    released_at = _positive_instant("released_at_us", released_at_us)
    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        window = b2_run_dispatch.read_run_dispatch_window(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        )
        if window is None:
            raise b2_run_dispatch.B2RunDispatchConflict(
                f"Workflow Run {workflow_run_id!r} has no B2 dispatch window"
            )
        existing = b2_run_dispatch.read_run_dispatch_slot_release(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        )
        if existing is not None:
            return existing

        summary = read_runtime_run_summary(
            connection, workspace_id=workspace_id, run_id=workflow_run_id
        )
        if summary is None or not is_terminal_run_status(summary.status):
            raise B2RunDispatchReleaseRefused(REASON_RUN_NOT_TERMINAL)
        if not _provider_exposure_resolved(
            connection,
            workspace_id=workspace_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=window.generation_job_id,
        ):
            raise B2RunDispatchReleaseRefused(REASON_PROVIDER_EXPOSURE_UNRESOLVED)
        open_wait = connection.execute(
            "SELECT 1 FROM omnivia_chat_wait_interactions "
            "WHERE workspace_id = ? AND generation_job_id = ? AND state = 'asked' LIMIT 1",
            (workspace_id, window.generation_job_id),
        ).fetchone()
        if open_wait is not None:
            raise B2RunDispatchReleaseRefused(REASON_WAIT_UNRESOLVED)
        if not _tool_exposure_resolved(
            connection,
            workspace_id=workspace_id,
            generation_job_id=window.generation_job_id,
        ):
            raise B2RunDispatchReleaseRefused(REASON_TOOL_EXPOSURE_UNRESOLVED)
        if not _effect_exposure_resolved(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        ):
            raise B2RunDispatchReleaseRefused(REASON_EFFECT_EXPOSURE_UNRESOLVED)
        if released_at < _latest_reconciliation_at_us(
            connection,
            workspace_id=workspace_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=window.generation_job_id,
        ):
            raise B2RunDispatchReleaseRefused(REASON_RELEASE_PRECEDES_RECONCILIATION)

        return b2_run_dispatch.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append_slot_release(
            b2_run_dispatch.RunDispatchSlotRelease(
                workspace_id=workspace_id,
                workflow_run_id=workflow_run_id,
                release_reason="exposure_reconciled",
                released_at_us=released_at,
            )
        )
