"""The one place a tool call's state is recorded and published (B1, R151.D9).

Both halves of a transition live here together on purpose: the durable ledger row and the
transport event are written in one transaction, so "a state that is recorded is a state that
is published, or neither is" holds by construction rather than by two callers remembering.

This module exists because the transitions and the review flow are in two modules, and the
review module already imports the lifecycle module -- so the choke point cannot live in
either without a cycle.

The sibling rule this file enforces is idempotence: `record_tool_lifecycle_state` appends only
when the call's ledger does not already end in that state. The review flow and the production
transitions both run for the same calls, and a state recorded twice would be a history that
describes an event that did not happen.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from omnivia_core.contracts.v1.generated import is_open_code
from omnivia_core_runtime.storage import chat

_TERMINAL_GENERATION_EVENTS: Final = frozenset(
    {"chat.generation.succeeded", "chat.generation.failed", "chat.generation.cancelled"}
)
_TERMINAL_JOB_STATES: Final = frozenset({"succeeded", "failed", "cancelled"})

#: C8's transport event type. Admitted by migration 0072, which rebuilt the
#: events table to store it -- without that, every append here raises on the
#: table's own `event_type` CHECK.
TOOL_CALL_STATE_CHANGED: Final = "chat.tool_call.state_changed"


def publish_tool_state_changed(
    writer: chat.ChatWriter,
    *,
    tool_call_id: str,
    state: str,
    lifecycle_sequence: int,
    now_us: int,
    wait_id: str | None,
    reason_code: str | None,
) -> None:
    """Publish one `chat.tool_call.state_changed` on the job's event stream.

    A tool call belongs to a generation attempt, so its transport event rides
    the SAME job-scoped stream as `chat.direction.state_changed` rather than a
    second one of its own. That is the convention C6 set and the only stream
    `chat events` serves.

    THE SEQUENCE AND THE COUNTER MOVE TOGETHER, in this transaction. A job's
    `last_event_sequence` is advanced by whoever appends, never by the append
    itself, and the steering path REFUSES when the two disagree
    (`sequence != job.last_event_sequence`). Advancing one without the other
    would make every later steer conflict.

    A retry runs under a job row 0029 froze at attempt one's end, and no
    steer can target it, so that row's counter is left where it froze -- as
    the executor leaves it -- and the event takes the stream's next position.

    Silent in three cases, each real rather than convenient: no job row; the
    call's attempt already CLOSED by a terminal event, which is the state a
    late expiry or cancellation runs in and where appending would contradict
    the invariant above; and a call row that is gone.

    Identity only, per the event's own contract. The wait's detail reaches an
    admitted responder through `ToolCallProjection.review`; this reaches
    everyone, so it carries none of it.
    """
    call = chat.read_chat_tool_call(
        writer.connection, workspace_id=writer.workspace_id, tool_call_id=tool_call_id
    )
    if call is None:
        return
    job = chat.read_generation_job(
        writer.connection,
        workspace_id=writer.workspace_id,
        generation_job_id=call.generation_job_id,
    )
    if job is None:
        return
    existing = chat.read_generation_events(
        writer.connection,
        workspace_id=writer.workspace_id,
        generation_job_id=call.generation_job_id,
    )
    # The call's own attempt, not the job: a retry streams on after attempt one's
    # terminal event, under a job row 0029 froze there, so the next position is the
    # stream's own, as the executor and Stop take it.
    if any(
        event.generation_attempt_id == call.generation_attempt_id
        and event.event_type in _TERMINAL_GENERATION_EVENTS
        for event in existing
    ):
        return
    sequence = max((event.generation_event_sequence for event in existing), default=0) + 1
    payload: dict[str, Any] = {
        "toolCallId": tool_call_id,
        "turnId": call.turn_id,
        "state": state,
        "lifecycleSequence": lifecycle_sequence,
    }
    if wait_id is not None:
        payload["waitId"] = wait_id
    if reason_code is not None:
        payload["reasonCode"] = reason_code
    writer.append_generation_event(
        event_id=f"{call.generation_job_id}.{sequence}",
        conversation_id=call.conversation_id,
        branch_id=job.branch_id,
        generation_job_id=call.generation_job_id,
        event_type=TOOL_CALL_STATE_CHANGED,
        generation_event_sequence=sequence,
        trigger_message_id=job.trigger_message_id,
        cursor=f"{call.generation_job_id}:{sequence}",
        payload=payload,
        occurred_at_us=now_us,
        schema_version=1,
    )
    if job.state in _TERMINAL_JOB_STATES:
        return  # a frozen row's counter stays where attempt one ended, as the executor leaves it
    # Every column this update does not own is read from the row and written
    # back unchanged -- the writer replaces them all at once, so a default
    # passed for any would silently drop a lease, an attempt or a result.
    writer.update_generation_job(
        generation_job_id=call.generation_job_id,
        expected_state=job.state,
        expected_lease_epoch=job.lease_epoch,
        state=job.state,
        lease_epoch=job.lease_epoch,
        updated_at_us=job.updated_at_us,
        current_attempt_id=job.current_attempt_id,
        result_message_id=job.result_message_id,
        lease_owner=job.lease_owner,
        lease_expires_at_us=job.lease_expires_at_us,
        heartbeat_at_us=job.heartbeat_at_us,
        last_event_sequence=sequence,
        sanitized_error_code=job.sanitized_error_code,
        sanitized_error_detail=job.sanitized_error_detail,
        started_at_us=job.started_at_us,
        finished_at_us=job.finished_at_us,
    )


class MalformedLifecycleState(ValueError):
    """A state or identifier the Chat contract cannot express.

    Raised at the one choke point rather than at each caller: a state, a reason code or a
    reference that the contract cannot state must not reach the ledger, because the ledger
    is what every reader trusts.
    """


def _require_open_code(value: str, label: str) -> None:
    if not is_open_code(value):
        raise MalformedLifecycleState(f"{label} is not an open code the contract can state")


def _require_scoped(value: str, label: str) -> None:
    # WorkspaceScopedId: the same bound every scoped identifier in the contract obeys.
    if not isinstance(value, str) or not 0 < len(value) <= 128 or not value.isprintable() or " " in value:
        raise MalformedLifecycleState(f"{label} is not a scoped identifier")


def append_tool_lifecycle_state(
    writer: chat.ChatWriter,
    events: Sequence[chat.ChatToolLifecycleEvent],
    tool_call_id: str,
    state: str,
    now_us: int,
    **fields: Any,
) -> None:
    # The contract's own rules, enforced where every transition passes: an unknown state is
    # fine (codes are open), but a state that is not a code, a reason code that is not one,
    # or a reference that is not a scoped identifier is not expressible and never written.
    _require_open_code(state, "lifecycle state")
    reason_code = fields.get("reason_code")
    if reason_code is not None:
        _require_open_code(reason_code, "reason code")
    for key in ("wait_id",):
        reference = fields.get(key)
        if reference is not None:
            _require_scoped(reference, key)
    lifecycle_sequence = len(events) + 1
    writer.append_chat_tool_lifecycle_event(
        tool_call_id=tool_call_id,
        lifecycle_sequence=lifecycle_sequence,
        state=state,
        occurred_at_us=now_us,
        **fields,
    )
    # One choke point for the durable ledger IS the one choke point for the
    # transport event: a state that is recorded is a state that is published, or
    # neither is, in the same transaction.
    publish_tool_state_changed(
        writer,
        tool_call_id=tool_call_id,
        state=state,
        lifecycle_sequence=lifecycle_sequence,
        now_us=now_us,
        wait_id=fields.get("wait_id"),
        reason_code=fields.get("reason_code"),
    )


def record_tool_lifecycle_state(
    writer: chat.ChatWriter,
    *,
    tool_call_id: str,
    state: str,
    now_us: int,
    advance_from: frozenset[str] | None = None,
    **fields: Any,
) -> bool:
    """Record one state, unless the call's ledger already ends in it. True when appended.

    Reads the ledger on the writer's own connection, inside the caller's transaction, so the
    "already there" answer cannot be stale between the check and the append. Skipping is not
    an error: two callers recording the same transition is the normal case this exists for.
    """
    events = chat.read_chat_tool_lifecycle(
        writer.connection, workspace_id=writer.workspace_id, tool_call_id=tool_call_id
    )
    if events and events[-1].state == state:
        return False
    if advance_from is not None and (not events or events[-1].state not in advance_from):
        # 0071 admits a state only from certain predecessors, and the review flow may already
        # have advanced the call past this point. Skipping is the honest answer: this path did
        # not perform that transition.
        return False
    if state == "running" and "wait_id" not in fields and events and events[-1].wait_id is not None:
        # A run authorised by a Review decision must CITE that wait: 0071 looks the approving
        # decision up by NEW.wait_id, so a row without one is refused as unauthorised.
        fields["wait_id"] = events[-1].wait_id
    append_tool_lifecycle_state(writer, events, tool_call_id, state, now_us, **fields)
    return True
