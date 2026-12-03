"""The one workspace execution slot shared by Chat B2 and the deterministic summary.

An inactive prerequisite, not a production-wide cap: no production caller reserves a
slot, the summary worker stays disabled, and generic runtime admission is unchanged. The
slot is keyed by its Run and held while the Run is active or its execution unresolved,
through retries; an identical replay of the same Run, workload and policy returns it.

Release is never inferred from a timeout, a cancellation request or a missing process.
Chat's needs 0095's reconciled-exposure release. A summary slot needs a terminal Run and
a proved exit for every local execution entered against it (migration 0100): the exit
token is created here, held only by the executing frame, and presented after that
execution returned. A process that dies or is superseded before that leaves the slot
held; nothing here reconciles it.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass, field
from typing import Final

from omnivia_core.contracts.v1 import RUN_TERMINAL_STATUSES
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.storage import workspace_execution_slots as slots
from omnivia_core_runtime.storage.agent_runtime import read_run
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request

__all__ = [
    "REASON_WORKSPACE_SLOT_CONFLICT",
    "REASON_WORKSPACE_SLOT_OCCUPIED",
    "REASON_WORKSPACE_SLOT_RELEASED",
    "ExecutionEntry",
    "WorkspaceSlotRefused",
    "enter_summary_execution",
    "hold_in_transaction",
    "record_exit",
    "release_reconciled_chat_slot",
    "release_settled_summary_slot",
    "require_held",
]

REASON_WORKSPACE_SLOT_OCCUPIED: Final = "workspace_slot_occupied"
REASON_WORKSPACE_SLOT_RELEASED: Final = "workspace_slot_released"
REASON_WORKSPACE_SLOT_CONFLICT: Final = "workspace_slot_conflict"


class WorkspaceSlotRefused(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class ExecutionEntry:
    """One entered local execution; only its holder can prove the exit."""

    workspace_id: str
    exit_token_digest: str
    _exit_token: str = field(repr=False)


def _check_identity(
    slot: slots.WorkspaceExecutionSlot, *, workload_kind: str, policy_digest: str
) -> None:
    if slot.workload_kind != workload_kind or slot.policy_digest != policy_digest:
        raise WorkspaceSlotRefused(REASON_WORKSPACE_SLOT_CONFLICT)


def require_held(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    workload_kind: str,
    policy_digest: str,
) -> slots.WorkspaceExecutionSlot:
    """The Run's own unreleased slot, inside the caller's fenced transaction."""
    slot = slots.read_slot(connection, workspace_id=workspace_id, run_id=run_id)
    if slot is None or slots.read_release(
        connection, workspace_id=workspace_id, run_id=run_id
    ) is not None:
        raise WorkspaceSlotRefused(REASON_WORKSPACE_SLOT_RELEASED)
    _check_identity(slot, workload_kind=workload_kind, policy_digest=policy_digest)
    return slot


def hold_in_transaction(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    workload_kind: str,
    policy_digest: str,
    acquired_at_us: int,
    service_instance_id: str,
    fencing_generation: int,
    run_step_id: str | None = None,
    attempt_id: str | None = None,
) -> slots.WorkspaceExecutionSlot:
    """Acquire or replay the Run's slot inside the caller's fenced transaction.

    The occupancy check here is only for a clean refusal; migration 0100's insert guard
    re-proves it in the same statement, so no check-then-insert gap exists.
    """
    if slots.read_slot(connection, workspace_id=workspace_id, run_id=run_id) is not None:
        return require_held(
            connection,
            workspace_id=workspace_id,
            run_id=run_id,
            workload_kind=workload_kind,
            policy_digest=policy_digest,
        )
    if slots.read_active_slot(connection, workspace_id=workspace_id) is not None:
        raise WorkspaceSlotRefused(REASON_WORKSPACE_SLOT_OCCUPIED)
    slot = slots.WorkspaceExecutionSlot(
        workspace_id=workspace_id,
        run_id=run_id,
        workload_kind=workload_kind,
        policy_digest=policy_digest,
        acquired_at_us=acquired_at_us,
        acquired_by_service_instance_id=service_instance_id,
        acquired_under_generation=fencing_generation,
        acquired_by_run_step_id=run_step_id,
        acquired_by_attempt_id=attempt_id,
    )
    slots.append_slot(connection, slot)
    return slot


def enter_summary_execution(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    run_step_id: str,
    attempt_id: str,
    policy_digest: str,
    entered_at_us: int,
    service_instance_id: str,
    fencing_generation: int,
) -> ExecutionEntry:
    """Hold the Run's slot and enter one execution, in the caller's fenced transaction."""
    hold_in_transaction(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        workload_kind=slots.WORKLOAD_SUMMARY,
        policy_digest=policy_digest,
        acquired_at_us=entered_at_us,
        service_instance_id=service_instance_id,
        fencing_generation=fencing_generation,
        run_step_id=run_step_id,
        attempt_id=attempt_id,
    )
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    slots.append_entry(
        connection,
        workspace_id=workspace_id,
        exit_token_digest=digest,
        run_id=run_id,
        attempt_id=attempt_id,
        service_instance_id=service_instance_id,
        fencing_generation=fencing_generation,
        entered_at_us=entered_at_us,
    )
    return ExecutionEntry(workspace_id, digest, token)


def record_exit(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    fencing_generation: int,
    entry: ExecutionEntry,
    exited_at_us: int,
) -> None:
    """Prove this execution returned. Only the entry's own fenced owner can commit it."""
    with fenced_transaction(
        connection,
        identity,
        workspace_id=entry.workspace_id,
        fencing_generation=fencing_generation,
    ):
        slots.append_exit(
            connection,
            workspace_id=entry.workspace_id,
            exit_token_digest=entry.exit_token_digest,
            exit_token=entry._exit_token,
            exited_at_us=exited_at_us,
        )


def release_settled_summary_slot(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    released_at_us: int,
) -> bool:
    """Release the held summary slot iff its Run is terminal and every execution exited.

    `False` leaves it held: not a summary slot, a live or `uncertain` Run, a Run still
    carrying an unsettled stop (migration 0102 refuses that release too), an execution with
    no proved exit (still running, crashed or superseded), or a clock behind it.
    """
    with fenced_transaction(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    ):
        slot = slots.read_active_slot(connection, workspace_id=workspace_id)
        if slot is None or slot.workload_kind != slots.WORKLOAD_SUMMARY:
            return False
        run = read_run(connection, workspace_id=workspace_id, run_id=slot.run_id)
        if (
            run is None
            or run.status not in RUN_TERMINAL_STATUSES
            or read_unsettled_stop_request(connection, workspace_id=workspace_id, run_id=slot.run_id)
            is not None
            or slots.unexited_entries(connection, workspace_id=workspace_id, run_id=slot.run_id)
            != 0
            or released_at_us < slot.acquired_at_us
        ):
            return False
        slots.append_release(
            connection,
            slots.SlotRelease(
                workspace_id=workspace_id,
                run_id=slot.run_id,
                release_reason="local_execution_settled",
                released_at_us=released_at_us,
                released_by_service_instance_id=identity.service_instance_id,
                released_under_generation=fencing_generation,
            ),
        )
        return True


def release_reconciled_chat_slot(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    released_at_us: int,
) -> bool:
    """Release a Chat slot iff 0095 already records the Run's exposure as reconciled.

    No producer of that 0095 release exists yet; until one does this always returns
    `False` in production and the slot stays held.
    """
    with fenced_transaction(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    ):
        slot = slots.read_slot(connection, workspace_id=workspace_id, run_id=run_id)
        if (
            slot is None
            or slot.workload_kind != slots.WORKLOAD_CHAT_B2
            or slots.read_release(connection, workspace_id=workspace_id, run_id=run_id)
            is not None
            or released_at_us < slot.acquired_at_us
            or connection.execute(
                "SELECT 1 FROM omnivia_b2_run_dispatch_slot_releases "
                "WHERE workspace_id = ? AND workflow_run_id = ? "
                "AND release_reason = 'exposure_reconciled'",
                (workspace_id, run_id),
            ).fetchone()
            is None
        ):
            return False
        slots.append_release(
            connection,
            slots.SlotRelease(
                workspace_id=workspace_id,
                run_id=run_id,
                release_reason="exposure_reconciled",
                released_at_us=released_at_us,
                released_by_service_instance_id=identity.service_instance_id,
                released_under_generation=fencing_generation,
            ),
        )
        return True
