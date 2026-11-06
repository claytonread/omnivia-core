"""V1-3c (R151.D14): Core's voice session over the public `chat.command` and `chat.query` seams.

Core owns the session's identity, lifecycle and valid transitions; Platform reports what it
observed. Every (state, fact) pair is driven through the real seam against a table written
here independently of the service's, and the session's destination, access and
no-auto-resume rules are each held to their own case. Reuses the GB-01 harness (`seeded`).
"""

# ruff: noqa: F811

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_offline_queue as gb05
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

STATES = (
    "connecting", "ready", "listening", "review", "thinking", "speaking", "paused",
    "interrupted", "failed", "ended",
)
#: The contract's `VoiceSessionFact` table, restated here rather than imported, so a
#: change to the service's table that the contract does not state fails this suite.
EXPECTED: dict[str, tuple[set[str], str]] = {
    "readiness_confirmed": ({"connecting"}, "ready"),
    "capture_started": ({"ready", "review", "speaking", "paused"}, "listening"),
    "capture_stopped": ({"listening"}, "review"),
    "turn_submitted": ({"ready", "review"}, "thinking"),
    "turn_settled": ({"thinking"}, "ready"),
    "playback_started": ({"ready", "thinking"}, "speaking"),
    "playback_paused": ({"speaking"}, "paused"),
    "playback_resumed": ({"paused"}, "speaking"),
    "playback_stopped": ({"speaking", "paused"}, "ready"),
    "capture_interrupted": ({"listening"}, "interrupted"),
    "recovered": ({"interrupted"}, "review"),
    "readiness_failed": ({"connecting", "ready"}, "failed"),
    "transcriber_failed": ({"listening", "review"}, "failed"),
    "playback_failed": ({"speaking", "paused"}, "failed"),
    "reconnecting": ({"interrupted", "failed"}, "connecting"),
    "ended": (set(STATES) - {"ended"}, "ended"),
}
#: The shortest acknowledged path from `connecting` to each state.
PATHS: dict[str, tuple[str, ...]] = {
    "connecting": (),
    "ready": ("readiness_confirmed",),
    "listening": ("readiness_confirmed", "capture_started"),
    "review": ("readiness_confirmed", "capture_started", "capture_stopped"),
    "thinking": ("readiness_confirmed", "turn_submitted"),
    "speaking": ("readiness_confirmed", "playback_started"),
    "paused": ("readiness_confirmed", "playback_started", "playback_paused"),
    "interrupted": ("readiness_confirmed", "capture_started", "capture_interrupted"),
    "failed": ("readiness_failed",),
    "ended": ("ended",),
}

_counter = iter(range(1, 1_000_000))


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
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id or _command_id("start"),
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": PRINCIPAL,
        **fields,
    }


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
    return command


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


def _drive(holder: m1.Owned, state: str) -> tuple[str, int]:
    """A fresh session, moved to `state` by acknowledged facts only."""
    session_id = _start(holder)
    version = 1
    for fact in PATHS[state]:
        _, version = _completed(_report(holder, session_id, fact, version))
    assert _row(holder, session_id)[0] == state
    return session_id, version


def _row(holder: m1.Owned, session_id: str) -> tuple[Any, ...]:
    row = holder.connection.execute(
        "SELECT state, interruption, failure, version, conversation_id, branch_id, actor_id "
        "FROM omnivia_chat_voice_sessions WHERE workspace_id = ? AND voice_session_id = ?",
        (WORKSPACE_ID, session_id),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _state(holder: m1.Owned, session_id: str) -> tuple[str, int]:
    state, _, _, version, *_ = _row(holder, session_id)
    return state, version


def _end(holder: m1.Owned, session_id: str) -> None:
    state, _, _, version, *_ = _row(holder, session_id)
    if state != "ended":
        _completed(_report(holder, session_id, "ended", version))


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


def _raw_session(holder: m1.Owned, session_id: str, *, actor_id: str = PRINCIPAL, state: str = "connecting") -> None:
    with _fenced(holder):
        holder.connection.execute(
            "INSERT INTO omnivia_chat_voice_sessions (workspace_id, voice_session_id, conversation_id, "
            "branch_id, actor_id, state, version, created_at_us, updated_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (WORKSPACE_ID, session_id, CONVERSATION_ID, BRANCH_ID, actor_id, state, BASE_US, BASE_US),
        )


# --- lifecycle: every valid and every invalid transition -------------------------------


def test_every_fact_moves_exactly_the_states_the_contract_names_and_no_other(seeded: m1.Owned) -> None:
    assert set(EXPECTED) == set(_fact_vocabulary())
    for state in STATES:
        for fact, (sources, target) in EXPECTED.items():
            session_id, version = _drive(seeded, state)
            response = _report(seeded, session_id, fact, version)
            if state in sources:
                assert _completed(response) == (session_id, version + 1), (state, fact)
                assert _row(seeded, session_id)[0] == target, (state, fact)
            else:
                _refused(response, "conflict")
                assert _state(seeded, session_id) == (state, version), (state, fact)
            _end(seeded, session_id)


def _fact_vocabulary() -> list[str]:
    schema = Path(__file__).resolve().parents[5] / "contracts" / "chat" / "v1" / "schemas" / "commands.schema.json"
    return list(json.loads(schema.read_text(encoding="utf-8"))["$defs"]["VoiceSessionFact"]["enum"])


def test_a_session_starts_connecting_and_a_turn_runs_only_on_acknowledgements(seeded: m1.Owned) -> None:
    assert _read(seeded) == {"found": False}
    session_id = _start(seeded)
    session = _read(seeded)["session"]
    assert session["state"] == "connecting" and session["version"] == 1
    assert {key: session[key] for key in ("voiceSessionId", "conversationId", "branchId", "actorId")} == {
        "voiceSessionId": session_id,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": PRINCIPAL,
    }
    version = 1
    for fact, state in (
        ("readiness_confirmed", "ready"),
        ("capture_started", "listening"),
        ("capture_stopped", "review"),
        ("turn_submitted", "thinking"),
        ("playback_started", "speaking"),
        ("playback_paused", "paused"),
        ("capture_started", "listening"),  # a press while paused stops playback
        ("capture_stopped", "review"),
        ("turn_submitted", "thinking"),
        ("turn_settled", "ready"),
        ("ended", "ended"),
    ):
        _, version = _completed(_report(seeded, session_id, fact, version))
        assert _row(seeded, session_id)[0] == state
    # Ended is history: no live session remains, and a new one may start.
    assert _read(seeded) == {"found": False}
    assert _start(seeded) != session_id


def test_a_stale_version_changes_nothing_and_a_replay_answers_from_the_settled_outcome(seeded: m1.Owned) -> None:
    session_id = _start(seeded)
    _refused(_report(seeded, session_id, "readiness_confirmed", 2), "conflict")
    assert _state(seeded, session_id) == ("connecting", 1)
    command = _report_command(session_id, "readiness_confirmed", 1)
    first = _dispatch(seeded, "ReportVoiceSessionFact", command)
    replay = _dispatch(seeded, "ReportVoiceSessionFact", command)
    assert _completed(first) == _completed(replay) == (session_id, 2)
    assert _state(seeded, session_id) == ("ready", 2)


def test_one_live_session_per_actor_and_conversation_and_a_replayed_start_opens_none(seeded: m1.Owned) -> None:
    command = _start_command()
    first = _completed(_dispatch(seeded, "StartVoiceSession", command))
    assert _completed(_dispatch(seeded, "StartVoiceSession", command)) == first
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command()), "conflict")
    assert seeded.connection.execute("SELECT COUNT(*) FROM omnivia_chat_voice_sessions").fetchone() == (1,)
    _end(seeded, first[0])
    assert _start(seeded) != first[0]


# --- failure, interruption and reconnection --------------------------------------------


def test_a_failure_states_its_reason_and_reconnection_rechecks_readiness_first(seeded: m1.Owned) -> None:
    for state, fact, reason in (
        ("ready", "readiness_failed", "readiness"),
        ("review", "transcriber_failed", "transcriber"),
        ("listening", "transcriber_failed", "transcriber"),
        ("paused", "playback_failed", "playback"),
    ):
        session_id, version = _drive(seeded, state)
        _, version = _completed(_report(seeded, session_id, fact, version))
        assert _row(seeded, session_id)[:3] == ("failed", None, reason)
        assert _read(seeded)["session"]["failure"] == reason
        # The next press needs a freshly checked transcriber: never straight to listening.
        _refused(_report(seeded, session_id, "capture_started", version), "conflict")
        _, version = _completed(_report(seeded, session_id, "reconnecting", version))
        assert _row(seeded, session_id)[:3] == ("connecting", None, None)
        assert "failure" not in _read(seeded)["session"]
        _refused(_report(seeded, session_id, "capture_started", version), "conflict")
        _, version = _completed(_report(seeded, session_id, "readiness_confirmed", version))
        _, version = _completed(_report(seeded, session_id, "capture_started", version))
        assert _row(seeded, session_id)[0] == "listening"
        _end(seeded, session_id)


@pytest.mark.parametrize("interruption", ["owner", "device", "permission", "lock", "sleep"])
def test_an_interruption_never_resumes_capture_on_its_own(seeded: m1.Owned, interruption: str) -> None:
    session_id, version = _drive(seeded, "listening")
    _, version = _completed(_report(seeded, session_id, "capture_interrupted", version, interruption=interruption))
    assert _row(seeded, session_id)[:2] == ("interrupted", interruption)
    assert _read(seeded)["session"]["interruption"] == interruption
    # Nothing moves it but a report, and no report takes it back to listening.
    assert _read(seeded)["session"]["version"] == version
    for fact in ("capture_started", "readiness_confirmed", "playback_resumed", "turn_submitted"):
        _refused(_report(seeded, session_id, fact, version), "conflict")
    assert _state(seeded, session_id) == ("interrupted", version)
    # Review/recovery, then a new acknowledged press.
    _, version = _completed(_report(seeded, session_id, "recovered", version))
    assert _row(seeded, session_id)[:2] == ("review", None)
    _, version = _completed(_report(seeded, session_id, "capture_started", version))
    assert _row(seeded, session_id)[0] == "listening"


def test_only_a_listening_capture_is_interrupted_and_the_reason_goes_with_that_fact_alone(seeded: m1.Owned) -> None:
    session_id, version = _drive(seeded, "listening")
    command = _report_command(session_id, "capture_interrupted", version)
    del command["interruption"]
    _refused(_dispatch(seeded, "ReportVoiceSessionFact", command), "invalid_request")
    _refused(_report(seeded, session_id, "capture_stopped", version, interruption="sleep"), "invalid_request")
    _refused(_report(seeded, session_id, "capture_interrupted", version, interruption="network"), "invalid_request")
    assert _state(seeded, session_id) == ("listening", version)
    _, version = _completed(_report(seeded, session_id, "capture_interrupted", version, interruption="device"))
    _, version = _completed(_report(seeded, session_id, "reconnecting", version))
    assert _row(seeded, session_id)[:2] == ("connecting", None)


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
    assert _row(seeded, session_id) == ("listening", None, None, version, CONVERSATION_ID, BRANCH_ID, PRINCIPAL)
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
    assert _row(seeded, session_id)[4:6] == (CONVERSATION_ID, BRANCH_ID)
    assert fork_session != session_id


# --- access: principal, workspace, conversation ----------------------------------------


def test_commands_and_the_read_are_held_to_the_principal_workspace_and_idempotency_key(seeded: m1.Owned) -> None:
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(actorId="actor-other")), "invalid_request")
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(workspaceId="ws-other")), "invalid_request")
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(audio="AAAA")), "invalid_request")
    # The session id is the commandId plus `.voice`, so it must still fit 128 characters.
    _refused(_dispatch(seeded, "StartVoiceSession", _start_command(command_id="c" * 123)), "invalid_request")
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
    assert _state(seeded, session_id) == ("connecting", 1)


def test_another_actors_session_is_neither_read_nor_moved(seeded: m1.Owned) -> None:
    _raw_session(seeded, "voice-theirs", actor_id="actor-other")
    assert _read(seeded) == {"found": False}
    _refused(_report(seeded, "voice-theirs", "readiness_confirmed", 1), "conflict")
    assert _state(seeded, "voice-theirs") == ("connecting", 1)
    # Their live session does not block this actor's own.
    assert _read(seeded, conversationId=CONVERSATION_ID) == {"found": False}
    _start(seeded)


def test_an_inaccessible_conversation_refuses_the_read_and_the_reports(seeded: m1.Owned) -> None:
    _other_conversation(seeded)
    session_id = _start(seeded, conversationId=OTHER_CONVERSATION, branchId=OTHER_BRANCH)
    with _writer(seeded) as writer:
        writer.update_conversation(
            conversation_id=OTHER_CONVERSATION,
            expected_graph_revision=1,
            graph_revision=1,
            latest_conversation_sequence=1,
            state="tombstoned",
            updated_at_us=BASE_US + 10,
            tombstoned_at_us=BASE_US + 10,
        )
    _refused(_ask(seeded, conversationId=OTHER_CONVERSATION), "not_found")
    _refused(
        _report(seeded, session_id, "ended", 1, conversationId=OTHER_CONVERSATION, branchId=OTHER_BRANCH),
        "conflict",
    )
    _refused(
        _dispatch(seeded, "StartVoiceSession", _start_command(conversationId=OTHER_CONVERSATION, branchId=OTHER_BRANCH)),
        "conflict",
    )


# --- migration 0089 --------------------------------------------------------------------


def test_0089_holds_identity_destination_and_lifecycle_and_no_audio(seeded: m1.Owned) -> None:
    columns = {row[1] for row in seeded.connection.execute("PRAGMA table_info(omnivia_chat_voice_sessions)")}
    # Identity, destination, state, reason, version and times only: no audio, transcript,
    # device or path has a column to land in.
    assert columns == {
        "workspace_id", "voice_session_id", "conversation_id", "branch_id", "actor_id", "state",
        "interruption", "failure", "version", "created_at_us", "updated_at_us",
    }
    triggers = {
        row[0]
        for row in seeded.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'omnivia_chat_voice_sessions'"
        )
    }
    assert triggers == {f"omnivia_guard_chat_voice_sessions_{verb}" for verb in ("insert", "update", "delete")}
    with pytest.raises(sqlite3.IntegrityError, match="starts connecting"):
        _raw_session(seeded, "voice-born-listening", state="listening")
    _raw_session(seeded, "voice-raw")
    for statement, match in (
        ("UPDATE omnivia_chat_voice_sessions SET state = 'interrupted', version = 2", "CHECK"),
        ("UPDATE omnivia_chat_voice_sessions SET state = 'ready', failure = 'readiness', version = 2", "CHECK"),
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
            "INSERT INTO omnivia_chat_voice_sessions (workspace_id, voice_session_id, conversation_id, "
            "branch_id, actor_id, state, version, created_at_us, updated_at_us) "
            "VALUES (?, 'voice-unfenced', ?, ?, ?, 'connecting', 1, 1, 1)",
            (WORKSPACE_ID, CONVERSATION_ID, BRANCH_ID, PRINCIPAL),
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

    assert [migration.version for migration in t34.apply_remaining_migrations(path)] == [89]
    upgraded = m1.take_ownership(path)
    try:
        assert _read(upgraded) == {"found": False}
        session_id = _start(upgraded)
        _completed(_report(upgraded, session_id, "readiness_confirmed", 1))
        assert _read(upgraded)["session"]["state"] == "ready"
    finally:
        upgraded.connection.close()
