"""T-0665 acceptance for durable delegated Agent Runs and mailbox continuation."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.service.chat_agent_runs import (
    CHAT_AGENT_HANDOFF_SNAPSHOT_MAXIMUM,
    CHAT_AGENT_RUN_SNAPSHOT_MAXIMUM,
    AgentRunConflict,
    AgentRunMailboxMessage,
    ChatAgentHandoff,
    ChatAgentRun,
    agent_handoff_snapshot_projection,
    agent_run_projection,
    agent_run_snapshot_projection,
    deliver_mailbox_message,
    enqueue_mailbox_message,
    heartbeat_agent_run,
    mark_agent_run_terminal,
    open_agent_run,
    record_agent_handoff,
)
from omnivia_core_runtime.service.chat_tool_lifecycle import open_chat_turn
from omnivia_core_runtime.service.chat_turn_run_admission import run_for_generation_job
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

RUN_ID = "agent-run-t0665-1"
RUNTIME_NAME = "claude-code"
RUNTIME_VERSION = "runtime-v1"
ACTOR_ID = "actor-chat-delegator"
PARENT_TURN_ID = "turn-agent-parent"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[manifest.m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=manifest.WORKSPACE_ID)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    open_chat_turn(
        holder.connection,
        holder.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        turn_id=PARENT_TURN_ID,
        now_us=manifest.BASE_US + 30,
    )
    yield holder
    holder.connection.close()


def _open_run(
    holder: manifest.m1.Owned,
    *,
    agent_run_id: str = RUN_ID,
    display_name: str = "Claude helper",
    mode: str = "continuable",
    configuration: Mapping[str, object] | None = None,
    now_us: int = manifest.BASE_US + 200,
    parent_generation_job_id: str | None = manifest.JOB_ID,
    parent_turn_id: str | None = PARENT_TURN_ID,
) -> ChatAgentRun:
    return open_agent_run(
        holder.connection,
        holder.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=holder.generation,
        conversation_id=manifest.CONVERSATION_ID,
        agent_run_id=agent_run_id,
        parent_generation_job_id=parent_generation_job_id,
        parent_turn_id=parent_turn_id,
        runtime_name=RUNTIME_NAME,
        runtime_version=RUNTIME_VERSION,
        display_name=display_name,
        mode=mode,
        configuration=configuration or {"profile": "safe-default"},
        created_by_actor_id=ACTOR_ID,
        now_us=now_us,
    )


def _enqueue(
    holder: manifest.m1.Owned,
    *,
    agent_run_id: str = RUN_ID,
    mailbox_message_id: str = "mailbox-t0665-1",
    idempotency_key: str = "mailbox-idem-t0665-1",
    direction: str = "to_agent",
    payload: Mapping[str, object] | None = None,
    now_us: int = manifest.BASE_US + 210,
) -> AgentRunMailboxMessage:
    return enqueue_mailbox_message(
        holder.connection,
        holder.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=holder.generation,
        agent_run_id=agent_run_id,
        mailbox_message_id=mailbox_message_id,
        direction=direction,
        idempotency_key=idempotency_key,
        sender_actor_id=ACTOR_ID,
        payload=payload or {"text": "please continue"},
        now_us=now_us,
    )


def _record_handoff(
    holder: manifest.m1.Owned,
    *,
    child_agent_run_id: str = RUN_ID,
    reason: str = "The review specialist owns the next bounded step.",
    carried_context_labels: tuple[str, ...] = ("Reviewed diff", "Open risk"),
    now_us: int = manifest.BASE_US + 205,
) -> ChatAgentHandoff:
    parent_run_id = run_for_generation_job(
        holder.connection,
        workspace_id=manifest.WORKSPACE_ID,
        generation_job_id=manifest.JOB_ID,
    )
    assert parent_run_id is not None
    return record_agent_handoff(
        holder.connection,
        holder.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=holder.generation,
        conversation_id=manifest.CONVERSATION_ID,
        parent_run_id=parent_run_id,
        parent_generation_job_id=manifest.JOB_ID,
        child_agent_run_id=child_agent_run_id,
        reason=reason,
        carried_context_labels=carried_context_labels,
        now_us=now_us,
    )


def test_agent_run_identity_survives_duplicate_display_names(
    owned: manifest.m1.Owned,
) -> None:
    first = _open_run(owned, agent_run_id="agent-run-t0665-a", display_name="Claude")
    second = _open_run(
        owned,
        agent_run_id="agent-run-t0665-b",
        display_name="Claude",
        now_us=manifest.BASE_US + 201,
    )

    assert first.agent_run_id != second.agent_run_id
    projected = agent_run_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
    )
    assert {item["agentRunId"] for item in projected} == {
        "agent-run-t0665-a",
        "agent-run-t0665-b",
    }
    assert {item["displayName"] for item in projected} == {"Claude"}


def test_open_agent_run_replay_is_idempotent_and_identity_strict(
    owned: manifest.m1.Owned,
) -> None:
    first = _open_run(owned)
    replay = _open_run(owned)

    assert replay == first
    with pytest.raises(AgentRunConflict):
        _open_run(owned, display_name="Different visible label")


def test_parented_agent_run_requires_the_exact_admitted_job_turn_run_relation(
    owned: manifest.m1.Owned,
) -> None:
    accepted = _open_run(owned)
    assert accepted.parent_generation_job_id == manifest.JOB_ID
    assert accepted.parent_turn_id == PARENT_TURN_ID

    for agent_run_id, parent_job, parent_turn in (
        ("agent-run-parent-missing-turn", manifest.JOB_ID, None),
        ("agent-run-parent-missing-job", None, PARENT_TURN_ID),
        ("agent-run-parent-wrong-job", "generation-job-other", PARENT_TURN_ID),
        ("agent-run-parent-wrong-turn", manifest.JOB_ID, "turn-other"),
    ):
        with pytest.raises(AgentRunConflict):
            _open_run(
                owned,
                agent_run_id=agent_run_id,
                parent_generation_job_id=parent_job,
                parent_turn_id=parent_turn,
            )

    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_agent_runs WHERE workspace_id = ?",
        (manifest.WORKSPACE_ID,),
    ).fetchone() == (1,)


def test_parented_agent_run_refuses_a_real_turn_without_an_admitted_run(
    tmp_path: Path,
) -> None:
    path = tmp_path / "unadmitted-parent.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=manifest.WORKSPACE_ID)
    holder = manifest.m1.take_ownership(path)
    try:
        manifest.seed_running_attempt(holder, admit=False)
        open_chat_turn(
            holder.connection,
            holder.identity,
            workspace_id=manifest.WORKSPACE_ID,
            fencing_generation=holder.generation,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            turn_id=PARENT_TURN_ID,
            now_us=manifest.BASE_US + 30,
        )

        with pytest.raises(AgentRunConflict, match="no admitted Chat Workflow Run"):
            _open_run(holder)

        assert holder.connection.execute(
            "SELECT COUNT(*) FROM omnivia_chat_agent_runs"
        ).fetchone() == (0,)
    finally:
        holder.connection.close()


def test_mailbox_message_is_durable_before_ack_and_replay_is_idempotent(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)

    first = _enqueue(owned)
    replay = _enqueue(owned)

    assert replay == first
    row = owned.connection.execute(
        "SELECT delivery_state, payload_json FROM omnivia_chat_agent_run_mailbox "
        "WHERE workspace_id = ? AND mailbox_message_id = ?",
        (manifest.WORKSPACE_ID, first.mailbox_message_id),
    ).fetchone()
    assert row[0] == "queued"
    assert json.loads(row[1]) == {"text": "please continue"}
    with pytest.raises(AgentRunConflict):
        _enqueue(
            owned,
            mailbox_message_id="mailbox-t0665-conflict",
            idempotency_key=first.idempotency_key,
        )


def test_one_shot_and_continuable_runs_have_distinct_input_rules(
    owned: manifest.m1.Owned,
) -> None:
    one_shot = _open_run(owned, agent_run_id="agent-run-t0665-one", mode="one_shot")
    continuable = _open_run(
        owned,
        agent_run_id="agent-run-t0665-cont",
        mode="continuable",
        now_us=manifest.BASE_US + 201,
    )

    _enqueue(
        owned,
        agent_run_id=one_shot.agent_run_id,
        mailbox_message_id="mailbox-t0665-one-1",
        idempotency_key="mailbox-idem-one-1",
    )
    with pytest.raises(AgentRunConflict):
        _enqueue(
            owned,
            agent_run_id=one_shot.agent_run_id,
            mailbox_message_id="mailbox-t0665-one-2",
            idempotency_key="mailbox-idem-one-2",
            now_us=manifest.BASE_US + 211,
        )

    first_continuation = _enqueue(
        owned,
        agent_run_id=continuable.agent_run_id,
        mailbox_message_id="mailbox-t0665-cont-1",
        idempotency_key="mailbox-idem-cont-1",
    )
    second_continuation = _enqueue(
        owned,
        agent_run_id=continuable.agent_run_id,
        mailbox_message_id="mailbox-t0665-cont-2",
        idempotency_key="mailbox-idem-cont-2",
        now_us=manifest.BASE_US + 211,
    )

    assert first_continuation.mailbox_message_id != second_continuation.mailbox_message_id


def test_mailbox_delivery_is_idempotent(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)
    message = _enqueue(owned)

    first = deliver_mailbox_message(
        owned.connection,
        owned.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=owned.generation,
        mailbox_message_id=message.mailbox_message_id,
        now_us=manifest.BASE_US + 220,
    )
    replay = deliver_mailbox_message(
        owned.connection,
        owned.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=owned.generation,
        mailbox_message_id=message.mailbox_message_id,
        now_us=manifest.BASE_US + 221,
    )

    assert first.delivery_state == "delivered"
    assert replay == first
    assert replay.delivered_at_us == manifest.BASE_US + 220


def test_terminal_agent_run_refuses_new_mailbox_and_heartbeat(
    owned: manifest.m1.Owned,
) -> None:
    run = _open_run(owned)

    terminal = mark_agent_run_terminal(
        owned.connection,
        owned.identity,
        workspace_id=manifest.WORKSPACE_ID,
        fencing_generation=owned.generation,
        agent_run_id=run.agent_run_id,
        expected_version=run.version,
        state="succeeded",
        now_us=manifest.BASE_US + 230,
    )

    assert terminal.state == "succeeded"
    with pytest.raises(AgentRunConflict):
        _enqueue(owned, now_us=manifest.BASE_US + 231)
    with pytest.raises(AgentRunConflict):
        heartbeat_agent_run(
            owned.connection,
            owned.identity,
            workspace_id=manifest.WORKSPACE_ID,
            fencing_generation=owned.generation,
            agent_run_id=run.agent_run_id,
            expected_version=terminal.version,
            now_us=manifest.BASE_US + 232,
        )


def test_projection_is_bounded_and_does_not_copy_mailbox_payloads(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)
    _enqueue(owned, payload={"text": "private child-run instruction"})

    projected = agent_run_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
    )

    assert projected == (
        {
            "agentRunId": RUN_ID,
            "conversationId": manifest.CONVERSATION_ID,
            "runtime": {"name": RUNTIME_NAME, "version": RUNTIME_VERSION},
            "displayName": "Claude helper",
            "mode": "continuable",
            "state": "running",
            "heartbeatAtUs": manifest.BASE_US + 200,
            "queuedMailboxCount": 1,
        },
    )
    assert "private child-run instruction" not in json.dumps(projected, sort_keys=True)


def test_snapshot_projection_is_branch_scoped_minimal_and_drops_mailbox_data(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)
    _enqueue(owned, payload={"text": "private child-run instruction"})
    _open_run(
        owned,
        agent_run_id="agent-run-unparented",
        display_name="Unparented",
        parent_generation_job_id=None,
        parent_turn_id=None,
        now_us=manifest.BASE_US + 202,
    )

    projected, truncated = agent_run_snapshot_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
        parent_generation_job_ids=(manifest.JOB_ID,),
    )

    assert truncated is False
    assert projected == (
        {
            "agentRunId": RUN_ID,
            "parentGenerationJobId": manifest.JOB_ID,
            "runtime": {"name": RUNTIME_NAME, "version": RUNTIME_VERSION},
            "displayName": "Claude helper",
            "state": "running",
        },
    )
    encoded = json.dumps(projected, sort_keys=True)
    for protected in (
        "private child-run instruction",
        "queuedMailboxCount",
        "configuration",
        "createdByActorId",
        "heartbeatAtUs",
    ):
        assert protected not in encoded


def test_snapshot_projection_keeps_the_newest_bound_and_states_truncation(
    owned: manifest.m1.Owned,
) -> None:
    for number in range(CHAT_AGENT_RUN_SNAPSHOT_MAXIMUM + 2):
        _open_run(
            owned,
            agent_run_id=f"agent-run-bounded-{number:03d}",
            display_name=f"Helper {number:03d}",
            now_us=manifest.BASE_US + 300 + number,
        )

    projected, truncated = agent_run_snapshot_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
        parent_generation_job_ids=(manifest.JOB_ID,),
    )

    assert truncated is True
    assert len(projected) == CHAT_AGENT_RUN_SNAPSHOT_MAXIMUM
    assert projected[0]["agentRunId"] == "agent-run-bounded-002"
    assert projected[-1]["agentRunId"] == (
        f"agent-run-bounded-{CHAT_AGENT_RUN_SNAPSHOT_MAXIMUM + 1:03d}"
    )


def test_snapshot_projection_fails_closed_on_unsafe_display_text(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned, display_name="unsafe\nname")

    with pytest.raises(StorageError, match="display text is unreadable"):
        agent_run_snapshot_projection(
            owned.connection,
            workspace_id=manifest.WORKSPACE_ID,
            conversation_id=manifest.CONVERSATION_ID,
            parent_generation_job_ids=(manifest.JOB_ID,),
        )


def test_agent_handoff_is_durable_settled_idempotent_and_append_only(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)

    first = _record_handoff(owned)
    replay = _record_handoff(owned)

    assert replay == first
    assert first.reason == "The review specialist owns the next bounded step."
    assert first.carried_context_labels == ("Reviewed diff", "Open risk")
    with pytest.raises(AgentRunConflict, match="different facts"):
        _record_handoff(owned, reason="A different delegation reason.")
    with (
        pytest.raises(sqlite3.DatabaseError, match="append-only"),
        manifest.writer(owned),
    ):
        owned.connection.execute(
            "UPDATE omnivia_chat_agent_handoffs SET reason = 'changed' "
            "WHERE workspace_id = ? AND child_agent_run_id = ?",
            (manifest.WORKSPACE_ID, RUN_ID),
        )


def test_agent_handoff_requires_the_exact_admitted_relation_and_safe_display_facts(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)
    parent_run_id = run_for_generation_job(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        generation_job_id=manifest.JOB_ID,
    )
    assert parent_run_id is not None

    for overrides in (
        {"parent_run_id": "run-not-the-parent"},
        {"reason": "unsafe\nreason"},
        {"carried_context_labels": tuple(f"label-{index}" for index in range(17))},
        {"carried_context_labels": ("x" * 1025,)},
    ):
        arguments = {
            "parent_run_id": parent_run_id,
            "reason": "Safe reason",
            "carried_context_labels": ("Safe label",),
            **overrides,
        }
        with pytest.raises(AgentRunConflict):
            record_agent_handoff(
                owned.connection,
                owned.identity,
                workspace_id=manifest.WORKSPACE_ID,
                fencing_generation=owned.generation,
                conversation_id=manifest.CONVERSATION_ID,
                parent_generation_job_id=manifest.JOB_ID,
                child_agent_run_id=RUN_ID,
                now_us=manifest.BASE_US + 205,
                **arguments,
            )


def test_agent_handoff_projection_is_branch_scoped_bounded_and_has_no_routing_content(
    owned: manifest.m1.Owned,
) -> None:
    for number in range(CHAT_AGENT_HANDOFF_SNAPSHOT_MAXIMUM + 2):
        child = f"agent-run-handoff-{number:03d}"
        _open_run(
            owned,
            agent_run_id=child,
            display_name=f"Specialist {number:03d}",
            now_us=manifest.BASE_US + 300 + number,
        )
        _record_handoff(
            owned,
            child_agent_run_id=child,
            reason=f"Delegation {number:03d}",
            carried_context_labels=(f"Context {number:03d}",),
            now_us=manifest.BASE_US + 400 + number,
        )

    projected, truncated = agent_handoff_snapshot_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
        parent_generation_job_ids=(manifest.JOB_ID,),
    )

    assert truncated is True
    assert len(projected) == CHAT_AGENT_HANDOFF_SNAPSHOT_MAXIMUM
    assert projected[0]["childAgentRunId"] == "agent-run-handoff-002"
    assert projected[-1]["childAgentRunId"] == (
        f"agent-run-handoff-{CHAT_AGENT_HANDOFF_SNAPSHOT_MAXIMUM + 1:03d}"
    )
    assert agent_handoff_snapshot_projection(
        owned.connection,
        workspace_id=manifest.WORKSPACE_ID,
        conversation_id=manifest.CONVERSATION_ID,
        parent_generation_job_ids=("job-other-branch",),
    ) == ((), False)
    encoded = json.dumps(projected, sort_keys=True)
    for protected in ("mailbox", "command", "callback", "createdByActorId"):
        assert protected not in encoded


def test_agent_run_rows_reject_unguarded_mutation(
    owned: manifest.m1.Owned,
) -> None:
    _open_run(owned)

    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        owned.connection.execute(
            "UPDATE omnivia_chat_agent_runs "
            "SET state = 'cancelled' WHERE workspace_id = ? AND agent_run_id = ?",
            (manifest.WORKSPACE_ID, RUN_ID),
        )
