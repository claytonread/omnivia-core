"""B2 generated-content accounting at the real text and tool persistence seams."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.service.b2_generated_content import (
    CONTENT_KIND_TEXT_DELTA,
    CONTENT_KIND_TOOL_ARGUMENTS,
    B2GeneratedContentConflict,
    B2GeneratedContentLimitReached,
    observe_generated_content_if_active,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_run_dispatch import prepare_run_dispatch
from omnivia_core_runtime.service.chat_generation import (
    append_provider_generation_event,
    append_provider_text_delta,
)
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    open_chat_turn,
    record_tool_proposal,
)
from omnivia_core_runtime.storage import b2_generated_content, chat
from omnivia_core_runtime.storage.connection import authorised

from omnivia_core.chat_contract.v1 import to_canonical_json

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID
TURN_ID = "turn-b2-content-1"


def _provider_event(event_type: str, *, ordinal: int, **fields: Any) -> dict[str, Any]:
    event = {
        "invocationId": "provider-invocation-b2-content-1",
        "attemptId": "provider-transport-attempt-b2-content-1",
        "ordinal": ordinal,
        "eventType": event_type,
        "schemaVersion": 1,
        "occurredAt": "2055-01-01T00:00:00Z",
        "receivedAt": "2055-01-01T00:00:00Z",
    }
    event.update(fields)
    return event


@pytest.fixture
def seeded(tmp_path: Path) -> Iterator[Any]:
    path = tmp_path / "workspace.sqlite"
    base.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    base.seed_conversation_and_queue(holder)
    base.claim_queued_generation(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        queued_submission_id=base.QUEUE_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
        lease_owner=base.LEASE_OWNER,
        now_us=base.BASE_US + 20,
    )
    open_chat_turn(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        turn_id=TURN_ID,
        now_us=base.BASE_US + 21,
    )
    prepare_run_dispatch(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        workflow_run_id=_run_id(holder),
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        dispatch_at_us=base.BASE_US + 30,
    )
    append_provider_generation_event(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        provider_event=_provider_event(
            "stream-start", ordinal=0, providerEventId="provider-event-b2-content-start"
        ),
        now_us=base.BASE_US + 31,
    )
    yield holder
    holder.connection.close()


def _run_id(holder: Any) -> str:
    return str(
        holder.connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
            (WORKSPACE_ID, base.JOB_ID),
        ).fetchone()[0]
    )


def _append_text(
    holder: Any,
    text: str,
    *,
    chunk_ordinal: int,
    provider_ordinal: int,
    event_id: str,
) -> chat.GenerationEvent:
    return append_provider_text_delta(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        provider_event=_provider_event(
            "text-delta",
            ordinal=provider_ordinal,
            providerEventId=event_id,
            partId="provider-part-b2-content-1",
            delta=text,
        ),
        chunk_ordinal=chunk_ordinal,
        now_us=base.BASE_US + 40 + provider_ordinal,
    )


def _propose_tool(
    holder: Any,
    arguments: Mapping[str, Any],
    *,
    tool_call_id: str,
    step_ordinal: int,
) -> chat.ChatToolCall:
    return record_tool_proposal(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        turn_id=TURN_ID,
        step_id=f"step-{tool_call_id}",
        step_ordinal=step_ordinal,
        tool_call_id=tool_call_id,
        tool_name="chat.echo",
        tool_version="1",
        registry_ref="registry-b2-content-v1",
        proposed_arguments=arguments,
        now_us=base.BASE_US + 50 + step_ordinal,
    )


def _observations(holder: Any) -> tuple[b2_generated_content.GeneratedContentObservation, ...]:
    return b2_generated_content.read_run_content_observations(
        holder.connection,
        workspace_id=WORKSPACE_ID,
        workflow_run_id=_run_id(holder),
    )


def test_text_and_tool_arguments_share_one_durable_utf8_total(seeded: Any) -> None:
    arguments = {"query": "x"}
    _propose_tool(seeded, arguments, tool_call_id="toolcall-b2-content-1", step_ordinal=0)
    _append_text(
        seeded,
        "é",
        chunk_ordinal=0,
        provider_ordinal=1,
        event_id="provider-event-b2-content-text-1",
    )

    argument_bytes = len(to_canonical_json(arguments).encode("utf-8"))
    observations = _observations(seeded)
    assert [(item.content_kind, item.observed_bytes) for item in observations] == [
        (CONTENT_KIND_TOOL_ARGUMENTS, argument_bytes),
        (CONTENT_KIND_TEXT_DELTA, 2),
    ]
    assert [item.admitted_total_bytes for item in observations] == [
        argument_bytes,
        argument_bytes + 2,
    ]
    assert [item.content_ordinal for item in observations] == [1, 2]
    assert all(item.outcome == "admitted" for item in observations)


def test_text_delta_overrun_records_bytes_but_persists_no_excess_raw_content(
    seeded: Any,
) -> None:
    arguments = {"q": "x"}
    _propose_tool(seeded, arguments, tool_call_id="toolcall-b2-content-prefix", step_ordinal=0)
    argument_bytes = len(to_canonical_json(arguments).encode("utf-8"))
    admitted_text_bytes = B2_PILOT_V1.generated_content_bytes - argument_bytes - 2
    _append_text(
        seeded,
        "a" * admitted_text_bytes,
        chunk_ordinal=0,
        provider_ordinal=1,
        event_id="provider-event-b2-content-fill",
    )

    with pytest.raises(B2GeneratedContentLimitReached):
        _append_text(
            seeded,
            "éé",
            chunk_ordinal=1,
            provider_ordinal=2,
            event_id="provider-event-b2-content-overrun",
        )

    chunks = chat.read_generation_text_chunks(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
    )
    assert [chunk.text_content for chunk in chunks] == ["a" * admitted_text_bytes]
    refusal = next(item for item in _observations(seeded) if item.outcome == "limit_refused")
    assert (
        refusal.outcome,
        refusal.observed_bytes,
        refusal.admitted_bytes,
        refusal.admitted_total_bytes,
        refusal.overshoot_bytes,
    ) == ("limit_refused", 4, 0, B2_PILOT_V1.generated_content_bytes - 2, 2)


def test_control_and_usage_facts_remain_writable_after_content_refusal(
    seeded: Any,
) -> None:
    base.chat.append_provider_invocation_once(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        invocation_id="provider-invocation-b2-content-1",
        conversation_id=base.CONVERSATION_ID,
        job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        configured_connection_id="provider-connection-b2-content-1",
        configured_model_id="provider-model-b2-content-1",
        created_at_us=base.BASE_US + 30,
    )
    arguments = {"q": "x"}
    _propose_tool(
        seeded,
        arguments,
        tool_call_id="toolcall-b2-content-control-prefix",
        step_ordinal=0,
    )
    argument_bytes = len(to_canonical_json(arguments).encode("utf-8"))
    _append_text(
        seeded,
        "a" * (B2_PILOT_V1.generated_content_bytes - argument_bytes),
        chunk_ordinal=0,
        provider_ordinal=1,
        event_id="provider-event-b2-content-control-fill",
    )
    with pytest.raises(B2GeneratedContentLimitReached):
        _append_text(
            seeded,
            "x",
            chunk_ordinal=1,
            provider_ordinal=2,
            event_id="provider-event-b2-content-control-refused",
        )

    terminal = append_provider_generation_event(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        provider_event=_provider_event(
            "finish",
            ordinal=3,
            providerEventId="provider-event-b2-content-control-cancelled",
            finishReason="cancelled",
            cancellationState="cancelled",
            cancellationInitiator="caller",
            usage={"reported": {"inputTokens": 11, "outputTokens": 7}},
            responseMetadata={},
        ),
        now_us=base.BASE_US + 45,
    )

    assert terminal is not None
    assert terminal.event_type == "chat.generation.cancelled"
    assert seeded.connection.execute(
        "SELECT usage_state, input_tokens, output_tokens "
        "FROM omnivia_provider_usage_observations WHERE workspace_id = ?",
        (WORKSPACE_ID,),
    ).fetchone() == ("reported", 11, 7)
    assert seeded.connection.execute(
        "SELECT state FROM omnivia_chat_generation_jobs "
        "WHERE workspace_id = ? AND generation_job_id = ?",
        (WORKSPACE_ID, base.JOB_ID),
    ).fetchone() == ("cancelled",)


def test_tool_call_overrun_records_observation_but_never_persists_incomplete_call(
    seeded: Any,
) -> None:
    _append_text(
        seeded,
        "a" * (B2_PILOT_V1.generated_content_bytes - 2),
        chunk_ordinal=0,
        provider_ordinal=1,
        event_id="provider-event-b2-content-tool-fill",
    )
    arguments = {"x": 1}
    observed = len(to_canonical_json(arguments).encode("utf-8"))

    with pytest.raises(B2GeneratedContentLimitReached):
        _propose_tool(
            seeded,
            arguments,
            tool_call_id="toolcall-b2-content-overrun",
            step_ordinal=0,
        )

    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_tool_calls WHERE workspace_id = ?",
        (WORKSPACE_ID,),
    ).fetchone() == (0,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_turn_steps WHERE workspace_id = ?",
        (WORKSPACE_ID,),
    ).fetchone() == (0,)
    refusal = next(item for item in _observations(seeded) if item.outcome == "limit_refused")
    assert (refusal.content_kind, refusal.observed_bytes, refusal.overshoot_bytes) == (
        CONTENT_KIND_TOOL_ARGUMENTS,
        observed,
        observed - 2,
    )
    assert refusal.outcome == "limit_refused"


def test_identical_observation_replay_is_not_fresh_content_authority(seeded: Any) -> None:
    content = b"hello"
    source_id = derive_id("b2-content-test-replay", _run_id(seeded), base.ATTEMPT_ID)
    fields = {
        "workspace_id": WORKSPACE_ID,
        "workflow_run_id": _run_id(seeded),
        "generation_job_id": base.JOB_ID,
        "generation_attempt_id": base.ATTEMPT_ID,
        "content_kind": CONTENT_KIND_TEXT_DELTA,
        "source_id": source_id,
        "content": content,
        "observed_at_us": base.BASE_US + 60,
    }
    with base.writer(seeded):
        first = observe_generated_content_if_active(seeded.connection, **fields)
    with base.writer(seeded):
        replay = observe_generated_content_if_active(
            seeded.connection, **{**fields, "observed_at_us": base.BASE_US + 61}
        )

    assert first is not None and first.newly_observed is True
    assert replay is not None and replay.newly_observed is False
    assert replay.observation == first.observation
    assert len(_observations(seeded)) == 1


def test_active_b2_raw_replays_reject_a_missing_content_observation(seeded: Any) -> None:
    _append_text(
        seeded,
        "hello",
        chunk_ordinal=0,
        provider_ordinal=1,
        event_id="provider-event-b2-content-torn-replay",
    )
    arguments = {"query": "hello"}
    _propose_tool(seeded, arguments, tool_call_id="toolcall-b2-content-torn", step_ordinal=0)

    # Corruption injection: production keeps the ledger append-only. Removing the guard in
    # this isolated database lets the replay checks prove that raw rows cannot stand alone.
    with authorised(seeded.connection, mutations=True, ddl=True) as corruptor:
        corruptor.execute(
            "DROP TRIGGER omnivia_guard_b2_generated_content_observations_delete"
        )
        corruptor.execute("DELETE FROM omnivia_b2_generated_content_observations")

    rejected: list[str] = []
    try:
        _append_text(
            seeded,
            "hello",
            chunk_ordinal=0,
            provider_ordinal=1,
            event_id="provider-event-b2-content-torn-replay",
        )
    except B2GeneratedContentConflict:
        rejected.append("text")
    try:
        _propose_tool(
            seeded,
            arguments,
            tool_call_id="toolcall-b2-content-torn",
            step_ordinal=0,
        )
    except B2GeneratedContentConflict:
        rejected.append("tool")

    assert rejected == ["text", "tool"]
