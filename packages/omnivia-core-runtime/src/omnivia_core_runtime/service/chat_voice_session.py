"""Core's voice session (R151.D14, V1-3c): identity, lifecycle and valid transitions.

Core owns voice session semantics and Platform owns capture and presentation (reopen
handoff §2, owner answer A6). `StartVoiceSession` opens one actor's session, with a
server-issued id, pinned for its whole life to one Conversation and one open branch of
it -- or, in a new chat that has no branch yet, to the Conversation and no branch. The
actor's `normal` draft there receives its transcripts through the ordinary `SaveDraft`,
which names no branch (D2), so this module writes no draft and sends nothing. A
branch-less session is never given a branch: the first send, which gives the Conversation
its first branch, ends it in that transaction, and the next press starts a session pinned
to the new branch. Every later command
restates that destination, and a session of another actor or pinned anywhere else is the
same conflict as none at all; migration 0089 also refuses any change to it, so a session
never moves.

Only Platform's acknowledgements move a session, with three exceptions, each in the
transaction of the command that causes it and each only ever an end or a stop: archiving
or deleting its Conversation ends it; a branch-less one's first send ends it; and an
accepted `capture_started` of another of the actor's sessions interrupts it (`owner`) if
it was still `listening`. `ReportVoiceSessionFact` states one
fact Platform observed, at the version it last saw. The session's capture state, its
turn and its read-aloud playback are separate (spec §1 item 2, §5.2): :data:`_TRANSITIONS`
moves the state, :data:`_TURN` the turn and :data:`_PLAYBACK` playback, so a turn settles
while read-aloud plays and stopping read-aloud stops only read-aloud. A fact either table
refuses is a conflict that changes nothing, and nothing here moves a session on its own --
no timer, retry or resume.

A press while a reply streams (owner decision B10 (c)): `capture_started` is taken from
`thinking`, and the turn is its own field, so the reply's `turn_settled` -- in any live
state -- moves only the turn: a capture it lands in stays `listening` until Platform
reports its stop, and the review that follows holds its transcript for an explicit Send.
One state machine: `thinking` is exactly `ready` while a turn runs, so a fact that would
enter `ready` then enters `thinking`, and `turn_settled` takes `thinking` to `ready`;
`turn_submitted` needs the turn idle, so a second Send's report while one runs -- from
`thinking` or from the review of a capture made during it -- is a conflict. No fact reaches `listening` from `interrupted` or `failed`: an
interruption (the spec's "recording/paused -> interrupted", owner/device/permission/
lock/sleep loss, §5.1) goes to review (`recovered`) or to a fresh readiness check
(`reconnecting`), and capture needs a new acknowledged source start ("never automatic
microphone restart"), with read-aloud stopped; the capture start then interrupts any
other `listening` session of the actor (one capture owner, spec §1 item 4). `turn_submitted` records an explicit Send Platform
already made; it submits nothing.

Named limits: the session records Platform's turn facts but is not linked to the Chat turn
itself. A session started while Chat's turn runs (the successor of a new chat's first send,
or a new session after an explicit `ended` mid-turn) starts with its turn idle, and Platform
reports `turn_submitted` on it right after `readiness_confirmed` (`ready`/idle ->
`thinking`/running); Core never clears a running turn on its own, so after a reload
Platform reconciles with Chat's turn and reports `turn_settled` if that turn no longer runs;
and Chat's own turn admission, not this record, refuses a second Send;
`INSERT/UPDATE OR REPLACE` bypass 0089's DELETE guard, and its two partial unique indexes
widen that (a fenced `UPDATE OR REPLACE ... SET state = 'listening'` on one session
deletes the actor's other, capturing one); the service issues neither. The
destination pin binds nothing at delivery -- `SaveDraft` carries no branch and there is
one draft per Conversation and actor (owner decision B7), so "no retarget at Send" is
Platform's V1-3 to hold. Core records no audio, transcript or device detail.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any, Final

from omnivia_core.chat_contract.v1 import (
    ChatContractDecodeError,
    CommandResultEnvelope,
    codec,
)
from omnivia_core.contracts.v1 import ERROR_CODE_INVALID_REQUEST
from omnivia_core.contracts.v1.generated import ChatCommandResult
from omnivia_core_runtime.service.chat_command import ChatAggregateConflict, ChatCommand
from omnivia_core_runtime.service.chat_snapshot import timestamp
from omnivia_core_runtime.service.mutation import MutationSettlementContext
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.storage.chat import ChatWriter, read_branch, read_conversation

__all__ = [
    "REPORT_VOICE_SESSION_FACT_COMMAND",
    "START_VOICE_SESSION_COMMAND",
    "VOICE_SESSION_COMMANDS",
    "end_conversation_voice_sessions",
    "live_voice_session",
    "voice_session_command",
]

START_VOICE_SESSION_COMMAND: Final = "StartVoiceSession"
REPORT_VOICE_SESSION_FACT_COMMAND: Final = "ReportVoiceSessionFact"
VOICE_SESSION_COMMANDS: Final = frozenset({START_VOICE_SESSION_COMMAND, REPORT_VOICE_SESSION_FACT_COMMAND})

_STATES: Final = frozenset(
    {"connecting", "ready", "listening", "review", "thinking", "interrupted", "failed", "ended"}
)

#: State facts: fact -> (the states it leaves, the state it enters -- `None` for the state it
#: was in -- and the failure it records).
_TRANSITIONS: Final[Mapping[str, tuple[frozenset[str], str | None, str | None]]] = {
    "readiness_confirmed": (frozenset({"connecting"}), "ready", None),
    "capture_started": (frozenset({"ready", "review", "thinking"}), "listening", None),
    "capture_stopped": (frozenset({"listening"}), "review", None),
    "transcript_discarded": (frozenset({"review"}), "ready", None),
    "turn_submitted": (frozenset({"ready", "review"}), "thinking", None),
    "turn_settled": (_STATES - {"ended"}, None, None),
    "capture_interrupted": (frozenset({"listening"}), "interrupted", None),
    "recovered": (frozenset({"interrupted"}), "review", None),
    "readiness_failed": (frozenset({"connecting", "ready", "review", "thinking"}), "failed", "readiness"),
    "transcriber_failed": (frozenset({"listening", "review"}), "failed", "transcriber"),
    "reconnecting": (frozenset({"interrupted", "failed"}), "connecting", None),
    "ended": (_STATES - {"ended"}, "ended", None),
}

#: Turn facts also move the separate turn: fact -> (the turn it leaves, the turn it enters).
_TURN: Final[Mapping[str, tuple[str, str]]] = {
    "turn_submitted": ("idle", "running"),
    "turn_settled": ("running", "idle"),
}

#: Playback facts, which leave the state as it is: fact -> (the playback it leaves, the
#: playback it enters, the states it may happen in -- `None` for any).
_PLAYING: Final = frozenset({"ready", "review", "thinking"})
_PLAYBACK: Final[Mapping[str, tuple[frozenset[str], str, frozenset[str] | None]]] = {
    "playback_started": (frozenset({"idle", "failed"}), "speaking", _PLAYING),
    "playback_paused": (frozenset({"speaking"}), "paused", None),
    "playback_resumed": (frozenset({"paused"}), "speaking", _PLAYING),
    "playback_stopped": (frozenset({"speaking", "paused"}), "idle", None),
    "playback_failed": (frozenset({"speaking", "paused"}), "failed", None),
}

_MESSAGE_CONVERSATION: Final = "the conversation this command names is not an active conversation of this workspace"
_MESSAGE_BRANCH: Final = "the branch this command names is not an open branch of that conversation"
_MESSAGE_HAS_BRANCH: Final = "this conversation already has a branch, so a voice session names one"
_MESSAGE_LIVE: Final = "this actor already has a live voice session in this conversation"
_MESSAGE_SESSION: Final = "no voice session of this actor is pinned to this conversation and branch"
_MESSAGE_VERSION: Final = "the voice session is not at the version this command expects"
_MESSAGE_TRANSITION: Final = "the voice session's current state does not take this fact"

_COLUMNS: Final = (
    "voice_session_id, conversation_id, branch_id, actor_id, state, playback, interruption, "
    "failure, version, created_at_us, updated_at_us, turn"
)


def _invalid(field: str, rule: str) -> OperationError:
    return OperationError(ERROR_CODE_INVALID_REQUEST, f"the chat command field {field!r} {rule}")


def _session(row: tuple[Any, ...]) -> dict[str, Any]:
    """One 0089 row as the contract's `VoiceSession`."""
    session: dict[str, Any] = {
        "voiceSessionId": row[0],
        "conversationId": row[1],
        "actorId": row[3],
        "state": row[4],
        "playback": row[5],
        "turn": row[11],
        "version": row[8],
        "createdAt": timestamp(row[9]),
        "updatedAt": timestamp(row[10]),
    }
    if row[2] is not None:
        session["branchId"] = row[2]
    if row[6] is not None:
        session["interruption"] = row[6]
    if row[7] is not None:
        session["failure"] = row[7]
    return session


def live_voice_session(
    connection: sqlite3.Connection, *, workspace_id: str, actor_id: str, conversation_id: str
) -> dict[str, Any] | None:
    """The actor's live (not `ended`) session in the Conversation, or `None`."""
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM omnivia_chat_voice_sessions "
        "WHERE workspace_id = ? AND actor_id = ? AND conversation_id = ? AND state <> 'ended'",
        (workspace_id, actor_id, conversation_id),
    ).fetchone()
    return None if row is None else _session(row)


def end_conversation_voice_sessions(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    at_us: int,
    branchless: bool = False,
) -> None:
    """End a Conversation's live sessions whose destination is going away.

    Called inside the transaction of the command that removes it: `ArchiveConversation`
    and `DeleteConversation` end every live session (both states are terminal, and a live
    row left behind would still count as its actor's capture owner after the Conversation
    stopped answering reads), and the first `SubmitMessage` ends the branch-less ones
    (`branchless`), whose "no branch yet" destination it ends -- never retargeted to the
    new branch. With the stale-capture interrupt in `_report`, these are the only moves
    Core makes without a report on that session, and they only end or stop.
    """
    connection.execute(
        "UPDATE omnivia_chat_voice_sessions SET state = 'ended', playback = 'idle', "
        "interruption = NULL, failure = NULL, version = version + 1, "
        # A wall clock stepped back must not abort the archive or delete on 0089's
        # monotonic `updated_at_us`: the instant never moves backwards.
        "updated_at_us = max(updated_at_us, ?) "
        "WHERE workspace_id = ? AND conversation_id = ? AND state <> 'ended' "
        "AND (? = 0 OR branch_id IS NULL)",
        (at_us, workspace_id, conversation_id, branchless),
    )


def _result(name: str, request: Mapping[str, Any], session_id: str, version: int) -> Mapping[str, Any]:
    return ChatCommandResult(
        command_name=name,
        command_result=CommandResultEnvelope(
            command_id=request["commandId"],
            status="completed",
            result_ref=f"voice-session:{session_id}",
            current_version=version,
        ).to_wire(),
        conversation_id=request["conversationId"],
    ).to_wire()


def _start(request: Mapping[str, Any]) -> ChatCommand:
    def command(writer: ChatWriter, settlement: MutationSettlementContext) -> Mapping[str, Any]:
        connection, workspace_id = writer.connection, writer.workspace_id
        conversation = read_conversation(
            connection, workspace_id=workspace_id, conversation_id=request["conversationId"]
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        branch_id = request.get("branchId")
        if branch_id is None:
            # A new chat: pinned to the Conversation and no branch, only while it has none.
            if connection.execute(
                "SELECT 1 FROM omnivia_chat_message_branches WHERE workspace_id = ? AND conversation_id = ?",
                (workspace_id, request["conversationId"]),
            ).fetchone():
                raise ChatAggregateConflict(_MESSAGE_HAS_BRANCH)
        else:
            branch = read_branch(connection, workspace_id=workspace_id, branch_id=branch_id)
            if branch is None or branch.conversation_id != request["conversationId"] or branch.state != "open":
                raise ChatAggregateConflict(_MESSAGE_BRANCH)
        if live_voice_session(
            connection,
            workspace_id=workspace_id,
            actor_id=request["actorId"],
            conversation_id=request["conversationId"],
        ):
            raise ChatAggregateConflict(_MESSAGE_LIVE)
        # Server-issued: the seam's own identity for this settlement, never the caller's
        # `commandId`, so no two actors' commands can name -- or collide on -- one session.
        # A replay answers from the stored outcome, so it states this same id.
        session_id = f"voice-{settlement.outcome_id}"
        connection.execute(
            "INSERT INTO omnivia_chat_voice_sessions (workspace_id, voice_session_id, conversation_id, "
            "branch_id, actor_id, state, playback, turn, version, created_at_us, updated_at_us) "
            "VALUES (?, ?, ?, ?, ?, 'connecting', 'idle', 'idle', 1, ?, ?)",
            (
                workspace_id,
                session_id,
                request["conversationId"],
                request.get("branchId"),
                request["actorId"],
                settlement.settled_at_us,
                settlement.settled_at_us,
            ),
        )
        return _result(START_VOICE_SESSION_COMMAND, request, session_id, 1)

    return command


def _next(request: Mapping[str, Any], row: tuple[Any, ...]) -> tuple[str, str, str | None, str | None, str]:
    """The (state, playback, interruption, failure, turn) one fact takes the session to, or a conflict."""
    state, playback, turn, fact = row[0], row[1], row[5], request["fact"]
    if fact in _PLAYBACK:
        sources, target, states = _PLAYBACK[fact]
        if playback not in sources or (states is not None and state not in states):
            raise ChatAggregateConflict(_MESSAGE_TRANSITION)
        return state, target, row[2], row[3], turn
    sources, target_state, target_failure = _TRANSITIONS[fact]
    if state not in sources:
        raise ChatAggregateConflict(_MESSAGE_TRANSITION)
    if fact == "capture_started" and playback in ("speaking", "paused"):
        # The microphone never records OmniVia's own speech: a press stops read-aloud
        # first, and Platform acknowledges that before the capture start.
        raise ChatAggregateConflict(_MESSAGE_TRANSITION)
    interruption = request.get("interruption")
    if fact in _TURN:
        if turn != _TURN[fact][0]:
            raise ChatAggregateConflict(_MESSAGE_TRANSITION)
        turn = _TURN[fact][1]
    if target_state is None:
        # `turn_settled` (B10 (c)): the reply settled, so only the turn moves -- a capture,
        # review, interruption or failure it lands in stays exactly as it was.
        target_state, interruption, target_failure = state, row[2], row[3]
    if target_state in ("ready", "thinking"):
        # One state machine: `thinking` is `ready` while a turn runs.
        target_state = "thinking" if turn == "running" else "ready"
    return target_state, "idle" if fact == "ended" else playback, interruption, target_failure, turn


def _report(request: Mapping[str, Any]) -> ChatCommand:
    def command(writer: ChatWriter, settlement: MutationSettlementContext) -> Mapping[str, Any]:
        connection, workspace_id = writer.connection, writer.workspace_id
        conversation = read_conversation(
            connection, workspace_id=workspace_id, conversation_id=request["conversationId"]
        )
        row = connection.execute(
            "SELECT state, playback, interruption, failure, version, turn FROM omnivia_chat_voice_sessions "
            "WHERE workspace_id = ? AND voice_session_id = ? AND actor_id = ? "
            "AND conversation_id = ? AND branch_id IS ?",
            (
                workspace_id,
                request["voiceSessionId"],
                request["actorId"],
                request["conversationId"],
                request.get("branchId"),
            ),
        ).fetchone()
        # An archived or deleted Conversation (both terminal) takes `ended` and nothing else.
        if row is None or conversation is None or (
            conversation.state != "active" and request["fact"] != "ended"
        ):
            raise ChatAggregateConflict(_MESSAGE_SESSION)
        version = row[4]
        if version != request["expectedVersion"]:
            raise ChatAggregateConflict(_MESSAGE_VERSION)
        state, playback, interruption, failure, turn = _next(request, tuple(row))
        if request["fact"] == "capture_started":
            # One capture owner (spec §1 item 4). Platform acknowledged this source start,
            # so any other session of the actor still recorded `listening` -- its stop lost
            # to a crash, a quit, an unreachable Core or a lost answer -- no longer owns
            # the microphone: it is interrupted for `owner` loss, never resumed. Before this
            # session's own write, so 0089's capturing index never sees two.
            connection.execute(
                "UPDATE omnivia_chat_voice_sessions SET state = 'interrupted', interruption = 'owner', "
                "version = version + 1, updated_at_us = max(updated_at_us, ?) "
                "WHERE workspace_id = ? AND actor_id = ? AND state = 'listening'",
                (settlement.settled_at_us, workspace_id, request["actorId"]),
            )
        connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET state = ?, playback = ?, interruption = ?, "
            "failure = ?, turn = ?, version = ?, updated_at_us = max(updated_at_us, ?) "
            "WHERE workspace_id = ? AND voice_session_id = ?",
            (
                state,
                playback,
                interruption,
                failure,
                turn,
                version + 1,
                settlement.settled_at_us,
                workspace_id,
                request["voiceSessionId"],
            ),
        )
        return _result(REPORT_VOICE_SESSION_FACT_COMMAND, request, request["voiceSessionId"], version + 1)

    return command


def voice_session_command(name: str, command: Mapping[str, Any], context: OperationContext) -> ChatCommand:
    """One voice-session command, decoded by the package codec and held to the envelope.

    The document must be exactly its Chat Contract definition, its Workspace and actor the
    authenticated request's own, and its `commandId` the request's idempotency key, so a
    retry replays the settled outcome instead of reporting the fact a second time.
    """
    plain = {str(key): value for key, value in command.items()}
    refusal: OperationError | None = None
    try:
        codec.validate_voice_session_command(name, plain)
    except ChatContractDecodeError as error:
        refusal = _invalid(error.path or "command", error.rule)
    if refusal is not None:
        raise refusal
    if plain["workspaceId"] != context.workspace_id:
        raise _invalid("workspaceId", "is not the workspace this request was authorized for")
    if plain["actorId"] != context.principal:
        raise _invalid("actorId", "is not the principal this request was authenticated as")
    if plain["commandId"] != context.request.metadata.idempotency_key:
        raise _invalid("commandId", "is not the idempotency key of this request")
    return _start(plain) if name == START_VOICE_SESSION_COMMAND else _report(plain)
