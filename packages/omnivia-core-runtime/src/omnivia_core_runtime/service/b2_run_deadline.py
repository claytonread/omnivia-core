"""Begin truthful handling when an inactive B2 Run reaches its durable deadline.

This service records only facts Core can prove locally.  It expires tool-owned Chat waits
through their lifecycle owner and returns the provider invocation identities a future
production coordinator must ask the supported route to cancel.  It does not deliver that
request, terminalize local or remote work, record usage, or release the workspace slot.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.chat_tool_review import expire_tool_owned_wait
from omnivia_core_runtime.storage import b2_run_deadlines, b2_run_dispatch, chat

__all__ = [
    "REASON_DEADLINE_NOT_REACHED",
    "REASON_SLOT_ALREADY_RELEASED",
    "B2RunDeadlineRefused",
    "RunDeadlineHandling",
    "begin_expired_run_deadline_handling",
]

REASON_DEADLINE_NOT_REACHED: Final = "deadline_not_reached"
REASON_SLOT_ALREADY_RELEASED: Final = "slot_already_released"


class B2RunDeadlineRefused(Exception):
    """Deadline handling cannot truthfully begin for this Run."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RunDeadlineHandling:
    """The durable local fact and currently known remote cancellation targets.

    ``provider_cancellation_targets`` is a target list, not delivery or stop evidence.
    A replay re-reads it so an invocation identity committed after the first handling
    transaction is not silently omitted.
    """

    expiry: b2_run_deadlines.RunDeadlineExpiry
    newly_recorded: bool
    provider_cancellation_targets: tuple[str, ...]


def _positive_instant(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("handling_started_at_us must be a positive integer")
    return value


def begin_expired_run_deadline_handling(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    workflow_run_id: str,
    generation_job_id: str,
    handling_started_at_us: int,
) -> RunDeadlineHandling:
    """Record deadline expiry and close every currently open tool-owned wait atomically.

    The exact stored 0095 deadline is the authority.  Calls before it write nothing.
    Replays preserve the first handling instant, close any tool-owned wait that appeared
    in the meantime, and re-read provider invocation targets.  No returned target is a
    claim that a cancellation request was delivered or that remote execution stopped.
    """
    handling_started_at = _positive_instant(handling_started_at_us)
    policy_digest = f"sha256:{B2_PILOT_V1.digest()}"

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
        if (
            window.generation_job_id != generation_job_id
            or window.policy_digest != policy_digest
        ):
            raise b2_run_dispatch.B2RunDispatchConflict(
                f"Workflow Run {workflow_run_id!r} has a different immutable "
                "B2 deadline identity"
            )
        if handling_started_at < window.deadline_at_us:
            raise B2RunDeadlineRefused(REASON_DEADLINE_NOT_REACHED)

        existing = b2_run_deadlines.read_run_deadline_expiry(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        )
        released = b2_run_dispatch.read_run_dispatch_slot_release(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        )
        if existing is None and released is not None:
            raise B2RunDeadlineRefused(REASON_SLOT_ALREADY_RELEASED)

        expiry = b2_run_deadlines.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append_expiry(
            b2_run_deadlines.RunDeadlineExpiry(
                workspace_id=workspace_id,
                workflow_run_id=workflow_run_id,
                generation_job_id=generation_job_id,
                policy_digest=window.policy_digest,
                deadline_at_us=window.deadline_at_us,
                handling_started_at_us=handling_started_at,
            )
        )

        chat_writer = chat.transaction_local_writer(
            connection, workspace_id=workspace_id
        )
        wait_ids = tuple(
            str(row[0])
            for row in connection.execute(
                "SELECT wait_id FROM omnivia_chat_wait_interactions "
                "WHERE workspace_id = ? AND generation_job_id = ? "
                "AND tool_call_id IS NOT NULL AND state = 'asked' ORDER BY wait_id",
                (workspace_id, generation_job_id),
            )
        )
        for wait_id in wait_ids:
            expire_tool_owned_wait(
                connection,
                None,
                workspace_id=workspace_id,
                fencing_generation=None,
                wait_id=wait_id,
                now_us=handling_started_at,
                reason_code="execution_window_expired",
                writer=chat_writer,
            )

        targets: tuple[str, ...] = ()
        if released is None:
            targets = tuple(
                str(row[0])
                for row in connection.execute(
                    "SELECT invocation_id FROM omnivia_provider_invocations "
                    "WHERE workspace_id = ? AND job_id = ? AND COALESCE(("
                    "SELECT lifecycle.to_state "
                    "FROM omnivia_provider_invocation_lifecycle_events AS lifecycle "
                    "WHERE lifecycle.workspace_id = omnivia_provider_invocations.workspace_id "
                    "AND lifecycle.invocation_id = omnivia_provider_invocations.invocation_id "
                    "ORDER BY lifecycle.event_sequence DESC LIMIT 1"
                    "), 'requested') NOT IN ('succeeded', 'failed', 'cancelled') "
                    "ORDER BY invocation_id",
                    (workspace_id, generation_job_id),
                )
            )
        return RunDeadlineHandling(
            expiry=expiry,
            newly_recorded=existing is None,
            provider_cancellation_targets=targets,
        )
