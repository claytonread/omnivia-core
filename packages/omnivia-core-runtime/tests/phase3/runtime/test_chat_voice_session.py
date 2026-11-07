"""V1-3c (R151.D14): Core's voice session over the public `chat.command` and `chat.query` seams.

Core owns the session's identity, lifecycle and valid transitions; Platform reports what it
observed. The session's capture state, its turn and its read-aloud playback move separately
(spec §1 item 2, §5.2; owner decision B10 (c) for the turn). Every reachable (state,
playback, turn) point meets every fact through the
real seam, against tables written here independently of the service's, and the session's
destination, capture-owner, access and no-auto-resume rules are each held to their own case.
Reuses the GB-01 harness (`seeded`).
"""

# ruff: noqa: F811

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_offline_queue as gb05
import test_chat_submit_message_resolver as gb01
import test_chat_text_transport_migration as t34
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service.application import CHAT_FAMILY_PURPOSES
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from test_chat_offline_queue import owned, seeded  # noqa: F401  (pytest fixtures)
from test_chat_submit_message_resolver import (
    BASE_US,
    BRANCH_ID,
    CONVERSATION_ID,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    WORKSPACE_ID,
    _dispatcher,
    _request,
)

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.chat_contract.v1.codec import validate_chat_query_result
from omnivia_core.contracts.v1 import (
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
    get_operation_metadata,
)

QUERY = "VoiceSessionQuery"
OTHER_CONVERSATION = "conv-voice-other"
OTHER_BRANCH = "branch-voice-other"
FORK_BRANCH = "branch-voice-fork"

STATES = ("connecting", "ready", "listening", "review", "thinking", "interrupted", "failed", "ended")
#: The contract's `VoiceSessionFact` tables, restated here rather than imported, so a change
#: to the service's tables that the contract does not state fails this suite.
#: State facts: fact -> (states it leaves, state it enters -- `None` for the state it was in).
STATE_FACTS: dict[str, tuple[set[str], str | None]] = {
    "readiness_confirmed": ({"connecting"}, "ready"),
    "capture_started": ({"ready", "review", "thinking"}, "listening"),
    "capture_stopped": ({"listening"}, "review"),
    "transcript_discarded": ({"review"}, "ready"),
    "turn_submitted": ({"ready", "review"}, "thinking"),
    "turn_settled": (set(STATES) - {"ended"}, None),
    "capture_interrupted": ({"listening"}, "interrupted"),
    "recovered": ({"interrupted"}, "review"),
    "readiness_failed": ({"connecting", "ready", "review", "thinking"}, "failed"),
    "transcriber_failed": ({"listening", "review"}, "failed"),
    "reconnecting": ({"interrupted", "failed"}, "connecting"),
    "ended": (set(STATES) - {"ended"}, "ended"),
}
#: Turn facts also move the turn: fact -> (turn it leaves, turn it enters).
TURN_FACTS: dict[str, tuple[str, str]] = {"turn_submitted": ("idle", "running"), "turn_settled": ("running", "idle")}
#: Playback facts: fact -> (playback it leaves, playback it enters, states it may happen in).
PLAYBACK_FACTS: dict[str, tuple[set[str], str, set[str]]] = {
    "playback_started": ({"idle", "failed"}, "speaking", {"ready", "review", "thinking"}),
    "playback_paused": ({"speaking"}, "paused", set(STATES)),
    "playback_resumed": ({"paused"}, "speaking", {"ready", "review", "thinking"}),
    "playback_stopped": ({"speaking", "paused"}, "idle", set(STATES)),
    "playback_failed": ({"speaking", "paused"}, "failed", set(STATES)),
}
_counter = iter(range(1, 1_000_000))


Point = tuple[str, str, str]  # (state, playback, turn)


def _expected(state: str, playback: str, turn: str, fact: str) -> Point | None:
    """Where the contract says `fact` takes (state, playback, turn), or `None` for a refusal."""
    if fact in PLAYBACK_FACTS:
        sources, target, states = PLAYBACK_FACTS[fact]
        return (state, target, turn) if playback in sources and state in states else None
    sources_, target_state = STATE_FACTS[fact]
    if state not in sources_ or (fact == "capture_started" and playback in ("speaking", "paused")):
        return None
    if fact in TURN_FACTS:
        if turn != TURN_FACTS[fact][0]:
            return None
        turn = TURN_FACTS[fact][1]
    target_state = target_state or state
    if target_state in ("ready", "thinking"):  # thinking is exactly ready while a turn runs
        target_state = "thinking" if turn == "running" else "ready"
    return target_state, "idle" if fact == "ended" else playback, turn


def _reachable() -> dict[Point, tuple[str, ...]]:
    """Every (state, playback, turn) the tables above reach from (`connecting`, `idle`,
    `idle`), each with its shortest acknowledged path -- searched, not listed, so none can be
    left out."""
    paths: dict[Point, tuple[str, ...]] = {("connecting", "idle", "idle"): ()}
    frontier: list[Point] = [("connecting", "idle", "idle")]
    while frontier:
        point = frontier.pop(0)
        for fact in (*STATE_FACTS, *PLAYBACK_FACTS):
            reached = _expected(*point, fact)
            if reached is not None and reached not in paths:
                paths[reached] = (*paths[point], fact)
                frontier.append(reached)
    return paths


PATHS = _reachable()


def _command_id(prefix: str) -> str:
    return f"cmd-voice-{prefix}-{next(_counter)}"


def _dispatch(holder: m1.Owned, name: str, command: dict[str, Any]) -> Any:
    return _dispatcher(holder).dispatch(
        _request(
            command,
            command_name=name,
            idempotency_key=command["commandId"],
            request_id=f"req-{command['commandId']}",
            expected_conversation=None,
        )
    )


def _start_command(command_id: str | None = None, **fields: Any) -> dict[str, Any]:
    """A start; `branchId=None` omits the branch (a new chat)."""
    command = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id or _command_id("start"),
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": PRINCIPAL,
        **fields,
    }
    return {key: value for key, value in command.items() if value is not None}


def _report_command(
    session_id: str, fact: str, expected_version: int, command_id: str | None = None, **fields: Any
) -> dict[str, Any]:
    command = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id or _command_id(fact),
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": PRINCIPAL,
        "voiceSessionId": session_id,
        "expectedVersion": expected_version,
        "fact": fact,
        **fields,
    }
    if fact == "capture_interrupted" and "interruption" not in fields:
        command["interruption"] = "sleep"
    return {key: value for key, value in command.items() if value is not None}


def _completed(response: Any) -> tuple[str, int]:
    """The session id and version a successful command states."""
    assert isinstance(response, SuccessResponseEnvelope), response
    envelope = response.result["command_result"]
    assert envelope["status"] == "completed"
    ref = envelope["resultRef"]
    assert ref.startswith("voice-session:")
    return ref.removeprefix("voice-session:"), envelope["currentVersion"]


def _refused(response: Any, code: str) -> None:
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == code, response.error


def _start(holder: m1.Owned, **fields: Any) -> str:
    session_id, version = _completed(_dispatch(holder, "StartVoiceSession", _start_command(**fields)))
    assert version == 1
    return session_id


def _report(holder: m1.Owned, session_id: str, fact: str, expected_version: int, **fields: Any) -> Any:
    return _dispatch(
        holder, "ReportVoiceSessionFact", _report_command(session_id, fact, expected_version, **fields)
    )


def _drive(holder: m1.Owned, state: str, playback: str = "idle", turn: str | None = None) -> tuple[str, int]:
    """A fresh session, moved to (state, playback, turn) by acknowledged facts only; the
    turn defaults to the one `thinking` and `ready` hold (running only in `thinking`)."""
    turn = turn or ("running" if state == "thinking" else "idle")
    session_id = _start(holder)
    version = 1
    for fact in PATHS[(state, playback, turn)]:
        _, version = _completed(_report(holder, session_id, fact, version))
    assert _point(holder, session_id) == (state, playback, turn)
    assert _state(holder, session_id) == (state, playback, version)
    return session_id, version


def _row(holder: m1.Owned, session_id: str) -> tuple[Any, ...]:
    """(state, playback, interruption, failure, version, conversation, branch, actor, turn)."""
    row = holder.connection.execute(
        "SELECT state, playback, interruption, failure, version, conversation_id, branch_id, actor_id, turn "
        "FROM omnivia_chat_voice_sessions WHERE workspace_id = ? AND voice_session_id = ?",
        (WORKSPACE_ID, session_id),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _state(holder: m1.Owned, session_id: str) -> tuple[str, str, int]:
    state, playback, _, _, version, *_ = _row(holder, session_id)
    return state, playback, version


def _point(holder: m1.Owned, session_id: str) -> Point:
    row = _row(holder, session_id)
    return row[0], row[1], row[8]


def _end(holder: m1.Owned, session_id: str, **fields: Any) -> None:
    state, _, version = _state(holder, session_id)
    if state != "ended":
        _completed(_report(holder, session_id, "ended", version, **fields))


def _ask(holder: m1.Owned, **fields: Any) -> Any:
    query = {
        "requestId": f"req-voice-query-{next(_counter)}",
        "workspaceId": WORKSPACE_ID,
        "actorId": PRINCIPAL,
        "conversationId": CONVERSATION_ID,
        **fields,
    }
    return _dispatcher(holder).dispatch(
        s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": QUERY, "query": query},
            request_id=query["requestId"],
            workspace_id=WORKSPACE_ID,
            purpose=CHAT_FAMILY_PURPOSES["chat.query"],
        )
    )


def _read(holder: m1.Owned, **fields: Any) -> dict[str, Any]:
    response = _ask(holder, **fields)
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["query_name"] == QUERY
    result = json.loads(json.dumps(response.result["query_result"]))
    validate_chat_query_result(QUERY, result)
    return result


def _fenced(holder: m1.Owned) -> Any:
    return fenced_transaction(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    )


def _writer(holder: m1.Owned) -> Any:
    return chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    )


def _other_conversation(holder: m1.Owned) -> None:
    """A second active conversation with its own root message and open branch."""
    with _writer(holder) as writer:
        writer.append_conversation(
            conversation_id=OTHER_CONVERSATION,
            state="active",
            graph_revision=1,
            latest_conversation_sequence=0,
            schema_version=1,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US,
            updated_at_us=BASE_US,
        )
        writer.update_conversation(
            conversation_id=OTHER_CONVERSATION,
            expected_graph_revision=1,
            graph_revision=1,
            latest_conversation_sequence=1,
            state="active",
            updated_at_us=BASE_US + 1,
        )
        writer.append_message(
            message_id="msg-voice-other-root",
            conversation_id=OTHER_CONVERSATION,
            role="user",
            author_type="human",
            author_id=PRINCIPAL,
            conversation_sequence=1,
            schema_version=1,
            content_hash="sha256:" + "c" * 64,
            completion_status="complete",
            visibility="standard",
            created_at_us=BASE_US + 2,
            committed_at_us=BASE_US + 2,
        )
        writer.append_branch(
            branch_id=OTHER_BRANCH,
            conversation_id=OTHER_CONVERSATION,
            origin_kind="original",
            initial_head_message_id="msg-voice-other-root",
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 3,
            created_conversation_sequence=1,
            schema_version=1,
        )


def _fork_branch(holder: m1.Owned) -> None:
    """A second open branch of the seeded conversation."""
    with _writer(holder) as writer:
        writer.append_branch(
            branch_id=FORK_BRANCH,
            conversation_id=CONVERSATION_ID,
            origin_kind="explicit_fork",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 5,
            created_conversation_sequence=1,
            schema_version=1,
            created_from_branch_id=BRANCH_ID,
            fork_source_message_id=ROOT_MESSAGE_ID,
        )


def _close_other_conversation(holder: m1.Owned, state: str) -> None:
    """Archive or tombstone the other conversation directly, as an older build could have."""
    with _writer(holder) as writer:
        writer.update_conversation(
            conversation_id=OTHER_CONVERSATION,
            expected_graph_revision=1,
            graph_revision=1,
            latest_conversation_sequence=1,
            state=state,
            updated_at_us=BASE_US + 10,
            archived_at_us=BASE_US + 10 if state == "archived" else None,
            tombstoned_at_us=BASE_US + 10 if state == "tombstoned" else None,
        )


_RAW_INSERT = (
    "INSERT INTO omnivia_chat_voice_sessions (workspace_id, voice_session_id, conversation_id, "
    "branch_id, actor_id, state, playback, turn, version, created_at_us, updated_at_us) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, 'idle', 1, ?, ?)"
)


def _raw_session(
    holder: m1.Owned,
    session_id: str,
    *,
    actor_id: str = PRINCIPAL,
    state: str = "connecting",
    playback: str = "idle",
    branch_id: str | None = BRANCH_ID,
) -> None:
    with _fenced(holder):
        holder.connection.execute(
            _RAW_INSERT,
            (WORKSPACE_ID, session_id, CONVERSATION_ID, branch_id, actor_id, state, playback, BASE_US, BASE_US),
        )


# --- lifecycle: every valid and every invalid transition -------------------------------


def test_every_fact_moves_exactly_what_the_contract_names_from_every_reachable_point(seeded: m1.Owned) -> None:
    assert set(STATE_FACTS) | set(PLAYBACK_FACTS) == set(_fact_vocabulary())
    assert {state for state, _, _ in PATHS} == set(STATES)
    assert len(PATHS) == 42  # every reachable (state, playback, turn) point, not a chosen subset
    for point in PATHS:
        for fact in (*STATE_FACTS, *PLAYBACK_FACTS):
            session_id, version = _drive(seeded, *point)
            response = _report(seeded, session_id, fact, version)
            expected = _expected(*point, fact)
            if expected is None:
                _refused(response, "conflict")
                assert _point(seeded, session_id) == point, (point, fact)
                assert _state(seeded, session_id)[2] == version, (point, fact)
            else:
                assert _completed(response) == (session_id, version + 1), (point, fact)
                assert _point(seeded, session_id) == expected, (point, fact)
                if expected[0] != "ended":  # the read Platform takes states the turn
                    assert _read(seeded)["session"]["turn"] == expected[2], (point, fact)
            _end(seeded, session_id)


def _fact_vocabulary() -> list[str]:
    schema = Path(__file__).resolve().parents[5] / "contracts" / "chat" / "v1" / "schemas" / "commands.schema.json"
    return list(json.loads(schema.read_text(encoding="utf-8"))["$defs"]["VoiceSessionFact"]["enum"])


def test_a_session_starts_connecting_and_a_turn_runs_only_on_acknowledgements(seeded: m1.Owned) -> None:
    assert _read(seeded) == {"found": False}
    session_id = _start(seeded)
    session = _read(seeded)["session"]
    assert (session["state"], session["playback"], session["version"]) == ("connecting", "idle", 1)
    assert {key: session[key] for key in ("voiceSessionId", "conversationId", "branchId", "actorId")} == {
        "voiceSessionId": session_id,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": PRINCIPAL,
    }
    version = 1
    for fact, state, playback in (
        ("readiness_confirmed", "ready", "idle"),
        ("capture_started", "listening", "idle"),
        ("capture_stopped", "review", "idle"),
        ("turn_submitted", "thinking", "idle"),
        ("playback_started", "thinking", "speaking"),
        ("playback_paused", "thinking", "paused"),
        ("playback_stopped", "thinking", "idle"),  # a press stops read-aloud first...
        ("turn_settled", "ready", "idle"),
        ("capture_started", "listening", "idle"),  # ...then capture starts
        ("capture_stopped", "review", "idle"),
        ("transcript_discarded", "ready", "idle"),
        ("ended", "ended", "idle"),
    ):
        _, version = _completed(_report(seeded, session_id, fact, version))
        assert _state(seeded, session_id) == (state, playback, version), fact
    # Ended is history: no live session remains, and a new one may start.
    assert _read(seeded) == {"found": False}
    assert _start(seeded) != session_id


def test_a_turn_settles_while_read_aloud_plays_and_stopping_read_aloud_stops_nothing_else(seeded: m1.Owned) -> None:
    """Refuter p2/p2b: the turn and read-aloud are separate (spec §1 item 2, §5.2)."""
    session_id, version = _drive(seeded, "thinking", "speaking")
    _, version = _completed(_report(seeded, session_id, "turn_settled", version))
    assert _state(seeded, session_id) == ("ready", "speaking", version)
    _end(seeded, session_id)
    session_id, version = _drive(seeded, "thinking", "speaking")
    _, version = _completed(_report(seeded, session_id, "playback_stopped", version))
    # Interrupt stops playback only: the turn still runs, so a second Send is refused.
    assert _state(seeded, session_id) == ("thinking", "idle", version)
    _refused(_report(seeded, session_id, "turn_submitted", version), "conflict")
    # And a press while read-aloud plays waits for its stop to be acknowledged.
    _end(seeded, session_id)
    session_id, version = _drive(seeded, "ready", "speaking")
    _refused(_report(seeded, session_id, "capture_started", version), "conflict")
    assert _read(seeded)["session"]["playback"] == "speaking"


def test_a_waiting_transcript_can_be_discarded_or_read_beside(seeded: m1.Owned) -> None:
    """Refuter p10/p10b: review leaves for ready, and read-aloud may play during review."""
    session_id, version = _drive(seeded, "review")
    _, version = _completed(_report(seeded, session_id, "playback_started", version))
    assert _state(seeded, session_id) == ("review", "speaking", version)
    _, version = _completed(_report(seeded, session_id, "transcript_discarded", version))
    assert _state(seeded, session_id) == ("ready", "speaking", version)


def _count(holder: m1.Owned, table: str) -> int:
    return int(holder.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_a_press_while_a_reply_streams_captures_and_the_reply_settling_mid_capture_leaves_it_listening(
    seeded: m1.Owned,
) -> None:
    """Owner decision B10 (c): Thinking takes a press, the reply's settle never ends or
    disturbs the capture, and the dictated draft waits for an explicit Send."""
    session_id, version = _drive(seeded, "thinking")
    _, version = _completed(_report(seeded, session_id, "capture_started", version))
    assert _point(seeded, session_id) == ("listening", "idle", "running")
    _refused(_report(seeded, session_id, "turn_submitted", version), "conflict")  # a turn still runs
    _, version = _completed(_report(seeded, session_id, "turn_settled", version))
    # The reply settled mid-recording: the session records it and keeps capturing.
    session = _read(seeded)["session"]
    assert (session["state"], session["turn"], session["version"]) == ("listening", "idle", version)
    save = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": _command_id("save"),
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "mode": "normal",
        "text": "the next message, dictated during the reply",
        "attachmentReferences": [],
        "contextReferences": [],
    }
    assert isinstance(_dispatch(seeded, "SaveDraft", save), SuccessResponseEnvelope)
    messages = _count(seeded, "omnivia_chat_messages")
    # Recording continues until the person stops it; then review waits for Send.
    _, version = _completed(_report(seeded, session_id, "capture_stopped", version))
    assert _point(seeded, session_id) == ("review", "idle", "idle")
    assert _count(seeded, "omnivia_chat_messages") == messages  # no fact sends the draft
    _, version = _completed(_report(seeded, session_id, "turn_submitted", version))
    assert _point(seeded, session_id) == ("thinking", "idle", "running")


def test_a_capture_stopped_before_the_reply_settles_waits_in_review_and_a_second_send_is_refused(
    seeded: m1.Owned,
) -> None:
    """B10 (c): the review of a capture made during a turn holds while that turn runs."""
    session_id, version = _drive(seeded, "thinking")
    for fact in ("capture_started", "capture_stopped"):
        _, version = _completed(_report(seeded, session_id, fact, version))
    assert _point(seeded, session_id) == ("review", "idle", "running")
    _refused(_report(seeded, session_id, "turn_submitted", version), "conflict")
    assert _state(seeded, session_id) == ("review", "idle", version)
    _, version = _completed(_report(seeded, session_id, "turn_settled", version))
    assert _point(seeded, session_id) == ("review", "idle", "idle")  # the transcript still waits
    _, version = _completed(_report(seeded, session_id, "turn_submitted", version))
    assert _point(seeded, session_id) == ("thinking", "idle", "running")
    # A discard while the turn runs shows Thinking again, never `ready` mid-turn.
    for fact in ("capture_started", "capture_stopped", "transcript_discarded"):
        _, version = _completed(_report(seeded, session_id, fact, version))
    assert _point(seeded, session_id) == ("thinking", "idle", "running")
    _, version = _completed(_report(seeded, session_id, "turn_settled", version))
    assert _point(seeded, session_id) == ("ready", "idle", "idle")


def test_a_stale_version_changes_nothing_and_a_replay_answers_from_the_settled_outcome(seeded: m1.Owned) -> None:
    session_id = _start(seeded)
    _refused(_report(seeded, session_id, "readiness_confirmed", 2), "conflict")
    assert _state(seeded, session_id) == ("connecting", "idle", 1)
    command = _report_command(session_id, "readiness_confirmed", 1)
    first = _dispatch(seeded, "ReportVoiceSessionFact", command)
    replay = _dispatch(seeded, "ReportVoiceSessionFact", command)
    assert _completed(first) == _completed(replay) == (session_id, 2)
    assert _state(seeded, session_id) == ("ready", "idle", 2)


def test_one_live_session_per_actor_and_conversation_and_a_replayed_start_opens_none(seeded: m1.Owned) -> None:
    command = _start_command()
    first = _completed(_dispatch(seeded, "StartVoiceSession", command))
    assert _completed(_dispatch(seeded, "StartVoiceSession", command)) == first
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command()), "conflict")
    assert seeded.connection.execute("SELECT COUNT(*) FROM omnivia_chat_voice_sessions").fetchone() == (1,)
    _end(seeded, first[0])
    assert _start(seeded) != first[0]


def _lost_capture_then_capture_elsewhere(holder: m1.Owned) -> tuple[str, int, str, int, dict[str, Any]]:
    """A listening in the seeded conversation, its stop lost; B in the other one, ready."""
    lost, lost_version = _drive(holder, "listening")
    elsewhere = {"conversationId": OTHER_CONVERSATION, "branchId": OTHER_BRANCH}
    other = _start(holder, **elsewhere)
    _, other_version = _completed(_report(holder, other, "readiness_confirmed", 1, **elsewhere))
    return lost, lost_version, other, other_version, elsewhere


def test_one_capture_owner_a_capture_elsewhere_interrupts_a_capture_whose_stop_was_lost(seeded: m1.Owned) -> None:
    """Refuter p1 and V1-3 item 3: one capture owner, and a lost `capture_stopped` blocks nothing."""
    _other_conversation(seeded)
    lost, lost_version, other, other_version, elsewhere = _lost_capture_then_capture_elsewhere(seeded)
    command = _report_command(other, "capture_started", other_version, **elsewhere)
    first = _completed(_dispatch(seeded, "ReportVoiceSessionFact", command))
    assert _state(seeded, other) == ("listening", "idle", other_version + 1)
    # Platform acknowledged B's source start, so A no longer owns the microphone.
    assert _row(seeded, lost)[:5] == ("interrupted", "idle", "owner", None, lost_version + 1)
    assert _read(seeded)["session"]["interruption"] == "owner"  # findable in its own conversation
    # A replayed capture start answers from its settled outcome and interrupts nothing again.
    assert _completed(_dispatch(seeded, "ReportVoiceSessionFact", command)) == first
    assert _state(seeded, lost) == ("interrupted", "idle", lost_version + 1)
    # Never resumed: the interrupted capture goes to review or a fresh check, never listening.
    _refused(_report(seeded, lost, "capture_started", lost_version + 1), "conflict")
    # The schema still holds one capturing session per actor.
    with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        seeded.connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET state = 'listening', interruption = NULL, "
            "version = version + 1 WHERE voice_session_id = ?",
            (lost,),
        )


def test_a_capture_lost_before_a_restart_is_interrupted_by_the_next_capture(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=m1.WORKSPACE_ID)
    holder = m1.take_ownership(path)
    try:
        gb05._seed_restart_workspace(holder)
        _other_conversation(holder)
        lost, lost_version, other, other_version, elsewhere = _lost_capture_then_capture_elsewhere(holder)
    finally:
        holder.connection.close()
    restarted = m1.take_ownership(path)
    try:
        assert _state(restarted, lost) == ("listening", "idle", lost_version)
        _completed(_report(restarted, other, "capture_started", other_version, **elsewhere))
        assert _row(restarted, lost)[:3] == ("interrupted", "idle", "owner")
        assert _state(restarted, other)[0] == "listening"
    finally:
        restarted.connection.close()


# --- failure, interruption and reconnection --------------------------------------------


def test_a_failure_states_its_reason_and_reconnection_rechecks_readiness_first(seeded: m1.Owned) -> None:
    for state, fact, reason in (
        ("ready", "readiness_failed", "readiness"),
        ("review", "readiness_failed", "readiness"),  # refuter F4: a permission or model loss found in review
        ("thinking", "readiness_failed", "readiness"),  # refuter F-B: and while a turn runs
        ("review", "transcriber_failed", "transcriber"),
        ("listening", "transcriber_failed", "transcriber"),
    ):
        session_id, version = _drive(seeded, state)
        _, version = _completed(_report(seeded, session_id, fact, version))
        assert _row(seeded, session_id)[:4] == ("failed", "idle", None, reason)
        assert _read(seeded)["session"]["failure"] == reason
        # The next press needs a freshly checked transcriber: never straight to listening.
        _refused(_report(seeded, session_id, "capture_started", version), "conflict")
        _, version = _completed(_report(seeded, session_id, "reconnecting", version))
        assert _row(seeded, session_id)[:4] == ("connecting", "idle", None, None)
        assert "failure" not in _read(seeded)["session"]
        _refused(_report(seeded, session_id, "capture_started", version), "conflict")
        _, version = _completed(_report(seeded, session_id, "readiness_confirmed", version))
        _, version = _completed(_report(seeded, session_id, "capture_started", version))
        assert _state(seeded, session_id)[0] == "listening"
        _end(seeded, session_id)


def test_a_read_aloud_failure_is_playback_state_and_leaves_the_session_as_it_was(seeded: m1.Owned) -> None:
    session_id, version = _drive(seeded, "thinking", "paused")
    _, version = _completed(_report(seeded, session_id, "playback_failed", version))
    assert _row(seeded, session_id)[:4] == ("thinking", "failed", None, None)
    assert _read(seeded)["session"]["playback"] == "failed"
    _, version = _completed(_report(seeded, session_id, "playback_started", version))
    assert _state(seeded, session_id) == ("thinking", "speaking", version)


@pytest.mark.parametrize("interruption", ["owner", "device", "permission", "lock", "sleep"])
def test_an_interruption_never_resumes_capture_on_its_own(seeded: m1.Owned, interruption: str) -> None:
    session_id, version = _drive(seeded, "listening")
    _, version = _completed(_report(seeded, session_id, "capture_interrupted", version, interruption=interruption))
    assert _row(seeded, session_id)[:3] == ("interrupted", "idle", interruption)
    assert _read(seeded)["session"]["interruption"] == interruption
    # Nothing moves it but a report, and no report takes it back to listening.
    assert _read(seeded)["session"]["version"] == version
    for fact in ("capture_started", "readiness_confirmed", "playback_started", "turn_submitted"):
        _refused(_report(seeded, session_id, fact, version), "conflict")
    assert _state(seeded, session_id) == ("interrupted", "idle", version)
    # Review/recovery, then a new acknowledged press.
    _, version = _completed(_report(seeded, session_id, "recovered", version))
    assert _row(seeded, session_id)[:3] == ("review", "idle", None)
    _, version = _completed(_report(seeded, session_id, "capture_started", version))
    assert _state(seeded, session_id)[0] == "listening"


def test_only_a_listening_capture_is_interrupted_and_the_reason_goes_with_that_fact_alone(seeded: m1.Owned) -> None:
    session_id, version = _drive(seeded, "listening")
    command = _report_command(session_id, "capture_interrupted", version)
    del command["interruption"]
    _refused(_dispatch(seeded, "ReportVoiceSessionFact", command), "invalid_request")
    _refused(_report(seeded, session_id, "capture_stopped", version, interruption="sleep"), "invalid_request")
    _refused(_report(seeded, session_id, "capture_interrupted", version, interruption="network"), "invalid_request")
    assert _state(seeded, session_id) == ("listening", "idle", version)
    _, version = _completed(_report(seeded, session_id, "capture_interrupted", version, interruption="device"))
    _, version = _completed(_report(seeded, session_id, "reconnecting", version))
    assert _row(seeded, session_id)[:3] == ("connecting", "idle", None)


# --- destination pinning ---------------------------------------------------------------


def test_a_session_never_moves_to_another_conversation_or_branch(seeded: m1.Owned) -> None:
    _other_conversation(seeded)
    _fork_branch(seeded)
    session_id, version = _drive(seeded, "listening")
    for conversation_id, branch_id in (
        (OTHER_CONVERSATION, OTHER_BRANCH),
        (CONVERSATION_ID, FORK_BRANCH),
        (CONVERSATION_ID, OTHER_BRANCH),
        (OTHER_CONVERSATION, BRANCH_ID),
    ):
        _refused(
            _report(
                seeded, session_id, "capture_stopped", version, conversationId=conversation_id, branchId=branch_id
            ),
            "conflict",
        )
    assert _row(seeded, session_id) == (
        "listening", "idle", None, None, version, CONVERSATION_ID, BRANCH_ID, PRINCIPAL, "idle",
    )
    assert _read(seeded, conversationId=OTHER_CONVERSATION) == {"found": False}
    for column, value in (("conversation_id", OTHER_CONVERSATION), ("branch_id", FORK_BRANCH), ("actor_id", "a-2")):
        with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match="never moves"):
            seeded.connection.execute(
                f"UPDATE omnivia_chat_voice_sessions SET {column} = ?, version = version + 1 "
                "WHERE voice_session_id = ?",
                (value, session_id),
            )
    # A session starts only on an open branch of its own conversation.
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(branchId=OTHER_BRANCH)), "conflict")
    # A session on another branch is a different session, never this one retargeted.
    _end(seeded, session_id)
    fork_session = _start(seeded, branchId=FORK_BRANCH)
    assert _read(seeded)["session"]["branchId"] == FORK_BRANCH
    assert _row(seeded, session_id)[5:7] == (CONVERSATION_ID, BRANCH_ID)
    assert fork_session != session_id


# --- access: principal, workspace, conversation ----------------------------------------


def test_commands_and_the_read_are_held_to_the_principal_workspace_and_idempotency_key(seeded: m1.Owned) -> None:
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(actorId="actor-other")), "invalid_request")
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(workspaceId="ws-other")), "invalid_request")
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(audio="AAAA")), "invalid_request")
    session_id = _start(seeded)
    _refused(_report(seeded, session_id, "ended", 1, actorId="actor-other"), "invalid_request")
    _refused(_report(seeded, session_id, "ended", 1, workspaceId="ws-other"), "invalid_request")
    _refused(_report(seeded, session_id, "ended", 1, transcript="hello"), "invalid_request")
    _refused(_report(seeded, session_id, "unmuted", 1), "invalid_request")
    mismatched = _report_command(session_id, "ended", 1)
    response = _dispatcher(seeded).dispatch(
        _request(mismatched, command_name="ReportVoiceSessionFact", idempotency_key="another-key",
                 request_id="req-voice-mismatch", expected_conversation=None)
    )
    _refused(response, "invalid_request")
    _refused(_ask(seeded, actorId="actor-other"), "invalid_request")
    _refused(_ask(seeded, workspaceId="ws-other"), "invalid_request")
    _refused(_ask(seeded, conversationId="conv-unknown"), "not_found")
    assert _state(seeded, session_id) == ("connecting", "idle", 1)


def test_another_actors_session_is_neither_read_nor_moved(seeded: m1.Owned) -> None:
    _raw_session(seeded, "voice-theirs", actor_id="actor-other")
    assert _read(seeded) == {"found": False}
    _refused(_report(seeded, "voice-theirs", "readiness_confirmed", 1), "conflict")
    assert _state(seeded, "voice-theirs") == ("connecting", "idle", 1)
    # Their live session does not block this actor's own.
    _start(seeded)


def test_the_session_id_is_server_issued_so_another_actors_reused_command_id_reveals_nothing(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuter p7: a WorkspaceScopedId is server-issued, never client-minted."""
    mine = _start(seeded, command_id="cmd-shared-id")
    assert "cmd-shared-id" not in mine
    monkeypatch.setattr(gb01, "PRINCIPAL", "actor-two")
    # Another principal's start under the same commandId is an ordinary start of its own.
    theirs = _start(seeded, command_id="cmd-shared-id", actorId="actor-two")
    assert theirs != mine
    assert (_row(seeded, mine)[7], _row(seeded, theirs)[7]) == (PRINCIPAL, "actor-two")
    assert _read(seeded, actorId="actor-two")["session"]["voiceSessionId"] == theirs
    _refused(_report(seeded, mine, "ended", 1, actorId="actor-two"), "conflict")
    assert _state(seeded, mine) == ("connecting", "idle", 1)


@pytest.mark.parametrize("closed", ["tombstoned", "archived"])
def test_an_archived_or_deleted_conversations_session_takes_ended_and_nothing_else(
    seeded: m1.Owned, closed: str
) -> None:
    """Refuter p4 and F2: a terminal Conversation leaves no permanent live session."""
    _other_conversation(seeded)
    elsewhere = {"conversationId": OTHER_CONVERSATION, "branchId": OTHER_BRANCH}
    session_id = _start(seeded, **elsewhere)
    version = 1
    for fact in ("readiness_confirmed", "capture_started"):
        _, version = _completed(_report(seeded, session_id, fact, version, **elsewhere))
    _close_other_conversation(seeded, closed)
    if closed == "tombstoned":
        _refused(_ask(seeded, conversationId=OTHER_CONVERSATION), "not_found")
    for fact in ("capture_stopped", "capture_interrupted", "playback_started"):
        _refused(_report(seeded, session_id, fact, version, **elsewhere), "conflict")
    # Access still holds: another actor or destination cannot end it.
    _refused(_report(seeded, session_id, "ended", version), "conflict")
    _refused(_report(seeded, session_id, "ended", version, actorId="actor-other", **elsewhere), "invalid_request")
    _end(seeded, session_id, **elsewhere)
    assert _state(seeded, session_id) == ("ended", "idle", version + 1)
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(**elsewhere)), "conflict")


@pytest.mark.parametrize("lifecycle", ["DeleteConversation", "ArchiveConversation"])
def test_deleting_or_archiving_a_conversation_ends_its_sessions_and_frees_the_capture_owner(
    seeded: m1.Owned, lifecycle: str
) -> None:
    """Refuter F1: a capture in a Conversation that goes away does not block every later one."""
    _other_conversation(seeded)
    elsewhere = {"conversationId": OTHER_CONVERSATION, "branchId": OTHER_BRANCH}
    gone = _start(seeded, **elsewhere)
    version = 1
    for fact in ("readiness_confirmed", "playback_started", "playback_failed", "capture_started"):
        _, version = _completed(_report(seeded, gone, fact, version, **elsewhere))
    assert _state(seeded, gone) == ("listening", "failed", version)
    command_id = _command_id(lifecycle)
    command = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": OTHER_CONVERSATION,
        "actorId": PRINCIPAL,
    }
    assert isinstance(_dispatch(seeded, lifecycle, command), SuccessResponseEnvelope)
    assert _row(seeded, gone)[:5] == ("ended", "idle", None, None, version + 1)
    if lifecycle == "DeleteConversation":
        _refused(_ask(seeded, conversationId=OTHER_CONVERSATION), "not_found")
    else:
        assert _read(seeded, conversationId=OTHER_CONVERSATION) == {"found": False}
    # The actor captures again in a live Conversation.
    _drive(seeded, "listening")


def test_a_wall_clock_stepped_back_past_the_last_report_neither_aborts_an_archive_nor_a_report(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuter F-A: 0089 keeps `updated_at_us` monotonic, so a late write clamps rather than aborts."""
    _other_conversation(seeded)
    elsewhere = {"conversationId": OTHER_CONVERSATION, "branchId": OTHER_BRANCH}
    here, here_version = _drive(seeded, "ready")
    gone = _start(seeded, **elsewhere)
    _, gone_version = _completed(_report(seeded, gone, "readiness_confirmed", 1, **elsewhere))
    last = _row_updated(seeded, gone)
    # Back past both sessions' last report, still after the conversations' own last change.
    monkeypatch.setattr(gb01, "WALL", gb01.WALL - timedelta(milliseconds=500))
    _completed(_report(seeded, here, "capture_started", here_version))
    assert _row_updated(seeded, here) == last
    command = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": _command_id("archive"),
        "workspaceId": WORKSPACE_ID,
        "conversationId": OTHER_CONVERSATION,
        "actorId": PRINCIPAL,
    }
    assert isinstance(_dispatch(seeded, "ArchiveConversation", command), SuccessResponseEnvelope)
    assert _state(seeded, gone) == ("ended", "idle", gone_version + 1)
    assert _row_updated(seeded, gone) == last


def _row_updated(holder: m1.Owned, session_id: str) -> int:
    return int(
        holder.connection.execute(
            "SELECT updated_at_us FROM omnivia_chat_voice_sessions WHERE voice_session_id = ?", (session_id,)
        ).fetchone()[0]
    )


def test_a_new_chat_gets_a_branch_less_session_that_its_first_send_ends_never_retargets(seeded: m1.Owned) -> None:
    """V1-3 gap 1: dictating the first message of a new chat, which has no branch yet."""
    assert isinstance(_dispatcher(seeded).dispatch(gb01._create_request()), SuccessResponseEnvelope)
    new_chat = {"conversationId": gb01.COLD_CONVERSATION_ID, "branchId": None}
    session_id = _start(seeded, **new_chat)
    assert "branchId" not in _read(seeded, conversationId=gb01.COLD_CONVERSATION_ID)["session"]
    version = 1
    for fact in ("readiness_confirmed", "capture_started", "capture_stopped"):
        _, version = _completed(_report(seeded, session_id, fact, version, **new_chat))
    # Delivery: the transcript goes to the Conversation's one draft, which names no branch (D2).
    save = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": _command_id("save"),
        "workspaceId": WORKSPACE_ID,
        "conversationId": gb01.COLD_CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "mode": "normal",
        "text": "the dictated first message",
        "attachmentReferences": [],
        "contextReferences": [],
    }
    assert isinstance(_dispatch(seeded, "SaveDraft", save), SuccessResponseEnvelope)
    # No retarget: a report that names a branch is not about this session.
    _refused(
        _report(seeded, session_id, "turn_submitted", version, conversationId=gb01.COLD_CONVERSATION_ID),
        "conflict",
    )
    # The explicit Send gives the chat its first branch, and ends the branch-less session.
    assert isinstance(_dispatcher(seeded).dispatch(gb01._first_send_request()), SuccessResponseEnvelope)
    assert _row(seeded, session_id)[:5] == ("ended", "idle", None, None, version + 1)
    assert _row(seeded, session_id)[6] is None  # still pinned to "no branch"
    assert _read(seeded, conversationId=gb01.COLD_CONVERSATION_ID) == {"found": False}
    _refused(_report(seeded, session_id, "turn_submitted", version + 1, **new_chat), "conflict")
    # The next press starts a new session, pinned to the branch the send created.
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(**new_chat)), "conflict")
    pinned = _start(seeded, conversationId=gb01.COLD_CONVERSATION_ID, branchId=gb01.COLD_BRANCH_ID)
    session = _read(seeded, conversationId=gb01.COLD_CONVERSATION_ID)["session"]
    assert (session["voiceSessionId"], session["branchId"]) == (pinned, gb01.COLD_BRANCH_ID)


def test_a_session_started_while_chats_turn_runs_reports_it_and_the_first_reply_settles_it(seeded: m1.Owned) -> None:
    """Named limit (refuter, cross-session): the successor of a new chat's first send starts with
    its turn idle; Platform reports `turn_submitted` right after readiness, and the first reply's
    later settle reaches the successor without disturbing a capture."""
    assert isinstance(_dispatcher(seeded).dispatch(gb01._create_request()), SuccessResponseEnvelope)
    new_chat = {"conversationId": gb01.COLD_CONVERSATION_ID, "branchId": None}
    first = _start(seeded, **new_chat)
    version = 1
    for fact in ("readiness_confirmed", "capture_started", "capture_stopped"):
        _, version = _completed(_report(seeded, first, fact, version, **new_chat))
    # The explicit first Send starts Chat's turn and ends the branch-less session.
    assert isinstance(_dispatcher(seeded).dispatch(gb01._first_send_request()), SuccessResponseEnvelope)
    assert _row(seeded, first)[0] == "ended"
    pinned = {"conversationId": gb01.COLD_CONVERSATION_ID, "branchId": gb01.COLD_BRANCH_ID}
    successor = _start(seeded, **pinned)
    _, version = _completed(_report(seeded, successor, "readiness_confirmed", 1, **pinned))
    assert _point(seeded, successor) == ("ready", "idle", "idle")  # starts idle: the named limit
    _, version = _completed(_report(seeded, successor, "turn_submitted", version, **pinned))
    assert _point(seeded, successor) == ("thinking", "idle", "running")
    _refused(_report(seeded, successor, "turn_submitted", version, **pinned), "conflict")
    # A press during the first reply; that reply's settle then reaches the successor.
    _, version = _completed(_report(seeded, successor, "capture_started", version, **pinned))
    _, version = _completed(_report(seeded, successor, "turn_settled", version, **pinned))
    session = _read(seeded, conversationId=gb01.COLD_CONVERSATION_ID)["session"]
    assert (session["voiceSessionId"], session["state"], session["turn"]) == (successor, "listening", "idle")


def test_a_conversation_with_a_branch_takes_no_branch_less_session(seeded: m1.Owned) -> None:
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(branchId=None)), "conflict")
    with pytest.raises(sqlite3.IntegrityError, match="only in a conversation with no branch"):
        _raw_session(seeded, "voice-branchless", branch_id=None)
    # Nor does a pinned session lose its branch, or a branch-less one gain one.
    _raw_session(seeded, "voice-pinned")
    with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match="never moves"):
        seeded.connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET branch_id = NULL, version = 2 "
            "WHERE voice_session_id = 'voice-pinned'"
        )


# --- migration 0089 --------------------------------------------------------------------


def test_0089_holds_identity_destination_and_lifecycle_and_no_audio(seeded: m1.Owned) -> None:
    columns = {row[1] for row in seeded.connection.execute("PRAGMA table_info(omnivia_chat_voice_sessions)")}
    # Identity, destination, state, playback, reason, version and times only: no audio,
    # transcript, device or path has a column to land in.
    assert columns == {
        "workspace_id", "voice_session_id", "conversation_id", "branch_id", "actor_id", "state",
        "playback", "turn", "interruption", "failure", "version", "created_at_us", "updated_at_us",
    }
    triggers = {
        row[0]
        for row in seeded.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'omnivia_chat_voice_sessions'"
        )
    }
    assert triggers == {f"omnivia_guard_chat_voice_sessions_{verb}" for verb in ("insert", "update", "delete")}
    for state, playback in (("listening", "idle"), ("connecting", "speaking")):
        with pytest.raises(sqlite3.IntegrityError, match="starts connecting"):
            _raw_session(seeded, "voice-born-wrong", state=state, playback=playback)
    with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match="starts connecting"):
        seeded.connection.execute(
            _RAW_INSERT.replace("'idle', 1", "'running', 1"),
            (WORKSPACE_ID, "voice-born-running", CONVERSATION_ID, BRANCH_ID, PRINCIPAL, "connecting", "idle",
             BASE_US, BASE_US),
        )
    _raw_session(seeded, "voice-raw")
    for statement, match in (
        ("UPDATE omnivia_chat_voice_sessions SET state = 'interrupted', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'failed', failure = 'playback', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'listening', playback = 'speaking', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'ended', playback = 'paused', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'thinking', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'ready', turn = 'running', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET turn = 'streaming', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'ready', version = 3", "advance by one"),
        ("DELETE FROM omnivia_chat_voice_sessions", "forbids DELETE"),
    ):
        with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match=match):
            seeded.connection.execute(statement + " WHERE voice_session_id = 'voice-raw'")
    with _fenced(seeded):
        seeded.connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET state = 'ended', version = 2 WHERE voice_session_id = 'voice-raw'"
        )
    with _fenced(seeded), pytest.raises(sqlite3.IntegrityError, match="terminal"):
        seeded.connection.execute(
            "UPDATE omnivia_chat_voice_sessions SET state = 'ready', version = 3 WHERE voice_session_id = 'voice-raw'"
        )
    with pytest.raises(sqlite3.Error, match="unguarded INSERT|no such function|not authorized"):
        seeded.connection.execute(
            _RAW_INSERT,
            (WORKSPACE_ID, "voice-unfenced", CONVERSATION_ID, BRANCH_ID, PRINCIPAL, "connecting", "idle", 1, 1),
        )


def test_0089_upgrades_a_0088_workspace_and_a_session_then_starts(tmp_path: Path) -> None:
    path = tmp_path / "workspace-through-0088.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(88):
        m1.bootstrap_and_migrate(path, workspace_id=m1.WORKSPACE_ID)
        holder = m1.take_ownership(path)
        try:
            gb05._seed_restart_workspace(holder)
            assert holder.connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name = 'omnivia_chat_voice_sessions'"
            ).fetchone() == (0,)
        finally:
            holder.connection.close()

    assert [migration.version for migration in t34.apply_remaining_migrations(path)] == [89, 90, 91, 92]
    upgraded = m1.take_ownership(path)
    try:
        assert _read(upgraded) == {"found": False}
        session_id = _start(upgraded)
        _completed(_report(upgraded, session_id, "readiness_confirmed", 1))
        assert _read(upgraded)["session"]["state"] == "ready"
    finally:
        upgraded.connection.close()
