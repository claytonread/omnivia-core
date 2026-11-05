"""D4: the provider's own usage, recorded once per invocation and never guessed.

`test_chat_provider_usage.py` holds the table's own contract (append-only, NULL-is-not-zero).
This file is about the PRODUCER: the terminal provider event is the one place an invocation's
usage becomes a fact, so every test here drives a real executor stream and reads the row it
left behind.

Three properties, because each is a different way to be wrong:

* the provider's reported counts land, linked to the invocation, attempt, job and Run;
* silence is `unavailable` with NULLs -- never zeros, and never a partial report dressed as a
  total;
* a replayed terminal event adds no second row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service import chat_generation_executor as executor_module
from omnivia_core_runtime.service.b2_pilot_budget import remaining_tokens
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.chat_generation import BoundaryUnavailable
from omnivia_core_runtime.service.chat_provider_usage import (
    ReportedUsage,
    provider_usage_from_event,
    read_budget_state,
)
from test_chat_direction_continuation import Scripted, play, run, status, steer

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID


@pytest.fixture
def owned(tmp_path: Path) -> Any:
    path = tmp_path / "ws.sqlite"
    base.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: Any) -> Any:
    """The graph one Generation runs over: the queue row AND the head at the trigger.

    The head event is not decoration: the executor materialises the assistant message onto
    the branch head the job was created for, so a workspace whose head is still the root
    fails the stream for a reason that has nothing to do with usage.
    """
    base.seed_conversation_and_queue(owned)
    with base.writer(owned) as writer:
        writer.append_branch_head_event(
            event_id="head-event-usage-trigger",
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            head_version=2,
            previous_head_message_id=base.ROOT_MESSAGE_ID,
            new_head_message_id=base.TRIGGER_MESSAGE_ID,
            cause="user_message_appended",
            command_id="command-usage-trigger",
            graph_revision=1,
            conversation_sequence=2,
            actor_id=base.ACTOR_ID,
            occurred_at_us=base.BASE_US + 20,
            schema_version=1,
        )
        writer.update_branch_head(
            branch_id=base.BRANCH_ID,
            expected_head_version=1,
            head_version=2,
            current_head_message_id=base.TRIGGER_MESSAGE_ID,
            state="open",
        )
    return owned


def _observations(holder: Any) -> list[tuple[Any, ...]]:
    return holder.connection.execute(
        "SELECT state, input_tokens, output_tokens, cached_input_tokens, "
        "reasoning_tokens, provider_invocation_id, generation_job_id, "
        "generation_attempt_id, workflow_run_id "
        "FROM (SELECT usage_state AS state, input_tokens, output_tokens, "
        "cached_input_tokens, reasoning_tokens, provider_invocation_id, "
        "generation_job_id, generation_attempt_id, workflow_run_id "
        "FROM omnivia_provider_usage_observations ORDER BY reported_at_us)"
    ).fetchall()


# --- the parser, on its own -------------------------------------------------------------


def test_a_full_report_is_reported_with_both_legs() -> None:
    usage = provider_usage_from_event({
        "usage": {"reported": {"inputTokens": 12, "outputTokens": 34,
                               "cachedInputTokens": 5, "reasoningTokens": 2}}
    })
    assert usage == ReportedUsage("reported", 12, 34, 5, 2)


def test_silence_and_an_estimate_alone_are_both_unavailable() -> None:
    for event in ({}, {"usage": {}}, {"usage": {"estimated": {"inputTokens": 99}}}):
        assert provider_usage_from_event(event) == ReportedUsage("unavailable")


def test_one_reported_leg_is_not_a_total() -> None:
    """The allowance sums input and output, and an unknown leg is not a zero."""
    assert provider_usage_from_event(
        {"usage": {"reported": {"outputTokens": 34}}}
    ) == ReportedUsage("unavailable")


def test_a_count_outside_the_contract_bounds_is_not_a_measurement() -> None:
    for value in (-1, True, 100_000_001, "12", 1.5):
        assert provider_usage_from_event(
            {"usage": {"reported": {"inputTokens": value, "outputTokens": 1}}}
        ) == ReportedUsage("unavailable")


# --- the producer, through a real stream -------------------------------------------------


def test_a_terminal_event_records_the_invocations_usage_once(seeded: Any) -> None:
    run(seeded, Scripted(play("hello", finish={
        "eventType": "finish", "finishReason": "stop",
        "usage": {"reported": {"inputTokens": 11, "outputTokens": 7}},
    })))
    rows = _observations(seeded)
    assert len(rows) == 1
    state, input_tokens, output_tokens, cached, reasoning, invocation, job, attempt, run_id = rows[0]
    assert (state, input_tokens, output_tokens) == ("reported", 11, 7)
    assert (cached, reasoning) == (None, None)
    assert job == base.JOB_ID
    assert attempt.startswith("genatt-")
    assert invocation.startswith(("pvi-", "provider"))
    # The Run is read from the authoritative job identity, not carried into the event.
    assert run_id == seeded.connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs"
    ).fetchone()[0]


def test_a_provider_that_reports_nothing_records_unknown_not_zero(seeded: Any) -> None:
    run(seeded, Scripted(play("hello")))
    (row,) = _observations(seeded)
    assert row[0] == "unavailable"
    assert row[1] is None and row[2] is None


def test_a_failed_invocation_still_records_its_usage_state(seeded: Any) -> None:
    """An errored invocation consumed an unknown amount; the row says so."""
    run(seeded, Scripted(play("boom", finish={
        "eventType": "error", "errorCode": "provider-unavailable", "retryable": False,
        "statusClass": "server_error", "safeMessage": "the provider was unavailable",
    })))
    rows = _observations(seeded)
    assert rows and rows[0][0] == "unavailable"


# --- the arithmetic reads it -------------------------------------------------------------


def test_the_budget_state_sums_reports_and_counts_the_unresolved(seeded: Any) -> None:
    run(seeded, Scripted(play("hello", finish={
        "eventType": "finish", "finishReason": "stop",
        "usage": {"reported": {"inputTokens": 11, "outputTokens": 7}},
    })))
    run_id = str(seeded.connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs"
    ).fetchone()[0])
    state = read_budget_state(
        seeded.connection, workspace_id=WORKSPACE_ID, workflow_run_id=run_id
    )
    assert (state.consumed_tokens, state.unresolved_invocations) == (18, 0)
    assert remaining_tokens(B2_PILOT_V1, state) == B2_PILOT_V1.provider_tokens - 18


def test_an_unresolved_invocation_makes_the_remaining_allowance_unprovable(
    seeded: Any,
) -> None:
    run(seeded, Scripted(play("hello")))
    run_id = str(seeded.connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs"
    ).fetchone()[0])
    state = read_budget_state(
        seeded.connection, workspace_id=WORKSPACE_ID, workflow_run_id=run_id
    )
    assert state.unresolved_invocations == 1
    assert remaining_tokens(B2_PILOT_V1, state) is None


# --- missing usage is not zero, on the paths that write no observation --------------------


def _budget(holder: Any) -> Any:
    run_id = str(holder.connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs"
    ).fetchone()[0])
    return read_budget_state(
        holder.connection, workspace_id=WORKSPACE_ID, workflow_run_id=run_id
    )


def test_a_first_attempt_that_throws_mid_stream_leaves_the_allowance_unprovable(
    seeded: Any,
) -> None:
    """The invocation was made and reported nothing: unknown, never "consumed 0".

    The synthesized terminal event carries no invocation id and a first attempt records
    none on its row, so no observation is written -- and the budget read that counted only
    `unavailable` rows answered a full allowance.
    """
    def throws(request: Any) -> Any:
        common = {
            "invocationId": request.invocation_id,
            "attemptId": f"{request.invocation_id}.transport-1",
            "schemaVersion": 1,
            "occurredAt": "2055-01-01T00:00:01Z",
            "receivedAt": "2055-01-01T00:00:01Z",
        }
        yield {**common, "ordinal": 0, "eventType": "stream-start"}
        raise RuntimeError("the transport dropped")

    run(seeded, Scripted(throws))
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations"
    ).fetchone() == (1,)
    assert _observations(seeded) == []
    state = _budget(seeded)
    assert (state.consumed_tokens, state.unresolved_invocations) == (0, 1)
    assert remaining_tokens(B2_PILOT_V1, state) is None


def test_an_invocation_with_no_observation_yet_is_unresolved(seeded: Any) -> None:
    """In flight, or stopped (a stop writes no usage row): reported nothing, so unknown."""
    base.claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id=base.QUEUE_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
        lease_owner=base.LEASE_OWNER,
        now_us=base.BASE_US + 20,
    )
    base.chat.append_provider_invocation_once(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        invocation_id="provider-invocation-in-flight",
        conversation_id=base.CONVERSATION_ID,
        job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        configured_connection_id="provider-connection-manifest-1",
        configured_model_id="provider-model-manifest-1",
        created_at_us=base.BASE_US + 30,
    )
    state = _budget(seeded)
    assert (state.consumed_tokens, state.unresolved_invocations) == (0, 1)
    assert remaining_tokens(B2_PILOT_V1, state) is None


# --- a continued iteration's usage --------------------------------------------------------


def _reported(**legs: int) -> dict[str, Any]:
    return {"eventType": "finish", "finishReason": "stop",
            "usage": {"reported": {"inputTokens": legs["i"], "outputTokens": legs["o"]}}}


def test_a_continued_iteration_records_the_usage_its_provider_reported(seeded: Any) -> None:
    """A steer ends the first invocation at its boundary, which is not the terminal path.

    Usage was recorded only where a terminal event settles, so the first iteration's report
    was dropped and the steered Run read one invocation unresolved, a budget it could never
    prove, though both providers reported both legs.
    """
    run(seeded, Scripted(
        play("first", before_finish=steer(seeded), finish=_reported(i=10, o=5)),
        play("second", finish=_reported(i=20, o=7)),
    ))
    assert [row[:3] for row in _observations(seeded)] == [
        ("reported", 10, 5), ("reported", 20, 7),
    ]
    state = _budget(seeded)
    assert (state.consumed_tokens, state.unresolved_invocations) == (42, 0)
    assert remaining_tokens(B2_PILOT_V1, state) == B2_PILOT_V1.provider_tokens - 42


def test_a_boundary_whose_direction_is_refused_after_staging_records_its_usage_once(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staged, then refused: the attempt settles on the very finish the boundary recorded."""
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise BoundaryUnavailable("refused after staging")

    monkeypatch.setattr(executor_module, "apply_direction_continuation", refuse)
    run(seeded, Scripted(
        play("only", before_finish=steer(seeded), finish=_reported(i=10, o=5)),
    ))
    # It settles on that finish: a second report of one invocation would break 0085's
    # UNIQUE and fail the Generation's own settlement.
    assert status(seeded).state == "succeeded"
    assert [row[:3] for row in _observations(seeded)] == [("reported", 10, 5)]
    # The one unresolved invocation is the successor the boundary staged and never
    # dispatched: nothing reported for it, so it stays unknown -- the conservative reading.
    assert (_budget(seeded).consumed_tokens, _budget(seeded).unresolved_invocations) == (15, 1)
