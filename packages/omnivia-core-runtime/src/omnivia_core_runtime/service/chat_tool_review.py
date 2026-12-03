"""Chat C8: tool-call lifecycle, Review decisions and bounded human input.

Layers over the 0032 proposal/result records and the 0033 waits; storage is migration
0071. Everything here is Core state. Tool code is called through the in-process
registry the caller passes in, never from a renderer, and assistant-ui sees only the
projection this module's reads make.

**State.** Each governed tool call has an append-only ledger of nine states --
`prepared`, `policy_checking`, `awaiting_review`, `running`, `succeeded`, `failed`,
`cancelled`, `interrupted`, `outcome_unknown` -- and replay is a read of that ledger.
`running` is written *before* the tool is called, so a process that dies mid-call
leaves `running` behind, and recovery turns that into `outcome_unknown`, which has no
exit: the schema refuses to start it again. Nothing in this module treats an
ambiguous execution as safe to retry; a retry is a new proposal with a new
`tool_call_id` that a person or policy chooses to make.

**Commands.** A Review decision (`decide_tool_review`) and a human answer
(`submit_human_input`) are separate commands over separate wait kinds. Each carries a
`command_id`, is recorded once in `omnivia_chat_wait_decisions` and replays to the same
recorded decision when repeated unchanged. Each is refused, with no state change, for an
unauthorised actor, a wrong-kind wait, a duplicate decision, an expired request, a
stale request version or a stale target action or resource revision.

**What a wait says.** A wait's `prompt_json` holds one CLOSED document, named by
its `kind`. A Review (`approval`, `policy_pause`) holds the action summary
`derive_action_summary` derives from the registered tool and the exact
post-policy arguments -- never a caller's sentence about them. A `human_input`
wait holds a `HumanInputPrompt`: a stable `promptId`, a visible `title` and up
to eight typed fields with stable `fieldId`s, which is what lets a renderer draw
it and `validate_human_input_answer` check an answer against it. Both are
validated when the wait opens and again before it is read or settled.

**Atomicity.** Opening a Review wait is its own transaction (`open_chat_wait`); the
`awaiting_review` event follows in a second. A crash between them leaves an open wait
and a `policy_checking` call, and repeating `request_tool_review` converges.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any, Final

from omnivia_core.chat_contract.v1 import ChatContractDecodeError, to_canonical_json
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.chat_interactions import (
    ChatWaitConflict,
    ChatWaitInteraction,
    ChatWaitUnauthorized,
    _digest,
    open_chat_wait,
    read_chat_wait,
)
from omnivia_core_runtime.service.chat_tool_ledger import (
    append_tool_lifecycle_state as _append,
)
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    ChatToolLifecycleConflict,
    ChatToolNotFound,
    GovernedTool,
    MalformedToolProposal,
    _assert_safe_json,
    _require_step,
    _require_tool_call,
    approve_tool_call,
    derive_action_summary,
)
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "MAX_ANSWER_BYTES",
    "MAX_PROMPT_FIELDS",
    "ChatToolReviewRevoked",
    "ChatToolReviewStale",
    "ChatWaitExpired",
    "ToolCallReplay",
    "ToolNotExecuted",
    "ToolReviewRevocation",
    "allow_tool_call",
    "authorised_responder_basis",
    "begin_policy_check",
    "cancel_tool_call",
    "decide_tool_review",
    "deny_prepared_tool_call",
    "expire_tool_owned_wait",
    "open_human_input_request",
    "read_tool_review_revocation",
    "read_tool_review_revocation_by_command",
    "recover_tool_calls",
    "replay_tool_call",
    "replay_turn_tool_calls",
    "request_tool_human_input",
    "request_tool_review",
    "revoke_tool_review",
    "run_governed_tool",
    "settle_running_tool_call",
    "start_tool_run",
    "submit_human_input",
    "validate_human_input_answer",
    "validate_human_input_prompt",
]

#: The ceiling on a human answer, whatever the prompt asks for.
MAX_ANSWER_BYTES: Final = 16_384
#: How many visible fields one prompt may ask for.
MAX_PROMPT_FIELDS: Final = 8
_DEFAULT_ANSWER_BYTES: Final = 4_096
_MAX_REFS: Final = 64
_MAX_REF_LENGTH: Final = 256
_MAX_FIELD_OPTIONS: Final = 16
_MAX_PROMPT_ID: Final = 128
_MAX_FIELD_ID: Final = 64
_MAX_LABEL: Final = 200
_DEFAULT_FIELD_MAX_LENGTH: Final = 512
_MAX_FIELD_MAX_LENGTH: Final = 4_096
_FIELD_TYPES: Final = frozenset({"boolean", "choice", "text"})
_PROMPT_FIELDS: Final = frozenset({"fields", "maxAnswerBytes", "promptId", "title"})
_FIELD_KEYS: Final = frozenset(
    {"fieldId", "label", "maxLength", "options", "required", "type"}
)
_OPTION_KEYS: Final = frozenset({"label", "value"})
_TERMINAL: Final = frozenset({"succeeded", "failed", "cancelled", "outcome_unknown"})
_DENIAL_REASONS: Final = frozenset({"policy_denied", "review_denied"})
_REVIEW_KINDS: Final = frozenset({"approval", "policy_pause"})


class ChatWaitExpired(ChatWaitConflict):
    """The request passed its expiry. The wait is durably `expired` before this raises."""


class ChatToolReviewStale(ChatWaitConflict):
    """The request version, action or resource revision moved since the actor looked."""


class ChatToolReviewRevoked(ChatWaitConflict):
    """The authorisation was withdrawn before it could be consumed.

    A DENIAL refuses a pending request; a revocation withdraws an authorisation that was
    already given. They are different facts about different moments, and this exception is
    what keeps the dispatch boundary from treating the second as the first: the call is
    cancelled with `authorisation_revoked`, never with a denial reason.
    """


@dataclass(frozen=True, slots=True)
class ToolReviewRevocation:
    """One recorded withdrawal of one Review authorisation (D6)."""

    workspace_id: str
    revocation_id: str
    wait_id: str
    command_id: str
    revocation_scope: str
    revoked_by_actor_id: str
    authorised_actor_id: str
    authorised_version: int
    reason_code: str | None
    revocation_digest: str
    audit_ref: str | None
    revoked_at_us: int
    schema_version: int


class ToolNotExecuted(Exception):
    """Raised by a tool handler that refused *before* it caused any effect."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ToolCallReplay:
    """Everything durable about one tool call, as a deterministic read."""

    call: chat.ChatToolCall
    state: str
    events: tuple[chat.ChatToolLifecycleEvent, ...]
    wait: ChatWaitInteraction | None
    decision: chat.ChatWaitDecision | None
    result: chat.ChatToolResult | None


def _fenced(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    workspace_id: str,
    fencing_generation: int | None,
    writer: chat.ChatWriter | None = None,
) -> AbstractContextManager[chat.ChatWriter]:
    """The fenced writer these commands write through.

    `writer` lets a CALLER THAT ALREADY HOLDS ONE lend it, which is what the
    `chat.command` seam does: its resolver runs inside a transaction it opened,
    and a second `chat_writer` on the same connection would nest a transaction
    inside that one. Lending keeps the Review decision in the same unit of work
    as the rest of the command, which is also what makes it atomic with the
    seam's own idempotency record.

    Called without one -- every in-process caller and all 32 of this module's
    own tests -- it opens and owns a writer exactly as before.

    THE LENT WRITER'S WORKSPACE IS CHECKED, because lending otherwise drops
    it silently. A `ChatWriter` binds its workspace at construction, so a
    lent writer and the `workspace_id` argument are two independent claims
    about where to write -- and `_decide` uses BOTH: its raw `UPDATE` binds
    the argument while `append_chat_wait_decision` binds the writer's. A
    mismatch would update the wait in one workspace and record its decision
    in another, inside one committed transaction, with no error. The fencing
    guarantee itself survives either way (0029's triggers enforce it at write
    time whatever object issues the statement); the workspace binding is what
    lending weakens, so it is asserted here rather than trusted.
    """
    if writer is not None:
        if writer.workspace_id != workspace_id:
            raise ChatWaitConflict(
                "a lent writer is bound to a different workspace than this command"
            )
        return nullcontext(writer)
    # `identity` and `fencing_generation` OPEN a fence, so they are required
    # exactly when this module opens one -- and are unused above, where the
    # caller's fence is already open. Optional rather than mandatory so the
    # `chat.command` resolver can lend its writer without inventing a service
    # identity it does not hold: a ChatCommand closure receives only
    # `(writer, settlement)`, and a fabricated identity passed to be ignored is
    # exactly the kind of value that stops being ignored after a refactor.
    if identity is None or fencing_generation is None:
        raise ChatWaitConflict(
            "a service identity and fencing generation are required without a lent writer"
        )
    return chat.chat_writer(
        connection, identity, workspace_id=workspace_id, fencing_generation=fencing_generation
    )


def _events(
    connection: sqlite3.Connection, workspace_id: str, tool_call_id: str
) -> tuple[chat.ChatToolLifecycleEvent, ...]:
    return chat.read_chat_tool_lifecycle(
        connection, workspace_id=workspace_id, tool_call_id=tool_call_id
    )


def _state(events: Sequence[chat.ChatToolLifecycleEvent]) -> str | None:
    return events[-1].state if events else None



def _refs(value: Any, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if (
        not isinstance(value, list | tuple)
        or len(value) > _MAX_REFS
        or any(not isinstance(item, str) or not 0 < len(item) <= _MAX_REF_LENGTH for item in value)
        or len(set(value)) != len(value)
    ):
        raise MalformedToolProposal(f"{label} must be a short list of distinct identifiers")
    return tuple(value)


def _mirror_terminal(
    writer: chat.ChatWriter,
    call: chat.ChatToolCall,
    step: chat.ChatTurnStep,
    *,
    state: str,
    reason_code: str,
    now_us: int,
) -> None:
    """Keep the 0032 records in step. The ledger is the authority; 0032 cannot say every state."""
    if state == "cancelled" and reason_code in _DENIAL_REASONS:
        legacy, policy = "denied", "denied"
    elif state == "cancelled" and call.post_policy_arguments is not None:
        legacy, policy = "cancelled", call.policy_state
    else:
        # 0032 has no `cancelled` before a post-policy record and no `outcome_unknown`.
        legacy, policy = "failed", call.policy_state
    writer.update_chat_tool_call(
        tool_call_id=call.tool_call_id,
        expected_version=call.version,
        state=legacy,
        policy_state=policy,
        post_policy_arguments=call.post_policy_arguments,
        executed_arguments_digest=call.executed_arguments_digest,
        failure_code=(
            ("outcome_unknown" if state == "outcome_unknown" else reason_code)
            if legacy in {"failed", "denied"}
            else None
        ),
        updated_at_us=now_us,
        finished_at_us=now_us,
    )
    writer.update_chat_turn_step(
        step_id=step.step_id,
        expected_version=step.version,
        state=legacy,
        updated_at_us=now_us,
        finished_at_us=now_us,
    )


def _sync_turn(
    connection: sqlite3.Connection,
    writer: chat.ChatWriter,
    call: chat.ChatToolCall,
    *,
    waiting: bool,
    now_us: int,
) -> None:
    turn = chat.read_chat_turn(connection, workspace_id=call.workspace_id, turn_id=call.turn_id)
    if turn is None:  # pragma: no cover - the call's foreign key guarantees it
        raise ChatToolLifecycleConflict(f"chat turn {call.turn_id!r} is missing")
    if waiting:
        target = "waiting" if turn.state == "running" else None
    else:
        still_waiting = connection.execute(
            "SELECT COUNT(*) FROM omnivia_chat_tool_calls c WHERE c.workspace_id = ? "
            "AND c.turn_id = ? AND c.tool_call_id <> ? AND ("
            "SELECT e.state FROM omnivia_chat_tool_lifecycle_events e "
            "WHERE e.workspace_id = c.workspace_id AND e.tool_call_id = c.tool_call_id "
            "ORDER BY e.lifecycle_sequence DESC LIMIT 1) = 'awaiting_review'",
            (call.workspace_id, call.turn_id, call.tool_call_id),
        ).fetchone()[0]
        target = "running" if turn.state == "waiting" and still_waiting == 0 else None
    if target is not None:
        writer.update_chat_turn(
            turn_id=turn.turn_id,
            expected_version=turn.version,
            state=target,
            current_step_id=turn.current_step_id,
            updated_at_us=now_us,
        )


def _terminal(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    state: str,
    reason_code: str,
    now_us: int,
    wait_id: str | None = None,
    close_wait: bool = False,
    evidence_refs: Sequence[str] = (),
    artifact_refs: Sequence[str] = (),
) -> chat.ChatToolCall:
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    step = _require_step(connection, workspace_id=workspace_id, step_id=call.step_id)
    events = _events(connection, workspace_id, tool_call_id)
    leaving_review = _state(events) == "awaiting_review"
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        _append(
            writer,
            events,
            tool_call_id,
            state,
            now_us,
            reason_code=reason_code,
            wait_id=wait_id,
            evidence_refs=evidence_refs,
            artifact_refs=artifact_refs,
        )
        _mirror_terminal(writer, call, step, state=state, reason_code=reason_code, now_us=now_us)
        if close_wait and wait_id is not None:
            _close_wait(writer, workspace_id, wait_id, to_state="failed", now_us=now_us)
        if leaving_review:
            _sync_turn(connection, writer, call, waiting=False, now_us=now_us)
    return _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)


def _close_wait(
    writer: chat.ChatWriter, workspace_id: str, wait_id: str, *, to_state: str, now_us: int
) -> None:
    """Close an open wait without a decision: `expired` by time, `failed` by its target ending."""
    cursor = writer.connection.execute(
        "UPDATE omnivia_chat_wait_interactions SET state = ?, version = version + 1, "
        "updated_at_us = ? WHERE workspace_id = ? AND wait_id = ? AND state = 'asked'",
        (to_state, now_us, workspace_id, wait_id),
    )
    if cursor.rowcount != 1:
        raise ChatWaitConflict("chat wait is no longer open")


_REVOCATION_SCOPE: Final = "call"
#: Reason codes a revocation may carry. A CODE, not a sentence: prose written by a caller
#: would reach a reviewer as though an authority had said it, and 0087 refuses anything
#: outside this shape at the table as well.
_REASON_CODE: Final = re.compile(r"[a-z0-9_.-]{1,64}")


def _revocation_from_row(workspace_id: str, row: sqlite3.Row) -> ToolReviewRevocation:
    return ToolReviewRevocation(
        workspace_id=workspace_id,
        revocation_id=str(row["revocation_id"]),
        wait_id=str(row["wait_id"]),
        command_id=str(row["command_id"]),
        revocation_scope=str(row["revocation_scope"]),
        revoked_by_actor_id=str(row["revoked_by_actor_id"]),
        authorised_actor_id=str(row["authorised_actor_id"]),
        authorised_version=int(row["authorised_version"]),
        reason_code=None if row["reason_code"] is None else str(row["reason_code"]),
        revocation_digest=str(row["revocation_digest"]),
        audit_ref=None if row["audit_ref"] is None else str(row["audit_ref"]),
        revoked_at_us=int(row["revoked_at_us"]),
        schema_version=int(row["schema_version"]),
    )


def read_tool_review_revocation(
    connection: sqlite3.Connection, *, workspace_id: str, wait_id: str
) -> ToolReviewRevocation | None:
    """The withdrawal recorded against this authorisation, if one was recorded."""
    previous = connection.row_factory
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT * FROM omnivia_chat_tool_review_revocations "
            "WHERE workspace_id = ? AND wait_id = ?",
            (workspace_id, wait_id),
        ).fetchone()
        return None if row is None else _revocation_from_row(workspace_id, row)
    finally:
        connection.row_factory = previous


def read_tool_review_revocation_by_command(
    connection: sqlite3.Connection, *, workspace_id: str, command_id: str
) -> ToolReviewRevocation | None:
    previous = connection.row_factory
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT * FROM omnivia_chat_tool_review_revocations "
            "WHERE workspace_id = ? AND command_id = ?",
            (workspace_id, command_id),
        ).fetchone()
        return None if row is None else _revocation_from_row(workspace_id, row)
    finally:
        connection.row_factory = previous


def revoke_tool_review(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    command_id: str,
    wait_id: str,
    actor_id: str,
    expected_authorised_version: int,
    now_us: int,
    reason_code: str | None = None,
    audit_ref: str | None = None,
    writer: chat.ChatWriter | None = None,
) -> ToolReviewRevocation:
    """Withdraw one recorded approval, as its own append-only fact (D6).

    THE APPROVAL IS NOT TOUCHED. `omnivia_chat_wait_decisions` is immutable, and rewriting
    it would destroy the evidence of what was approved and by whom -- the two facts are
    different moments and each is kept. This appends a revocation that references the exact
    authorisation: its wait, its scope (one reviewed call), the authorisation revision it
    withdraws, the actor whose authority is withdrawn, who withdrew it, and when.

    Refused without a write: a wait this workspace does not hold, an actor the wait's own
    responder policy does not admit, a wait that is not a Review decision, a request that
    was never approved (a denial needs no revocation -- denying a pending request is what
    `ReviewDecision` already does), a stale authorisation version, and a second revocation
    of one authorisation.

    WHOEVER MAY DECIDE MAY WITHDRAW. The authority to revoke is the same predicate that
    admits a decision, imported rather than restated; the recorded approver is published in
    the fact so a reader can tell who gave the authority and who took it back. The Platform
    exposes no Revoke control: no approved native-broker operation path names one yet, and
    the resolution forbids inventing UI authority.
    """
    if not command_id or not actor_id:
        raise ChatWaitConflict("a revocation names its command id and actor")
    if reason_code is not None and _REASON_CODE.fullmatch(reason_code) is None:
        raise ChatWaitConflict("a revocation reason is a short lower-case code")
    if expected_authorised_version < 1:
        raise ChatWaitConflict("a revocation names the authorisation revision it withdraws")
    revocation_digest = _digest(
        {
            "scope": _REVOCATION_SCOPE,
            "waitId": wait_id,
            "actorId": actor_id,
            "authorisedVersion": expected_authorised_version,
            "reasonCode": reason_code,
        }
    )
    recorded = read_tool_review_revocation_by_command(
        connection, workspace_id=workspace_id, command_id=command_id
    )
    if recorded is not None:
        if recorded.revocation_digest == revocation_digest:
            return recorded
        raise ChatWaitConflict("command id already names a different revocation")
    wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
    if wait is None:
        raise ChatWaitConflict("chat wait is unknown")
    if wait.kind not in _REVIEW_KINDS:
        raise ChatWaitConflict("only a Review decision carries an authorisation to withdraw")
    if _authorisation_basis(wait.authorised_responder_policy, actor_id) is None:
        raise ChatWaitUnauthorized("actor is not authorised to withdraw this authorisation")
    decision = chat.read_chat_wait_decision_by_wait(
        connection, workspace_id=workspace_id, wait_id=wait_id
    )
    if decision is None or decision.outcome != "approved":
        raise ChatWaitConflict(
            "a revocation withdraws a recorded approval; a denial refuses a pending request"
        )
    if decision.request_version != expected_authorised_version:
        raise ChatToolReviewStale("the authorisation revision is stale")
    if read_tool_review_revocation(
        connection, workspace_id=workspace_id, wait_id=wait_id
    ) is not None:
        raise ChatWaitConflict("this authorisation has already been revoked")
    revocation_id = _digest({"commandId": command_id})
    with _fenced(connection, identity, workspace_id, fencing_generation, writer) as fenced:
        fenced.connection.execute(
            "INSERT INTO omnivia_chat_tool_review_revocations "
            "(workspace_id, revocation_id, wait_id, command_id, revocation_scope, "
            "revoked_by_actor_id, authorised_actor_id, authorised_version, reason_code, "
            "revocation_digest, audit_ref, revoked_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                workspace_id,
                revocation_id,
                wait_id,
                command_id,
                _REVOCATION_SCOPE,
                actor_id,
                decision.actor_id,
                expected_authorised_version,
                reason_code,
                revocation_digest,
                audit_ref,
                now_us,
            ),
        )
    stored = read_tool_review_revocation(
        connection, workspace_id=workspace_id, wait_id=wait_id
    )
    if stored is None:  # pragma: no cover - committed above
        raise StorageError(f"revocation of wait {wait_id!r} did not settle")
    return stored


def replay_tool_call(
    connection: sqlite3.Connection, *, workspace_id: str, tool_call_id: str
) -> ToolCallReplay:
    """The durable story of one tool call. A proposal with no ledger yet reads `prepared`."""
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    events = _events(connection, workspace_id, tool_call_id)
    wait_id = next((e.wait_id for e in reversed(events) if e.wait_id is not None), None)
    return ToolCallReplay(
        call=call,
        state=_state(events) or "prepared",
        events=events,
        wait=None if wait_id is None else read_chat_wait(
            connection, workspace_id=workspace_id, wait_id=wait_id
        ),
        decision=None if wait_id is None else chat.read_chat_wait_decision_by_wait(
            connection, workspace_id=workspace_id, wait_id=wait_id
        ),
        result=chat.read_chat_tool_result(
            connection, workspace_id=workspace_id, tool_call_id=tool_call_id
        ),
    )


def replay_turn_tool_calls(
    connection: sqlite3.Connection, *, workspace_id: str, turn_id: str
) -> tuple[ToolCallReplay, ...]:
    return tuple(
        replay_tool_call(connection, workspace_id=workspace_id, tool_call_id=call.tool_call_id)
        for call in chat.read_chat_tool_calls(connection, workspace_id=workspace_id, turn_id=turn_id)
    )


def begin_policy_check(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    now_us: int,
) -> ToolCallReplay:
    """`prepared` or `interrupted` -> `policy_checking`. Replays when already checking."""
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    events = _events(connection, workspace_id, tool_call_id)
    state = _state(events)
    if state == "policy_checking":
        return replay_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    if state not in {None, "prepared", "interrupted"}:
        raise ChatToolLifecycleConflict(f"a {state or 'proposed'} tool call cannot start a policy check")
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        if state is None:
            # A proposal recorded before the ledger existed is `prepared` by definition.
            _append(writer, events, tool_call_id, "prepared", call.created_at_us)
            events = _events(connection, workspace_id, tool_call_id)
        _append(writer, events, tool_call_id, "policy_checking", now_us)
    return replay_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)


def request_tool_review(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    post_policy_arguments: Mapping[str, Any],
    tool: GovernedTool,
    wait_id: str,
    requester_actor_id: str,
    requester_kind: str,
    authorised_responder_policy: Mapping[str, Any],
    resume_token: str,
    expires_at_us: int,
    target_resource_ref: str,
    target_resource_revision: int,
    now_us: int,
) -> ChatWaitInteraction:
    """`policy_checking` -> `awaiting_review`, binding the Review to the exact action.

    WHAT THE REVIEWER IS SHOWN IS DERIVED, NOT SUPPLIED. This used to take a
    `prompt` -- any object the caller wrote -- and store it as the thing a
    reviewer reads. So the sentence shown to the person approving an action and
    the arguments the action would execute were two independent values, and
    nothing compared them: a caller could ask for "Append to notes.md?" and have
    `/etc/passwd` in `post_policy_arguments`, and the Review would be of the
    sentence.

    Now the summary comes out of `tool`'s registered descriptor applied to these
    exact `post_policy_arguments`, through `derive_action_summary`, and `tool`
    must be the registry entry THIS CALL was admitted against -- name, version
    and `registry_ref` all checked, because a descriptor belonging to some other
    tool would describe some other action just as confidently.

    Fails closed: a tool that registers no descriptor, or arguments the
    descriptor cannot summarise, raise rather than open a Review.
    """
    _assert_safe_json(post_policy_arguments, label="chat tool post-policy arguments")
    if expires_at_us <= now_us:
        raise ChatWaitConflict("a Review request must expire after it opens")
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    if (tool.name, tool.version, tool.registry_ref) != (
        call.tool_name,
        call.tool_version,
        call.registry_ref,
    ):
        raise ChatToolNotFound("the summarised tool is not the registry entry this call names")
    action_summary = derive_action_summary(tool, post_policy_arguments)
    events = _events(connection, workspace_id, tool_call_id)
    action_digest = _digest(dict(post_policy_arguments))
    if _state(events) == "awaiting_review":
        wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
        if wait is not None and wait.tool_call_id == tool_call_id and (
            wait.target_action_digest == action_digest
        ):
            return wait
        raise ChatToolLifecycleConflict("tool call is already awaiting another Review")
    if _state(events) != "policy_checking":
        raise ChatToolLifecycleConflict("a Review can only be requested during the policy check")
    wait = open_chat_wait(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        conversation_id=call.conversation_id,
        wait_id=wait_id,
        kind="approval",
        requester_actor_id=requester_actor_id,
        requester_kind=requester_kind,
        authorised_responder_policy=authorised_responder_policy,
        # The wait's `prompt_json` column holds the closed document for its kind:
        # the derived action summary for a Review, a `HumanInputPrompt` for an
        # answer. One column, two closed shapes, each named by `kind`.
        prompt=action_summary,
        resume_token=resume_token,
        now_us=now_us,
        generation_job_id=call.generation_job_id,
        turn_id=call.turn_id,
        tool_call_id=tool_call_id,
        expires_at_us=expires_at_us,
        target_action_digest=action_digest,
        target_resource_ref=target_resource_ref,
        target_resource_revision=target_resource_revision,
    )
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        writer.update_chat_tool_call(
            tool_call_id=tool_call_id,
            expected_version=call.version,
            state="proposed",
            policy_state="pending",
            post_policy_arguments=post_policy_arguments,
            updated_at_us=now_us,
        )
        _append(writer, events, tool_call_id, "awaiting_review", now_us, wait_id=wait_id)
        _sync_turn(connection, writer, call, waiting=True, now_us=now_us)
    return wait


def request_tool_human_input(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    wait_id: str,
    requester_actor_id: str,
    requester_kind: str,
    authorised_responder_policy: Mapping[str, Any],
    prompt: Mapping[str, Any],
    resume_token: str,
    expires_at_us: int,
    now_us: int,
) -> ChatWaitInteraction:
    """Bind a closed human-input prompt to one tool call awaiting its answer.

    A standalone :func:`open_human_input_request` remains valid for agent-run
    orchestration. This operation is the tool-call counterpart required by the
    Chat snapshot: it records the wait on the tool's lifecycle so
    ``ToolCallProjection.review.prompt`` can actually reach an authorised
    renderer. The lifecycle event binds the prompt to this exact call and wait.
    Unlike an approval, a human answer does not authorise the call's
    post-policy action, so it deliberately carries no action digest for the
    renderer to echo.
    """
    prompt = validate_human_input_prompt(prompt)
    if expires_at_us <= now_us:
        raise ChatWaitConflict("a human-input request must expire after it opens")
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    events = _events(connection, workspace_id, tool_call_id)
    if _state(events) == "awaiting_review":
        wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
        if (
            wait is not None
            and wait.kind == "human_input"
            and wait.tool_call_id == tool_call_id
        ):
            return wait
        raise ChatToolLifecycleConflict("tool call is already awaiting another interaction")
    if _state(events) != "policy_checking":
        raise ChatToolLifecycleConflict(
            "tool human input can only be requested during the policy check"
        )
    wait = open_chat_wait(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        conversation_id=call.conversation_id,
        wait_id=wait_id,
        kind="human_input",
        requester_actor_id=requester_actor_id,
        requester_kind=requester_kind,
        authorised_responder_policy=authorised_responder_policy,
        prompt=prompt,
        resume_token=resume_token,
        now_us=now_us,
        generation_job_id=call.generation_job_id,
        turn_id=call.turn_id,
        tool_call_id=tool_call_id,
        expires_at_us=expires_at_us,
    )
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        _append(writer, events, tool_call_id, "awaiting_review", now_us, wait_id=wait_id)
        _sync_turn(connection, writer, call, waiting=True, now_us=now_us)
    return wait


def deny_prepared_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    now_us: int,
) -> chat.ChatToolCall:
    """Policy refused the action: `policy_checking` -> `cancelled` (`policy_denied`)."""
    events = _events(connection, workspace_id, tool_call_id)
    if _state(events) == "cancelled" and events[-1].reason_code == "policy_denied":
        return _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    if _state(events) != "policy_checking" or call.policy_state != "pending":
        raise ChatToolLifecycleConflict("only a call under policy check can be denied by policy")
    return _terminal(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        state="cancelled",
        reason_code="policy_denied",
        now_us=now_us,
    )


def allow_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    post_policy_arguments: Mapping[str, Any],
    now_us: int,
) -> chat.ChatToolCall:
    """Policy allowed the action without a Review; the call stays `policy_checking` until run."""
    if _state(_events(connection, workspace_id, tool_call_id)) != "policy_checking":
        raise ChatToolLifecycleConflict("only a call under policy check can be allowed by policy")
    return approve_tool_call(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        post_policy_arguments=post_policy_arguments,
        now_us=now_us,
    )


def cancel_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    reason_code: str,
    now_us: int,
) -> chat.ChatToolCall:
    """Cancel a call that has not started. A running call settles through its own outcome."""
    events = _events(connection, workspace_id, tool_call_id)
    state = _state(events)
    if state == "cancelled":
        return _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    if state not in {"prepared", "policy_checking", "awaiting_review", "interrupted"}:
        raise ChatToolLifecycleConflict(f"a {state or 'proposed'} tool call cannot be cancelled here")
    return _terminal(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        state="cancelled",
        reason_code=reason_code,
        wait_id=events[-1].wait_id,
        close_wait=state == "awaiting_review",
        now_us=now_us,
    )


def start_tool_run(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    now_us: int,
    current_resource_revision: int | None = None,
    agent_run_id: str | None = None,
) -> chat.ChatToolCall:
    """Write `running` *before* the tool is called. A call that already ran is refused.

    A call that waited for Review needs an approving decision for this exact action and,
    if the Review named a resource, `current_resource_revision` equal to the revision the
    reviewer saw; otherwise the stale approval cancels the call and raises.
    """
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    events = _events(connection, workspace_id, tool_call_id)
    state = _state(events)
    wait_id: str | None = None
    if state == "awaiting_review":
        wait_id = events[-1].wait_id
        wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=str(wait_id))
        decision = chat.read_chat_wait_decision_by_wait(
            connection, workspace_id=workspace_id, wait_id=str(wait_id)
        )
        if wait is None or decision is None or decision.outcome != "approved":
            raise ChatToolLifecycleConflict("tool call is awaiting an approving Review decision")
        # D6: the authorisation is re-evaluated HERE, at the boundary that consumes it, in
        # the same statement sequence that would write `running`. A revocation committed
        # before this point wins and the call is cancelled without executing; one committed
        # after it loses the race, and the recorded revocation then says only that the
        # authority was withdrawn -- never that the operation was prevented. Cancelling with
        # its own reason is the whole of the claim: `authorisation_revoked` is not a denial.
        if (
            read_tool_review_revocation(
                connection, workspace_id=workspace_id, wait_id=str(wait_id)
            )
            is not None
        ):
            _terminal(
                connection,
                identity,
                workspace_id=workspace_id,
                fencing_generation=fencing_generation,
                tool_call_id=tool_call_id,
                state="cancelled",
                reason_code="authorisation_revoked",
                wait_id=wait_id,
                now_us=now_us,
            )
            raise ChatToolReviewRevoked(
                "the authorisation for this call was revoked before it was consumed"
            )
        if (
            wait.target_action_digest != call.post_policy_arguments_digest
            or wait.target_resource_revision != current_resource_revision
        ):
            _terminal(
                connection,
                identity,
                workspace_id=workspace_id,
                fencing_generation=fencing_generation,
                tool_call_id=tool_call_id,
                state="cancelled",
                reason_code="stale_review_target",
                wait_id=wait_id,
                now_us=now_us,
            )
            raise ChatToolReviewStale("the approved action or resource changed since the Review")
    elif state != "policy_checking" or call.policy_state != "approved":
        # `running` and every terminal state land here: never start twice.
        raise ChatToolLifecycleConflict(
            f"a {state or 'proposed'} tool call cannot start; no retry is inferred"
        )
    step = _require_step(connection, workspace_id=workspace_id, step_id=call.step_id)
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        _append(writer, events, tool_call_id, "running", now_us, wait_id=wait_id, agent_run_id=agent_run_id)
        version, step_version = call.version, step.version
        if call.state == "proposed":  # the Review path is approved only now
            writer.update_chat_tool_call(
                tool_call_id=tool_call_id,
                expected_version=version,
                state="approved",
                policy_state="approved",
                post_policy_arguments=call.post_policy_arguments,
                updated_at_us=now_us,
            )
            writer.update_chat_turn_step(
                step_id=step.step_id, expected_version=step_version, state="approved", updated_at_us=now_us
            )
            version, step_version = version + 1, step_version + 1
        writer.update_chat_tool_call(
            tool_call_id=tool_call_id,
            expected_version=version,
            state="executing",
            policy_state="approved",
            post_policy_arguments=call.post_policy_arguments,
            executed_arguments_digest=call.post_policy_arguments_digest,
            updated_at_us=now_us,
        )
        writer.update_chat_turn_step(
            step_id=step.step_id, expected_version=step_version, state="executing", updated_at_us=now_us
        )
        if wait_id is not None:
            _sync_turn(connection, writer, call, waiting=False, now_us=now_us)
    return _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)


def settle_running_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    state: str,
    reason_code: str,
    now_us: int,
    evidence_refs: Sequence[str] = (),
    artifact_refs: Sequence[str] = (),
) -> chat.ChatToolCall:
    """End a `running` call as `failed`, `cancelled` or `outcome_unknown`."""
    if state not in {"failed", "cancelled", "outcome_unknown"}:
        raise ChatToolLifecycleConflict("a running call settles as failed, cancelled or outcome_unknown")
    events = _events(connection, workspace_id, tool_call_id)
    if _state(events) == state and events[-1].reason_code == reason_code:
        return _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    if _state(events) != "running":
        raise ChatToolLifecycleConflict("only a running tool call can be settled")
    return _terminal(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        state=state,
        reason_code=reason_code,
        now_us=now_us,
        evidence_refs=_refs(list(evidence_refs), "evidence refs"),
        artifact_refs=_refs(list(artifact_refs), "artifact refs"),
    )


def _record_success(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    result_payload: Mapping[str, Any],
    evidence_refs: tuple[str, ...],
    artifact_refs: tuple[str, ...],
    now_us: int,
) -> chat.ChatToolResult:
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    step = _require_step(connection, workspace_id=workspace_id, step_id=call.step_id)
    events = _events(connection, workspace_id, tool_call_id)
    result_id = f"{tool_call_id}.result"
    with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
        writer.append_chat_tool_result(
            conversation_id=call.conversation_id,
            turn_id=call.turn_id,
            step_id=call.step_id,
            generation_job_id=call.generation_job_id,
            generation_attempt_id=call.generation_attempt_id,
            tool_call_id=tool_call_id,
            result_id=result_id,
            status="succeeded",
            result_payload=result_payload,
            created_at_us=now_us,
        )
        _append(
            writer,
            events,
            tool_call_id,
            "succeeded",
            now_us,
            result_id=result_id,
            evidence_refs=evidence_refs,
            artifact_refs=artifact_refs,
        )
        writer.update_chat_tool_call(
            tool_call_id=tool_call_id,
            expected_version=call.version,
            state="succeeded",
            policy_state="approved",
            post_policy_arguments=call.post_policy_arguments,
            executed_arguments_digest=call.executed_arguments_digest,
            result_id=result_id,
            updated_at_us=now_us,
            finished_at_us=now_us,
        )
        writer.update_chat_turn_step(
            step_id=step.step_id,
            expected_version=step.version,
            state="succeeded",
            updated_at_us=now_us,
            finished_at_us=now_us,
        )
    result = chat.read_chat_tool_result(
        connection, workspace_id=workspace_id, tool_call_id=tool_call_id
    )
    if result is None:  # pragma: no cover - committed above
        raise StorageError(f"chat tool result for {tool_call_id!r} did not settle")
    return result


def run_governed_tool(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    tool_call_id: str,
    tools: Mapping[str, GovernedTool],
    now_us: int,
    current_resource_revision: int | None = None,
    agent_run_id: str | None = None,
) -> chat.ChatToolResult:
    """Run an allowed or Review-approved call exactly once; replay returns the stored result.

    A handler that returns settles `succeeded`; its payload may name `evidenceRefs` and
    `artifactRefs`. A handler that raises `ToolNotExecuted` settles `failed`. Any other
    exception, or a result that cannot be stored, settles `outcome_unknown`, because the
    effect may have happened. A process that dies in the handler leaves `running` for
    `recover_tool_calls`.
    """
    existing = chat.read_chat_tool_result(
        connection, workspace_id=workspace_id, tool_call_id=tool_call_id
    )
    if existing is not None:
        return existing
    call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=tool_call_id)
    tool = tools.get(call.tool_name)
    if tool is None or tool.version != call.tool_version or tool.registry_ref != call.registry_ref:
        if _state(_events(connection, workspace_id, tool_call_id)) in {
            "prepared",
            "policy_checking",
            "awaiting_review",
            "interrupted",
        }:
            cancel_tool_call(
                connection,
                identity,
                workspace_id=workspace_id,
                fencing_generation=fencing_generation,
                tool_call_id=tool_call_id,
                reason_code="unknown_tool",
                now_us=now_us,
            )
        raise ChatToolNotFound(f"chat tool {call.tool_name!r} is not available")
    started = start_tool_run(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        now_us=now_us,
        current_resource_revision=current_resource_revision,
        agent_run_id=agent_run_id,
    )

    def settle(state: str, reason_code: str) -> None:
        settle_running_tool_call(
            connection,
            identity,
            workspace_id=workspace_id,
            fencing_generation=fencing_generation,
            tool_call_id=tool_call_id,
            state=state,
            reason_code=reason_code,
            now_us=now_us,
        )

    try:
        payload = tool.handler(started.post_policy_arguments or {})
    except ToolNotExecuted as refusal:
        settle("failed", refusal.code[:64] or "not_executed")
        raise
    except Exception:
        settle("outcome_unknown", "handler_raised")
        raise
    try:
        _assert_safe_json(payload, label="chat tool result")
        evidence = _refs(payload.get("evidenceRefs"), "evidence refs")
        artifacts = _refs(payload.get("artifactRefs"), "artifact refs")
    except (MalformedToolProposal, ChatContractDecodeError):
        settle("outcome_unknown", "malformed_result")
        raise
    return _record_success(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        tool_call_id=tool_call_id,
        result_payload=payload,
        evidence_refs=evidence,
        artifact_refs=artifacts,
        now_us=now_us,
    )


def recover_tool_calls(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    now_us: int,
) -> tuple[tuple[str, str], ...]:
    """Settle what a restart left open; returns `(tool_call_id, new_state)` pairs.

    `running` -> `outcome_unknown` (the handler may or may not have had its effect),
    `prepared`/`policy_checking` -> `interrupted` (no handler ran, so the call can be
    checked again), an `awaiting_review` call whose Review has expired -> `cancelled`.
    A pending Review itself survives the restart untouched.
    """
    settled: list[tuple[str, str]] = []
    for head in chat.read_open_chat_tool_lifecycle_heads(connection, workspace_id=workspace_id):
        call_id = head.tool_call_id
        if head.state == "running":
            settle_running_tool_call(
                connection,
                identity,
                workspace_id=workspace_id,
                fencing_generation=fencing_generation,
                tool_call_id=call_id,
                state="outcome_unknown",
                reason_code="process_lost",
                now_us=now_us,
            )
            settled.append((call_id, "outcome_unknown"))
        elif head.state in {"prepared", "policy_checking"}:
            events = _events(connection, workspace_id, call_id)
            with _fenced(connection, identity, workspace_id, fencing_generation) as writer:
                _append(writer, events, call_id, "interrupted", now_us, reason_code="process_restart")
            settled.append((call_id, "interrupted"))
        elif head.state == "awaiting_review":
            wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=str(head.wait_id))
            if wait is not None and wait.state == "asked" and (
                wait.expires_at_us is not None and now_us >= wait.expires_at_us
            ):
                _expire_review(
                    connection,
                    identity,
                    workspace_id=workspace_id,
                    fencing_generation=fencing_generation,
                    wait=wait,
                    now_us=now_us,
                )
                settled.append((call_id, "cancelled"))
    return tuple(settled)


def _expire_review(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    wait: ChatWaitInteraction,
    now_us: int,
    reason_code: str = "review_expired",
    writer: chat.ChatWriter | None = None,
) -> None:
    """Durably expire a wait and, if a tool call is awaiting it, cancel that call.

    Takes a lendable `writer` for the same reason `_decide` does, and this is
    the path that needed it most: `_decide` calls this BEFORE it reaches its
    own `_fenced`, so on the lending path -- the whole point of the lend --
    an expired wait opened a nested `BEGIN IMMEDIATE` inside the caller's
    transaction. SQLite answers that with `cannot start a transaction within
    a transaction`, so an actor approving a Review one second late would have
    got an unhandled OperationalError instead of a clean `ChatWaitExpired`,
    rolling back whatever else the command had written.

    No in-process caller lends today, which is why the 32 tests could not
    have caught it.
    """
    if _REASON_CODE.fullmatch(reason_code) is None:
        raise ChatWaitConflict("wait expiry reason is not a bounded reason code")
    if reason_code in _DENIAL_REASONS:
        raise ChatWaitConflict("wait expiry is not a denial")
    if wait.state not in {"asked", "expired"}:
        raise ChatWaitConflict("chat wait cannot expire from its current state")
    events = (
        _events(connection, workspace_id, wait.tool_call_id) if wait.tool_call_id else ()
    )
    if wait.tool_call_id and _state(events) == "awaiting_review":
        call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=wait.tool_call_id)
        step = _require_step(connection, workspace_id=workspace_id, step_id=call.step_id)
        with _fenced(connection, identity, workspace_id, fencing_generation, writer) as fenced:
            if wait.state == "asked":
                _close_wait(
                    fenced, workspace_id, wait.wait_id, to_state="expired", now_us=now_us
                )
            _append(
                fenced, events, call.tool_call_id, "cancelled", now_us,
                reason_code=reason_code, wait_id=wait.wait_id,
            )
            _mirror_terminal(
                fenced,
                call,
                step,
                state="cancelled",
                reason_code=reason_code,
                now_us=now_us,
            )
            _sync_turn(connection, fenced, call, waiting=False, now_us=now_us)
        return
    if wait.state == "expired":
        return
    with _fenced(connection, identity, workspace_id, fencing_generation, writer) as fenced:
        _close_wait(fenced, workspace_id, wait.wait_id, to_state="expired", now_us=now_us)


def expire_tool_owned_wait(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    wait_id: str,
    now_us: int,
    reason_code: str = "review_expired",
    writer: chat.ChatWriter | None = None,
) -> ChatWaitInteraction:
    """Expire one tool-owned wait through the tool lifecycle's owning service.

    This is a service-owned timeout, not an actor decision.  It records no approver or
    denial.  When the target tool is still awaiting the wait, the same transaction also
    cancels and mirrors that lifecycle with ``reason_code``.  Replaying an expiry already
    committed by this owner is a read; it neither appends a second terminal event nor
    changes the original expiry instant.

    A caller that already holds the workspace fence may lend its :class:`ChatWriter`,
    allowing a Run-level deadline fact and its owned wait closures to commit atomically.
    """
    wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
    if wait is None:
        raise ChatWaitConflict("chat wait is unknown")
    if wait.tool_call_id is None:
        raise ChatWaitConflict("chat wait is not owned by a tool lifecycle")
    _expire_review(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        wait=wait,
        now_us=now_us,
        reason_code=reason_code,
        writer=writer,
    )
    expired = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
    if expired is None:  # pragma: no cover - the row was just read and cannot be deleted
        raise ChatWaitConflict("chat wait vanished during expiry")
    return expired


def _bounded_text(value: Any, limit: int, *, label: str) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        raise ChatWaitConflict(f"{label} must be a string of 1 to {limit} characters")
    return value


def _prompt_field(field: Any, *, ordinal: int) -> str:
    """Check one visible field and return its identifier, or refuse by position.

    `text` carries `maxLength`, `choice` carries `options`, and each refuses the
    other's constraint: a field that states a bound belonging to a type it is
    not would be drawn by a renderer that read the bound and ignored by one that
    read the type, which is two different forms on one prompt.
    """
    where = f"prompt field {ordinal}"
    if not isinstance(field, Mapping) or not set(field) <= _FIELD_KEYS:
        raise ChatWaitConflict(f"{where} carries a key this prompt schema does not define")
    for key in ("fieldId", "label", "type"):
        if key not in field:
            raise ChatWaitConflict(f"{where} is missing {key}")
    field_id = _bounded_text(field["fieldId"], _MAX_FIELD_ID, label=f"{where} fieldId")
    _bounded_text(field["label"], _MAX_LABEL, label=f"{where} label")
    kind = field["type"]
    if kind not in _FIELD_TYPES:
        raise ChatWaitConflict(f"{where} type is not one of " + ", ".join(sorted(_FIELD_TYPES)))
    if "required" in field and not isinstance(field["required"], bool):
        raise ChatWaitConflict(f"{where} required must be a boolean")
    if kind == "text":
        limit = field.get("maxLength", _DEFAULT_FIELD_MAX_LENGTH)
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= _MAX_FIELD_MAX_LENGTH
        ):
            raise ChatWaitConflict(
                f"{where} maxLength must be an integer from 1 to {_MAX_FIELD_MAX_LENGTH}"
            )
    elif "maxLength" in field:
        raise ChatWaitConflict(f"{where} maxLength belongs to a text field")
    if kind == "choice":
        options = field.get("options")
        if not isinstance(options, list) or not 0 < len(options) <= _MAX_FIELD_OPTIONS:
            raise ChatWaitConflict(f"{where} must offer 1 to {_MAX_FIELD_OPTIONS} options")
        values: list[str] = []
        for option in options:
            if not isinstance(option, Mapping) or set(option) != _OPTION_KEYS:
                raise ChatWaitConflict(f"{where} option is exactly a value and a label")
            values.append(
                _bounded_text(option["value"], _MAX_FIELD_ID, label=f"{where} option value")
            )
            _bounded_text(option["label"], _MAX_LABEL, label=f"{where} option label")
        if len(set(values)) != len(values):
            raise ChatWaitConflict(f"{where} repeats an option value")
    elif "options" in field:
        raise ChatWaitConflict(f"{where} options belong to a choice field")
    return field_id


def validate_human_input_prompt(prompt: Mapping[str, Any]) -> dict[str, Any]:
    """Refuse anything that is not exactly one closed human-input prompt.

    CLOSED because two things depend on the shape: a renderer has to draw it,
    and an answer has to be checked against it. The open object this replaces
    could only be drawn as raw JSON, and an answer to it could be checked
    against nothing at all -- which is what "the shape is the asking tool's
    business" amounted to in practice.

    Called when the request is opened AND again before it is answered, so a row
    written before this shape existed can be read but never settled: it has no
    field list, so there is nothing an answer could be valid against, and
    accepting one would settle a wait against a prompt nobody validated.
    """
    if not isinstance(prompt, Mapping) or not set(prompt) <= _PROMPT_FIELDS:
        raise ChatWaitConflict("a human-input prompt carries a key this schema does not define")
    for key in ("fields", "promptId", "title"):
        if key not in prompt:
            raise ChatWaitConflict(f"a human-input prompt is missing {key}")
    _bounded_text(prompt["promptId"], _MAX_PROMPT_ID, label="promptId")
    _bounded_text(prompt["title"], _MAX_LABEL, label="title")
    fields = prompt["fields"]
    if not isinstance(fields, list) or not 0 < len(fields) <= MAX_PROMPT_FIELDS:
        raise ChatWaitConflict(f"a human-input prompt asks for 1 to {MAX_PROMPT_FIELDS} fields")
    identifiers = [_prompt_field(field, ordinal=index) for index, field in enumerate(fields)]
    if len(set(identifiers)) != len(identifiers):
        raise ChatWaitConflict("a human-input prompt names each field once")
    limit = prompt.get("maxAnswerBytes", _DEFAULT_ANSWER_BYTES)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_ANSWER_BYTES:
        raise ChatWaitConflict(f"maxAnswerBytes must be an integer from 1 to {MAX_ANSWER_BYTES}")
    return dict(prompt)


def validate_human_input_answer(
    prompt: Mapping[str, Any], answer: Mapping[str, Any]
) -> None:
    """Check one answer against the EXACT prompt it answers.

    EVERY REFUSAL NAMES THE FIELD AND THE RULE, NEVER THE VALUE. The answer is
    the one part of this command deliberately not made durable -- only its
    digest and byte length are -- so a message that quoted it would put it in a
    log, and an exception message reaches logs the database never does.

    `prompt` must already have passed :func:`validate_human_input_prompt`; this
    reads its field list as given.
    """
    fields = {str(field["fieldId"]): field for field in prompt["fields"]}
    if set(answer) - set(fields):
        # The unknown key is supplied by the answer and may itself be private.
        # Refuse by rule only; never copy answer-controlled text into an
        # exception message that can reach logs.
        raise ChatWaitConflict("the answer names a field this prompt does not ask for")
    for field_id, field in fields.items():
        if field_id not in answer:
            if field.get("required", True):
                raise ChatWaitConflict(f"the answer omits required field {field_id!r}")
            continue
        value = answer[field_id]
        if field["type"] == "boolean":
            if not isinstance(value, bool):
                raise ChatWaitConflict(f"field {field_id!r} takes a boolean")
        elif field["type"] == "choice":
            allowed = {str(option["value"]) for option in field["options"]}
            if not isinstance(value, str) or value not in allowed:
                raise ChatWaitConflict(f"field {field_id!r} takes one of its offered options")
        else:
            limit = int(field.get("maxLength", _DEFAULT_FIELD_MAX_LENGTH))
            if not isinstance(value, str) or not 0 < len(value) <= limit:
                raise ChatWaitConflict(f"field {field_id!r} takes 1 to {limit} characters")


def open_human_input_request(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    conversation_id: str,
    wait_id: str,
    requester_actor_id: str,
    requester_kind: str,
    authorised_responder_policy: Mapping[str, Any],
    prompt: Mapping[str, Any],
    resume_token: str,
    expires_at_us: int,
    now_us: int,
    generation_job_id: str | None = None,
    turn_id: str | None = None,
    agent_run_id: str | None = None,
) -> ChatWaitInteraction:
    """Ask a person for a bounded answer against a closed, renderable prompt.

    `prompt` is a `HumanInputPrompt`: a stable `promptId`, a visible `title` and
    1 to 8 typed fields with stable `fieldId`s. `prompt.maxAnswerBytes` (default
    4096, ceiling `MAX_ANSWER_BYTES`) still caps the whole answer.
    """
    prompt = validate_human_input_prompt(prompt)
    if expires_at_us <= now_us:
        raise ChatWaitConflict("a human-input request must expire after it opens")
    return open_chat_wait(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        conversation_id=conversation_id,
        wait_id=wait_id,
        kind="human_input",
        requester_actor_id=requester_actor_id,
        requester_kind=requester_kind,
        authorised_responder_policy=authorised_responder_policy,
        prompt=prompt,
        resume_token=resume_token,
        now_us=now_us,
        generation_job_id=generation_job_id,
        turn_id=turn_id,
        agent_run_id=agent_run_id,
        expires_at_us=expires_at_us,
    )


def authorised_responder_basis(policy: Mapping[str, Any], actor_id: str) -> str | None:
    """Why `actor_id` may answer a wait under `policy`, or `None` if it may not.

    Exported because the SNAPSHOT needs the same answer the decision command
    enforces. A projection carrying its own copy of "who may answer this wait"
    is how a snapshot comes to show a review to an actor the command would then
    refuse -- or hide one from an actor who may in fact answer it. One
    predicate, two callers.
    """
    return _authorisation_basis(policy, actor_id)


def _authorisation_basis(policy: Mapping[str, Any], actor_id: str) -> str | None:
    if policy.get("anyActor") is True:
        return "anyActor"
    if policy.get("actorId") == actor_id:
        return "actorId"
    actors = policy.get("actorIds")
    if isinstance(actors, list) and actor_id in actors:
        return "actorIds"
    return None


def decide_tool_review(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    command_id: str,
    wait_id: str,
    actor_id: str,
    decision: str,
    expected_request_version: int,
    target_action_digest: str | None,
    target_resource_revision: int | None,
    now_us: int,
    current_resource_revision: int | None = None,
    audit_ref: str | None = None,
    writer: chat.ChatWriter | None = None,
) -> chat.ChatWaitDecision:
    """The Review decision command: `approved` or `denied`, once, for the action the actor saw.

    `target_*` echo what the reviewer was shown. `current_resource_revision`, when the
    caller knows it, refuses a Review of a resource that has since moved.
    """
    if decision not in {"approved", "denied"}:
        raise ChatWaitConflict("a Review decision is approved or denied")
    return _decide(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        command_kind="review_decision",
        command_id=command_id,
        wait_id=wait_id,
        actor_id=actor_id,
        outcome=decision,
        expected_request_version=expected_request_version,
        target_action_digest=target_action_digest,
        target_resource_revision=target_resource_revision,
        current_resource_revision=current_resource_revision,
        answer=None,
        audit_ref=audit_ref,
        now_us=now_us,
        writer=writer,
    )


def submit_human_input(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    command_id: str,
    wait_id: str,
    actor_id: str,
    expected_request_version: int,
    answer: Mapping[str, Any],
    now_us: int,
    audit_ref: str | None = None,
    writer: chat.ChatWriter | None = None,
) -> chat.ChatWaitDecision:
    """The human-input command. Only a digest and byte length of the answer are stored."""
    return _decide(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        command_kind="human_input",
        command_id=command_id,
        wait_id=wait_id,
        actor_id=actor_id,
        outcome="answered",
        expected_request_version=expected_request_version,
        target_action_digest=None,
        target_resource_revision=None,
        current_resource_revision=None,
        answer=answer,
        audit_ref=audit_ref,
        now_us=now_us,
        writer=writer,
    )


def _decide(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity | None,
    *,
    workspace_id: str,
    fencing_generation: int | None,
    command_kind: str,
    command_id: str,
    wait_id: str,
    actor_id: str,
    outcome: str,
    expected_request_version: int,
    target_action_digest: str | None,
    target_resource_revision: int | None,
    current_resource_revision: int | None,
    answer: Mapping[str, Any] | None,
    audit_ref: str | None,
    now_us: int,
    writer: chat.ChatWriter | None = None,
) -> chat.ChatWaitDecision:
    if not command_id or not actor_id:
        raise ChatWaitConflict("a decision command names its command id and actor")
    answer_digest: str | None = None
    answer_bytes: int | None = None
    if answer is not None:
        if not isinstance(answer, Mapping) or not answer:
            raise ChatWaitConflict("a human answer is a non-empty JSON object")
        try:
            answer_bytes = len(to_canonical_json(dict(answer)).encode("utf-8"))
        except ChatContractDecodeError as error:
            raise ChatWaitConflict("a human answer is not representable as canonical JSON") from error
        answer_digest = _digest(dict(answer))
    request_digest = _digest(
        {
            "commandKind": command_kind,
            "waitId": wait_id,
            "actorId": actor_id,
            "outcome": outcome,
            "expectedRequestVersion": expected_request_version,
            "targetActionDigest": target_action_digest,
            "targetResourceRevision": target_resource_revision,
            "answerDigest": answer_digest,
        }
    )
    recorded = chat.read_chat_wait_decision_by_command(
        connection, workspace_id=workspace_id, command_id=command_id
    )
    if recorded is not None:
        if recorded.request_digest == request_digest:
            return recorded
        raise ChatWaitConflict("command id already names a different decision")
    wait = read_chat_wait(connection, workspace_id=workspace_id, wait_id=wait_id)
    if wait is None:
        raise ChatWaitConflict("chat wait is unknown")
    basis = _authorisation_basis(wait.authorised_responder_policy, actor_id)
    if basis is None:
        raise ChatWaitUnauthorized("actor is not authorised to decide this chat wait")
    if (command_kind == "review_decision") != (wait.kind in _REVIEW_KINDS):
        raise ChatWaitConflict("this command does not answer that kind of wait")
    if wait.state == "decided":
        raise ChatWaitConflict("chat wait has already been decided")
    if wait.state == "expired":
        raise ChatWaitExpired("chat wait has expired")
    if wait.state != "asked":
        raise ChatWaitConflict("chat wait is closed")
    if wait.expires_at_us is not None and now_us >= wait.expires_at_us:
        _expire_review(
            connection,
            identity,
            workspace_id=workspace_id,
            fencing_generation=fencing_generation,
            writer=writer,
            wait=wait,
            now_us=now_us,
        )
        raise ChatWaitExpired("chat wait has expired")
    if wait.version != expected_request_version:
        raise ChatToolReviewStale("chat wait version is stale")
    if (
        wait.target_action_digest != target_action_digest
        or wait.target_resource_revision != target_resource_revision
        or (
            current_resource_revision is not None
            and wait.target_resource_revision != current_resource_revision
        )
    ):
        raise ChatToolReviewStale("the reviewed action or resource revision is stale")
    if answer is not None:
        # Against the EXACT prompt this wait was opened with, before anything is
        # written. The wire decoder cannot do this -- it has no wait -- so an
        # answer shaped for some other prompt reaches here looking perfectly
        # well-formed, and only the prompt it claims to answer can refuse it.
        schema = validate_human_input_prompt(wait.prompt)
        validate_human_input_answer(schema, answer)
        limit = min(int(schema.get("maxAnswerBytes", _DEFAULT_ANSWER_BYTES)), MAX_ANSWER_BYTES)
        if answer_bytes is not None and answer_bytes > limit:
            raise ChatWaitConflict("the answer is larger than this request allows")
    call: chat.ChatToolCall | None = None
    events: tuple[chat.ChatToolLifecycleEvent, ...] = ()
    if wait.tool_call_id is not None:
        call = _require_tool_call(connection, workspace_id=workspace_id, tool_call_id=wait.tool_call_id)
        events = _events(connection, workspace_id, call.tool_call_id)
        if _state(events) != "awaiting_review" or events[-1].wait_id != wait_id:
            raise ChatToolReviewStale("the tool call is no longer awaiting this Review")
        if (
            command_kind == "review_decision"
            and call.post_policy_arguments_digest != wait.target_action_digest
        ):
            raise ChatToolReviewStale("the tool call's action changed since the Review opened")
    with _fenced(connection, identity, workspace_id, fencing_generation, writer) as fenced:
        cursor = fenced.connection.execute(
            "UPDATE omnivia_chat_wait_interactions "
            "SET state = 'decided', decision = ?, decided_by_actor_id = ?, "
            "sensitive_answer_ciphertext_digest = ?, audit_ref = ?, version = version + 1, "
            "updated_at_us = ?, decided_at_us = ? "
            "WHERE workspace_id = ? AND wait_id = ? AND state = 'asked' AND version = ?",
            (
                outcome, actor_id, answer_digest, audit_ref, now_us, now_us,
                workspace_id, wait_id, expected_request_version,
            ),
        )
        if cursor.rowcount != 1:
            raise ChatWaitConflict("chat wait decision lost the compare-and-set race")
        fenced.append_chat_wait_decision(
            wait_id=wait_id,
            command_id=command_id,
            command_kind=command_kind,
            actor_id=actor_id,
            outcome=outcome,
            request_version=expected_request_version,
            authorization_basis=basis,
            request_digest=request_digest,
            decided_at_us=now_us,
            target_action_digest=target_action_digest,
            target_resource_revision=target_resource_revision,
            answer_digest=answer_digest,
            answer_bytes=answer_bytes,
            audit_ref=audit_ref,
        )
        if call is not None and outcome == "denied":
            step = _require_step(connection, workspace_id=workspace_id, step_id=call.step_id)
            _append(
                fenced, events, call.tool_call_id, "cancelled", now_us,
                reason_code="review_denied", wait_id=wait_id,
            )
            _mirror_terminal(fenced, call, step, state="cancelled", reason_code="review_denied", now_us=now_us)
            _sync_turn(connection, fenced, call, waiting=False, now_us=now_us)
    stored = chat.read_chat_wait_decision_by_command(
        connection, workspace_id=workspace_id, command_id=command_id
    )
    if stored is None:  # pragma: no cover - committed above
        raise StorageError(f"chat wait decision {command_id!r} did not settle")
    return stored
