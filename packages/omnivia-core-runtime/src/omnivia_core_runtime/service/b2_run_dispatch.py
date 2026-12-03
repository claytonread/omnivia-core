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

from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.storage import b2_run_dispatch
from omnivia_core_runtime.storage.workspace_execution_slots import WORKLOAD_CHAT_B2

__all__ = [
    "REASON_ATTEMPTS_EXHAUSTED",
    "REASON_EXECUTION_WINDOW_EXPIRED",
    "REASON_WORKSPACE_SLOT_CONFLICT",
    "REASON_WORKSPACE_SLOT_OCCUPIED",
    "REASON_WORKSPACE_SLOT_RELEASED",
    "B2RunDispatchRefused",
    "RunDispatchReservation",
    "prepare_run_dispatch",
]

REASON_ATTEMPTS_EXHAUSTED: Final = "attempts_exhausted"
REASON_EXECUTION_WINDOW_EXPIRED: Final = "execution_window_expired"
REASON_WORKSPACE_SLOT_OCCUPIED: Final = shared.REASON_WORKSPACE_SLOT_OCCUPIED
REASON_WORKSPACE_SLOT_RELEASED: Final = shared.REASON_WORKSPACE_SLOT_RELEASED
REASON_WORKSPACE_SLOT_CONFLICT: Final = shared.REASON_WORKSPACE_SLOT_CONFLICT


class B2RunDispatchRefused(ValueError):
    """The requested dispatch cannot reserve one of B2's finite resources."""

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
