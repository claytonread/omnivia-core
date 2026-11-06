"""Core's voice session (R151.D14, V1-3c): identity, lifecycle and valid transitions.

Core owns voice session semantics and Platform owns capture and presentation (reopen
handoff §2, owner answer A6). `StartVoiceSession` opens one actor's session, pinned for
its whole life to one Conversation and one open branch of it; the actor's `normal` draft
there receives its transcripts through the ordinary `SaveDraft`, so this module writes
no draft and sends nothing. Every later command restates that destination, and a
session of another actor or pinned anywhere else is the same conflict as none at all;
migration 0089 also refuses any change to it, so a session never moves.

Only Platform's acknowledgements move a session. `ReportVoiceSessionFact` states one
fact Platform observed, at the version it last saw, and :data:`_TRANSITIONS` is the whole
machine: a fact from a state it does not leave is a conflict that changes nothing, and
nothing here moves a session on its own -- no timer, retry or resume. No fact reaches
`listening` from `interrupted` or `failed`: an interruption (the spec's "recording/paused
-> interrupted", owner/device/permission/lock/sleep loss, §5.1) goes to review
(`recovered`) or to a fresh readiness check (`reconnecting`), and capture needs a new
acknowledged source start ("never automatic microphone restart"). `turn_submitted`
records an explicit Send Platform already made; it submits nothing.

Core records no audio, transcript or device detail: the row is identity, destination,
state, a closed reason and a version.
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
    "live_voice_session",
    "voice_session_command",
]

START_VOICE_SESSION_COMMAND: Final = "StartVoiceSession"
REPORT_VOICE_SESSION_FACT_COMMAND: Final = "ReportVoiceSessionFact"
VOICE_SESSION_COMMANDS: Final = frozenset({START_VOICE_SESSION_COMMAND, REPORT_VOICE_SESSION_FACT_COMMAND})

_STATES: Final = frozenset(
    {"connecting", "ready", "listening", "review", "thinking", "speaking", "paused", "interrupted", "failed", "ended"}
)

#: fact -> (the states it leaves, the state it enters, the failure it records). The
#: contract's `VoiceSessionFact` states the same table; a fact absent here does not exist.
_TRANSITIONS: Final[Mapping[str, tuple[frozenset[str], str, str | None]]] = {
    "readiness_confirmed": (frozenset({"connecting"}), "ready", None),
    "capture_started": (frozenset({"ready", "review", "speaking", "paused"}), "listening", None),
    "capture_stopped": (frozenset({"listening"}), "review", None),
    "turn_submitted": (frozenset({"ready", "review"}), "thinking", None),
    "turn_settled": (frozenset({"thinking"}), "ready", None),
    "playback_started": (frozenset({"ready", "thinking"}), "speaking", None),
    "playback_paused": (frozenset({"speaking"}), "paused", None),
    "playback_resumed": (frozenset({"paused"}), "speaking", None),
    "playback_stopped": (frozenset({"speaking", "paused"}), "ready", None),
    "capture_interrupted": (frozenset({"listening"}), "interrupted", None),
    "recovered": (frozenset({"interrupted"}), "review", None),
    "readiness_failed": (frozenset({"connecting", "ready"}), "failed", "readiness"),
    "transcriber_failed": (frozenset({"listening", "review"}), "failed", "transcriber"),
    "playback_failed": (frozenset({"speaking", "paused"}), "failed", "playback"),
    "reconnecting": (frozenset({"interrupted", "failed"}), "connecting", None),
    "ended": (_STATES - {"ended"}, "ended", None),
}

#: 0029 bounds a durable identifier at 128 characters, and the session id is the
#: caller's `commandId` plus this suffix.
_SESSION_SUFFIX: Final = ".voice"
_COMMAND_ID_MAX: Final = 128 - len(_SESSION_SUFFIX)

_MESSAGE_CONVERSATION: Final = "the conversation this command names is not an active conversation of this workspace"
_MESSAGE_BRANCH: Final = "the branch this command names is not an open branch of that conversation"
_MESSAGE_LIVE: Final = "this actor already has a live voice session in this conversation"
_MESSAGE_EXISTS: Final = "a voice session with this command's identity already exists"
_MESSAGE_SESSION: Final = "no voice session of this actor is pinned to this conversation and branch"
_MESSAGE_VERSION: Final = "the voice session is not at the version this command expects"
_MESSAGE_TRANSITION: Final = "the voice session's current state does not take this fact"

_COLUMNS: Final = (
    "voice_session_id, conversation_id, branch_id, actor_id, state, interruption, failure, "
    "version, created_at_us, updated_at_us"
)


def _invalid(field: str, rule: str) -> OperationError:
    return OperationError(ERROR_CODE_INVALID_REQUEST, f"the chat command field {field!r} {rule}")


def _session(row: tuple[Any, ...]) -> dict[str, Any]:
    """One 0089 row as the contract's `VoiceSession`."""
    session: dict[str, Any] = {
        "voiceSessionId": row[0],
        "conversationId": row[1],
        "branchId": row[2],
        "actorId": row[3],
        "state": row[4],
        "version": row[7],
        "createdAt": timestamp(row[8]),
        "updatedAt": timestamp(row[9]),
    }
    if row[5] is not None:
        session["interruption"] = row[5]
    if row[6] is not None:
        session["failure"] = row[6]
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
        branch = read_branch(connection, workspace_id=workspace_id, branch_id=request["branchId"])
        if branch is None or branch.conversation_id != request["conversationId"] or branch.state != "open":
            raise ChatAggregateConflict(_MESSAGE_BRANCH)
        if live_voice_session(
            connection,
            workspace_id=workspace_id,
            actor_id=request["actorId"],
            conversation_id=request["conversationId"],
        ):
            raise ChatAggregateConflict(_MESSAGE_LIVE)
        session_id = request["commandId"] + _SESSION_SUFFIX
        if connection.execute(
            "SELECT 1 FROM omnivia_chat_voice_sessions WHERE workspace_id = ? AND voice_session_id = ?",
            (workspace_id, session_id),
        ).fetchone():
            # The same `commandId` under another idempotency key: refused, never a second session.
            raise ChatAggregateConflict(_MESSAGE_EXISTS)
        connection.execute(
            "INSERT INTO omnivia_chat_voice_sessions (workspace_id, voice_session_id, conversation_id, "
            "branch_id, actor_id, state, version, created_at_us, updated_at_us) "
            "VALUES (?, ?, ?, ?, ?, 'connecting', 1, ?, ?)",
            (
                workspace_id,
                session_id,
                request["conversationId"],
                request["branchId"],
                request["actorId"],
                settlement.settled_at_us,
                settlement.settled_at_us,
            ),
        )
        return _result(START_VOICE_SESSION_COMMAND, request, session_id, 1)

    return command


def _report(request: Mapping[str, Any]) -> ChatCommand:
    def command(writer: ChatWriter, settlement: MutationSettlementContext) -> Mapping[str, Any]:
        connection, workspace_id = writer.connection, writer.workspace_id
        conversation = read_conversation(
            connection, workspace_id=workspace_id, conversation_id=request["conversationId"]
        )
        row = connection.execute(
            "SELECT state, version FROM omnivia_chat_voice_sessions WHERE workspace_id = ? "
            "AND voice_session_id = ? AND actor_id = ? AND conversation_id = ? AND branch_id = ?",
            (
                workspace_id,
                request["voiceSessionId"],
                request["actorId"],
                request["conversationId"],
                request["branchId"],
            ),
        ).fetchone()
        if row is None or conversation is None or conversation.state == "tombstoned":
            raise ChatAggregateConflict(_MESSAGE_SESSION)
        state, version = row
        if version != request["expectedVersion"]:
            raise ChatAggregateConflict(_MESSAGE_VERSION)
        sources, target, failure = _TRANSITIONS[request["fact"]]
        if state not in sources:
            raise ChatAggregateConflict(_MESSAGE_TRANSITION)
        connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET state = ?, interruption = ?, failure = ?, "
            "version = ?, updated_at_us = ? WHERE workspace_id = ? AND voice_session_id = ?",
            (
                target,
                request.get("interruption"),
                failure,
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
    if name == START_VOICE_SESSION_COMMAND:
        if len(plain["commandId"]) > _COMMAND_ID_MAX:
            raise _invalid("commandId", f"is longer than the {_COMMAND_ID_MAX} characters a session id derives from")
        return _start(plain)
    return _report(plain)
