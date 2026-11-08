"""B2 step-6 prerequisite: durable, idempotent pre-dispatch token reservations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.b2_pilot_budget import (
    REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    remaining_tokens,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_token_reservation import (
    REASON_LEGACY_UNRESERVED_INVOCATION,
    B2TokenReservationRefused,
    prepare_provider_dispatch,
)
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
from omnivia_core_runtime.storage import b2_token_reservations, chat

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID
INVOCATION_ID = "provider-invocation-b2-reservation-1"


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
    yield holder
    holder.connection.close()


def _run_id(holder: Any) -> str:
    return str(
        holder.connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
            (WORKSPACE_ID, base.JOB_ID),
        ).fetchone()[0]
    )


def _prepare(holder: Any, **overrides: Any):
    values = {
        "workspace_id": WORKSPACE_ID,
        "fencing_generation": holder.generation,
        "workflow_run_id": _run_id(holder),
        "invocation_id": INVOCATION_ID,
        "conversation_id": base.CONVERSATION_ID,
        "generation_job_id": base.JOB_ID,
        "generation_attempt_id": base.ATTEMPT_ID,
        "configured_connection_id": "provider-connection-b2-1",
        "configured_model_id": "provider-model-b2-1",
        "input_tokens": 100,
        "output_tokens": 200,
        "reserved_at_us": base.BASE_US + 30,
    }
    values.update(overrides)
    return prepare_provider_dispatch(
        holder.connection,
        holder.identity,
        **values,
    )


def test_invocation_and_reservation_are_one_atomic_budget_fact(seeded: Any) -> None:
    prepared = _prepare(seeded)

    assert prepared.newly_reserved is True
    assert prepared.invocation.invocation_id == INVOCATION_ID
    assert prepared.reservation.total_tokens == 300
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations WHERE invocation_id = ?",
        (INVOCATION_ID,),
    ).fetchone() == (1,)
    state = read_budget_state(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        workflow_run_id=_run_id(seeded),
    )
    assert (state.consumed_tokens, state.reserved_tokens, state.unresolved_invocations) == (
        0,
        300,
        0,
    )
    assert remaining_tokens(B2_PILOT_V1, state) == B2_PILOT_V1.provider_tokens - 300


def test_identical_replay_returns_one_reservation_without_new_dispatch_authority(
    seeded: Any,
) -> None:
    first = _prepare(seeded)
    replay = _prepare(seeded, reserved_at_us=base.BASE_US + 31)

    assert first.newly_reserved is True
    assert replay.newly_reserved is False
    assert replay.invocation == first.invocation
    assert replay.reservation == first.reservation
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_token_reservations"
    ).fetchone() == (1,)


def test_conflicting_replay_is_refused_without_changing_the_fact(seeded: Any) -> None:
    first = _prepare(seeded)
    with pytest.raises(
        b2_token_reservations.ProviderTokenReservationConflict,
        match="different token reservation",
    ):
        _prepare(seeded, output_tokens=201)
    assert b2_token_reservations.read_provider_token_reservation(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        provider_invocation_id=INVOCATION_ID,
    ) == first.reservation


def test_reservation_past_the_allowance_writes_neither_half(seeded: Any) -> None:
    with pytest.raises(B2TokenReservationRefused) as caught:
        _prepare(seeded, input_tokens=B2_PILOT_V1.provider_tokens, output_tokens=1)
    assert caught.value.decision.reason == REASON_RESERVATION_EXCEEDS_ALLOWANCE
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations WHERE invocation_id = ?",
        (INVOCATION_ID,),
    ).fetchone() == (0,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_token_reservations"
    ).fetchone() == (0,)


def test_reported_usage_replaces_the_reservation_with_actual_counts(seeded: Any) -> None:
    _prepare(seeded)
    with base.writer(seeded) as writer:
        writer.append_provider_usage_observation(
            chat.ProviderUsageObservation(
                usage_id="usage-b2-reservation-1",
                generation_job_id=base.JOB_ID,
                generation_attempt_id=base.ATTEMPT_ID,
                provider_invocation_id=INVOCATION_ID,
                workflow_run_id=_run_id(seeded),
                usage_state=chat.USAGE_REPORTED,
                input_tokens=80,
                output_tokens=120,
                cached_input_tokens=None,
                reasoning_tokens=None,
                reported_at_us=base.BASE_US + 40,
            )
        )
    state = read_budget_state(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        workflow_run_id=_run_id(seeded),
    )
    assert (state.consumed_tokens, state.reserved_tokens, state.unresolved_invocations) == (
        200,
        0,
        0,
    )


def test_unavailable_usage_retains_the_full_reservation(seeded: Any) -> None:
    _prepare(seeded)
    with base.writer(seeded) as writer:
        writer.append_provider_usage_observation(
            chat.ProviderUsageObservation(
                usage_id="usage-b2-reservation-unavailable",
                generation_job_id=base.JOB_ID,
                generation_attempt_id=base.ATTEMPT_ID,
                provider_invocation_id=INVOCATION_ID,
                workflow_run_id=_run_id(seeded),
                usage_state=chat.USAGE_UNAVAILABLE,
                input_tokens=None,
                output_tokens=None,
                cached_input_tokens=None,
                reasoning_tokens=None,
                reported_at_us=base.BASE_US + 40,
            )
        )
    state = read_budget_state(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        workflow_run_id=_run_id(seeded),
    )
    assert (state.consumed_tokens, state.reserved_tokens, state.unresolved_invocations) == (
        0,
        300,
        0,
    )


def test_an_existing_unreserved_invocation_is_not_retroactively_relabelled(seeded: Any) -> None:
    chat.append_provider_invocation_once(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        invocation_id=INVOCATION_ID,
        conversation_id=base.CONVERSATION_ID,
        job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        configured_connection_id="provider-connection-b2-1",
        configured_model_id="provider-model-b2-1",
        created_at_us=base.BASE_US + 29,
    )
    with pytest.raises(B2TokenReservationRefused) as caught:
        _prepare(seeded)
    assert caught.value.decision.reason == REASON_LEGACY_UNRESERVED_INVOCATION
    state = read_budget_state(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        workflow_run_id=_run_id(seeded),
    )
    assert state.unresolved_invocations == 1


def test_reservations_are_append_only_even_for_the_service_writer(seeded: Any) -> None:
    _prepare(seeded)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), base.writer(seeded):
        seeded.connection.execute(
            "UPDATE omnivia_provider_token_reservations SET total_tokens = 1 "
            "WHERE provider_invocation_id = ?",
            (INVOCATION_ID,),
        )
