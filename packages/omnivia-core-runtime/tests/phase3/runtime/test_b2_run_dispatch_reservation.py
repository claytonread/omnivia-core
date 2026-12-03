"""B2 step-6 prerequisite: durable Run clock, attempt, and workspace-slot reservation."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_run_dispatch import (
    REASON_ATTEMPTS_EXHAUSTED,
    REASON_EXECUTION_WINDOW_EXPIRED,
    REASON_PROVIDER_EXPOSURE_UNRESOLVED,
    REASON_RUN_NOT_TERMINAL,
    REASON_TOOL_EXPOSURE_UNRESOLVED,
    REASON_WORKSPACE_SLOT_OCCUPIED,
    B2RunDispatchRefused,
    B2RunDispatchReleaseRefused,
    prepare_run_dispatch,
    release_reconciled_run_dispatch_slot,
)
from omnivia_core_runtime.service.b2_token_reservation import (
    QualifiedAdmittedInput,
    prepare_provider_dispatch,
)
from omnivia_core_runtime.service.chat_run_lifecycle import record_run_terminal
from omnivia_core_runtime.service.chat_turn_run_admission import (
    link_attempt_to_run_once,
)
from omnivia_core_runtime.storage import b2_run_dispatch, chat

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID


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
    with base.writer(holder):
        assert (
            link_attempt_to_run_once(
                holder.connection,
                workspace_id=WORKSPACE_ID,
                generation_job_id=base.JOB_ID,
                generation_attempt_id=base.ATTEMPT_ID,
                turn_id=None,
                linked_at_us=base.BASE_US + 21,
            )
            is not None
        )
    yield holder
    holder.connection.close()


def _run_id(holder: Any, job_id: str = base.JOB_ID) -> str:
    return str(
        holder.connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
            (WORKSPACE_ID, job_id),
        ).fetchone()[0]
    )


def _prepare(holder: Any, **overrides: Any):
    values = {
        "workspace_id": WORKSPACE_ID,
        "fencing_generation": holder.generation,
        "workflow_run_id": _run_id(holder),
        "generation_job_id": base.JOB_ID,
        "generation_attempt_id": base.ATTEMPT_ID,
        "dispatch_at_us": base.BASE_US + 30,
    }
    values.update(overrides)
    return prepare_run_dispatch(holder.connection, holder.identity, **values)


def _append_linked_attempt(holder: Any, number: int, previous_id: str) -> str:
    attempt_id = f"generation-attempt-b2-dispatch-{number}"
    with base.writer(holder) as writer:
        writer.append_generation_attempt(
            generation_attempt_id=attempt_id,
            conversation_id=base.CONVERSATION_ID,
            generation_job_id=base.JOB_ID,
            attempt_number=number,
            retry_of_attempt_id=previous_id,
            state="running",
            schema_version=1,
            started_at_us=base.BASE_US + 20 + number,
        )
        assert (
            link_attempt_to_run_once(
                holder.connection,
                workspace_id=WORKSPACE_ID,
                generation_job_id=base.JOB_ID,
                generation_attempt_id=attempt_id,
                turn_id=None,
                linked_at_us=base.BASE_US + 20 + number,
            )
            == _run_id(holder)
        )
    return attempt_id


def _append_second_run(holder: Any) -> tuple[str, str, str]:
    job_id = "generation-job-b2-dispatch-2"
    attempt_id = "generation-attempt-b2-dispatch-other-1"
    key = "b2-dispatch-other-1"
    run_id = base.admit_seeded_generation(
        holder,
        job_id=job_id,
        key=key,
        now_us=base.BASE_US + 22,
    )
    with base.writer(holder) as writer:
        writer.append_generation_job(
            generation_job_id=job_id,
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            trigger_message_id=base.TRIGGER_MESSAGE_ID,
            graph_revision_observed=1,
            idempotency_key=key,
            schema_version=1,
            created_at_us=base.BASE_US + 23,
            updated_at_us=base.BASE_US + 23,
        )
        writer.append_generation_attempt(
            generation_attempt_id=attempt_id,
            conversation_id=base.CONVERSATION_ID,
            generation_job_id=job_id,
            attempt_number=1,
            state="running",
            schema_version=1,
            started_at_us=base.BASE_US + 24,
        )
        assert (
            link_attempt_to_run_once(
                holder.connection,
                workspace_id=WORKSPACE_ID,
                generation_job_id=job_id,
                generation_attempt_id=attempt_id,
                turn_id=None,
                linked_at_us=base.BASE_US + 24,
            )
            == run_id
        )
    return run_id, job_id, attempt_id


def _record_provider_terminal(holder: Any, *, usage: bool = True) -> None:
    prepare_provider_dispatch(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        workflow_run_id=_run_id(holder),
        invocation_id="provider-invocation-b2-dispatch-1",
        conversation_id=base.CONVERSATION_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        configured_connection_id="provider-connection-b2-dispatch-1",
        configured_model_id="provider-model-b2-dispatch-1",
        admitted_input=QualifiedAdmittedInput(
            request_manifest_id="request-manifest-b2-dispatch-1",
            request_manifest_digest="sha256:" + "2" * 64,
            count_kind="conservative_upper_bound",
            input_tokens=10,
            counter_id="provider-counter-b2",
            counter_version="v1",
            evidence_ref="qualification:provider-counter-b2-v1",
            qualified_at_us=base.BASE_US + 29,
        ),
        output_tokens=20,
        reserved_at_us=base.BASE_US + 31,
    )
    if usage:
        with base.writer(holder) as writer:
            writer.append_provider_usage_observation(
                chat.ProviderUsageObservation(
                    usage_id="usage-b2-dispatch-1",
                    generation_job_id=base.JOB_ID,
                    generation_attempt_id=base.ATTEMPT_ID,
                    provider_invocation_id="provider-invocation-b2-dispatch-1",
                    workflow_run_id=_run_id(holder),
                    usage_state=chat.USAGE_REPORTED,
                    input_tokens=8,
                    output_tokens=12,
                    cached_input_tokens=None,
                    reasoning_tokens=None,
                    reported_at_us=base.BASE_US + 40,
                )
            )


def _finish_run(holder: Any) -> None:
    with base.writer(holder):
        assert record_run_terminal(
            holder.connection,
            workspace_id=WORKSPACE_ID,
            run_id=_run_id(holder),
            attempt_id=base.ATTEMPT_ID,
            terminal_state="succeeded",
            now_us=base.BASE_US + 50,
        )


def _release(holder: Any, **overrides: Any):
    values = {
        "workspace_id": WORKSPACE_ID,
        "fencing_generation": holder.generation,
        "workflow_run_id": _run_id(holder),
        "released_at_us": base.BASE_US + 60,
    }
    values.update(overrides)
    return release_reconciled_run_dispatch_slot(
        holder.connection, holder.identity, **values
    )


def _record_tool_head(holder: Any, terminal: str) -> None:
    with base.writer(holder) as writer:
        writer.append_chat_turn(
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            turn_id="turn-b2-dispatch-tool",
            state="failed",
            created_at_us=base.BASE_US + 32,
            updated_at_us=base.BASE_US + 36,
            finished_at_us=base.BASE_US + 36,
        )
        writer.append_chat_turn_step(
            conversation_id=base.CONVERSATION_ID,
            turn_id="turn-b2-dispatch-tool",
            step_id="step-b2-dispatch-tool",
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            step_ordinal=1,
            step_kind="tool_call",
            state="failed",
            created_at_us=base.BASE_US + 32,
            updated_at_us=base.BASE_US + 36,
            finished_at_us=base.BASE_US + 36,
        )
        writer.append_chat_tool_call(
            conversation_id=base.CONVERSATION_ID,
            turn_id="turn-b2-dispatch-tool",
            step_id="step-b2-dispatch-tool",
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            tool_call_id="tool-call-b2-dispatch",
            tool_name="test.tool",
            tool_version="v1",
            registry_ref="test:tool",
            proposed_arguments={},
            post_policy_arguments={},
            executed_arguments_digest="sha256:" + "0" * 64,
            state="failed",
            policy_state="approved",
            failure_code="test_terminal",
            created_at_us=base.BASE_US + 32,
            updated_at_us=base.BASE_US + 36,
            finished_at_us=base.BASE_US + 36,
        )
        for sequence, state in enumerate(
            ("prepared", "policy_checking", "running", terminal), start=1
        ):
            writer.append_chat_tool_lifecycle_event(
                tool_call_id="tool-call-b2-dispatch",
                lifecycle_sequence=sequence,
                state=state,
                reason_code=("test_terminal" if state in {"failed", "outcome_unknown"} else None),
                occurred_at_us=base.BASE_US + 32 + sequence,
            )


def test_first_dispatch_reserves_one_clock_slot_and_attempt_atomically(seeded: Any) -> None:
    prepared = _prepare(seeded)

    assert prepared.newly_reserved is True
    assert prepared.window.first_dispatch_at_us == base.BASE_US + 30
    assert prepared.window.deadline_at_us == (
        base.BASE_US + 30 + B2_PILOT_V1.execution_window_ms * 1000
    )
    assert prepared.attempt.dispatch_ordinal == 1
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_windows"
    ).fetchone() == (1,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts"
    ).fetchone() == (1,)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), base.writer(seeded):
        seeded.connection.execute(
            "UPDATE omnivia_b2_run_dispatch_windows SET policy_digest = ?",
            ("sha256:" + "f" * 64,),
        )


def test_identical_replay_is_reconciliation_only(seeded: Any) -> None:
    first = _prepare(seeded)
    replay = _prepare(seeded, dispatch_at_us=base.BASE_US + 31)

    assert first.newly_reserved is True
    assert replay.newly_reserved is False
    assert replay.window == first.window
    assert replay.attempt == first.attempt
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts"
    ).fetchone() == (1,)


def test_exact_deadline_refuses_a_new_attempt_without_writing_it(seeded: Any) -> None:
    first = _prepare(seeded)
    second_attempt = _append_linked_attempt(seeded, 2, base.ATTEMPT_ID)

    with pytest.raises(B2RunDispatchRefused) as caught:
        _prepare(
            seeded,
            generation_attempt_id=second_attempt,
            dispatch_at_us=first.window.deadline_at_us,
        )
    assert caught.value.reason == REASON_EXECUTION_WINDOW_EXPIRED
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts"
    ).fetchone() == (1,)


def test_ninth_attempt_is_refused_without_writing_it(seeded: Any) -> None:
    _prepare(seeded)
    previous_id = base.ATTEMPT_ID
    for number in range(2, B2_PILOT_V1.generation_attempts + 1):
        attempt_id = _append_linked_attempt(seeded, number, previous_id)
        _prepare(
            seeded,
            generation_attempt_id=attempt_id,
            dispatch_at_us=base.BASE_US + 30 + number,
        )
        previous_id = attempt_id
    ninth = _append_linked_attempt(seeded, B2_PILOT_V1.generation_attempts + 1, previous_id)

    with pytest.raises(B2RunDispatchRefused) as caught:
        _prepare(
            seeded,
            generation_attempt_id=ninth,
            dispatch_at_us=base.BASE_US + 40,
        )
    assert caught.value.reason == REASON_ATTEMPTS_EXHAUSTED
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts"
    ).fetchone() == (B2_PILOT_V1.generation_attempts,)


def test_another_run_cannot_take_the_unreleased_workspace_slot(seeded: Any) -> None:
    _prepare(seeded)
    other_run_id, other_job_id, other_attempt_id = _append_second_run(seeded)

    with pytest.raises(B2RunDispatchRefused) as caught:
        _prepare(
            seeded,
            workflow_run_id=other_run_id,
            generation_job_id=other_job_id,
            generation_attempt_id=other_attempt_id,
            dispatch_at_us=base.BASE_US + 40,
        )
    assert caught.value.reason == REASON_WORKSPACE_SLOT_OCCUPIED
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_windows"
    ).fetchone() == (1,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_attempts"
    ).fetchone() == (1,)


def test_release_refuses_an_active_run_even_after_the_provider_settled(seeded: Any) -> None:
    _prepare(seeded)
    _record_provider_terminal(seeded)

    with pytest.raises(B2RunDispatchReleaseRefused) as caught:
        _release(seeded)
    assert caught.value.reason == REASON_RUN_NOT_TERMINAL
    assert b2_run_dispatch.read_active_dispatch_window(
        seeded.connection, workspace_id=WORKSPACE_ID
    ) is not None


def test_release_refuses_a_terminal_run_without_a_terminal_provider_observation(
    seeded: Any,
) -> None:
    _prepare(seeded)
    _record_provider_terminal(seeded, usage=False)
    _finish_run(seeded)

    with pytest.raises(B2RunDispatchReleaseRefused) as caught:
        _release(seeded)
    assert caught.value.reason == REASON_PROVIDER_EXPOSURE_UNRESOLVED


@pytest.mark.parametrize(
    ("tool_terminal", "released"),
    [("failed", True), ("outcome_unknown", False)],
)
def test_release_requires_a_resolved_tool_lifecycle_head(
    seeded: Any, tool_terminal: str, released: bool
) -> None:
    _prepare(seeded)
    _record_provider_terminal(seeded)
    _record_tool_head(seeded, tool_terminal)
    _finish_run(seeded)

    if not released:
        with pytest.raises(B2RunDispatchReleaseRefused) as caught:
            _release(seeded)
        assert caught.value.reason == REASON_TOOL_EXPOSURE_UNRESOLVED
        return
    assert _release(seeded).release_reason == "exposure_reconciled"


def test_reconciled_release_is_idempotent_and_frees_the_workspace_slot(seeded: Any) -> None:
    _prepare(seeded)
    _record_provider_terminal(seeded)
    _finish_run(seeded)

    first = _release(seeded)
    replay = _release(seeded, released_at_us=base.BASE_US + 61)
    assert replay == first
    assert b2_run_dispatch.read_active_dispatch_window(
        seeded.connection, workspace_id=WORKSPACE_ID
    ) is None

    other_run_id, other_job_id, other_attempt_id = _append_second_run(seeded)
    next_run = _prepare(
        seeded,
        workflow_run_id=other_run_id,
        generation_job_id=other_job_id,
        generation_attempt_id=other_attempt_id,
        dispatch_at_us=base.BASE_US + 70,
    )
    assert next_run.newly_reserved is True
