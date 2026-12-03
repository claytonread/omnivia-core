"""B2 step-6 prerequisite: durable, idempotent pre-dispatch token reservations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.b2_pilot_budget import (
    REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    remaining_tokens,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_run_dispatch import prepare_run_dispatch
from omnivia_core_runtime.service.b2_token_reservation import (
    REASON_LEGACY_UNRESERVED_INVOCATION,
    REASON_RUN_DISPATCH_UNRESERVED,
    B2TokenReservationRefused,
    QualifiedAdmittedInput,
    prepare_provider_dispatch,
)
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
from omnivia_core_runtime.service.chat_turn_run_admission import (
    link_attempt_to_run_once,
)
from omnivia_core_runtime.storage import b2_admitted_input, b2_token_reservations, chat

from omnivia_core.chat_contract.v1 import to_canonical_json

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID
INVOCATION_ID = "provider-invocation-b2-reservation-1"
MANIFEST_ID = "request-manifest-b2-reservation-1"
MANIFEST_DIGEST = "sha256:" + "1" * 64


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
    prepare_run_dispatch(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        workflow_run_id=_run_id(holder),
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        dispatch_at_us=base.BASE_US + 29,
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


def _manifest_digest(body: dict[str, object]) -> str:
    return "sha256:" + sha256(to_canonical_json(body).encode("utf-8")).hexdigest()


def _prepare(holder: Any, **overrides: Any):
    input_tokens = overrides.pop("input_tokens", 100)
    admitted_input = overrides.pop(
        "admitted_input",
        QualifiedAdmittedInput(
            request_manifest_id=MANIFEST_ID,
            request_manifest_digest=MANIFEST_DIGEST,
            count_kind="exact",
            input_tokens=input_tokens,
            counter_id="provider-counter-b2",
            counter_version="v1",
            evidence_ref="qualification:provider-counter-b2-v1",
            qualified_at_us=base.BASE_US + 28,
        ),
    )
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
        "admitted_input": admitted_input,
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
    assert prepared.admitted_input.input_tokens == 100
    assert prepared.admitted_input.request_manifest_digest == MANIFEST_DIGEST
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
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_admitted_input_qualifications"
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


def test_conflicting_input_qualification_replay_is_refused(seeded: Any) -> None:
    first = _prepare(seeded)
    conflicting = replace(
        QualifiedAdmittedInput(
            request_manifest_id=MANIFEST_ID,
            request_manifest_digest=MANIFEST_DIGEST,
            count_kind="exact",
            input_tokens=100,
            counter_id="provider-counter-b2",
            counter_version="v1",
            evidence_ref="qualification:provider-counter-b2-v1",
            qualified_at_us=base.BASE_US + 28,
        ),
        evidence_ref="qualification:other-evidence",
    )
    with pytest.raises(
        b2_admitted_input.AdmittedInputQualificationConflict,
        match="different admitted-input qualification",
    ):
        _prepare(seeded, admitted_input=conflicting)
    assert b2_admitted_input.read_admitted_input_qualification(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        provider_invocation_id=INVOCATION_ID,
    ) == first.admitted_input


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
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_admitted_input_qualifications"
    ).fetchone() == (0,)


@pytest.mark.parametrize("count_kind", ["exact", "conservative_upper_bound"])
def test_exact_and_conservative_counts_reserve_the_stated_exposure(
    seeded: Any, count_kind: str
) -> None:
    qualified = QualifiedAdmittedInput(
        request_manifest_id=MANIFEST_ID,
        request_manifest_digest=MANIFEST_DIGEST,
        count_kind=count_kind,
        input_tokens=321,
        counter_id="provider-counter-b2",
        counter_version="v1",
        evidence_ref="qualification:provider-counter-b2-v1",
        qualified_at_us=base.BASE_US + 28,
    )
    prepared = _prepare(seeded, admitted_input=qualified, output_tokens=20)

    assert prepared.admitted_input.count_kind == count_kind
    assert prepared.admitted_input.input_tokens == 321
    assert prepared.reservation.input_tokens == 321
    assert prepared.reservation.total_tokens == 341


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


def test_an_attempt_without_a_b2_dispatch_reservation_cannot_reserve_tokens(
    seeded: Any,
) -> None:
    second_attempt = "generation-attempt-b2-reservation-unreserved"
    with base.writer(seeded) as writer:
        writer.append_generation_attempt(
            generation_attempt_id=second_attempt,
            conversation_id=base.CONVERSATION_ID,
            generation_job_id=base.JOB_ID,
            attempt_number=2,
            retry_of_attempt_id=base.ATTEMPT_ID,
            state="running",
            schema_version=1,
            started_at_us=base.BASE_US + 31,
        )
        assert (
            link_attempt_to_run_once(
                seeded.connection,
                workspace_id=WORKSPACE_ID,
                generation_job_id=base.JOB_ID,
                generation_attempt_id=second_attempt,
                turn_id=None,
                linked_at_us=base.BASE_US + 31,
            )
            == _run_id(seeded)
        )
    with pytest.raises(B2TokenReservationRefused) as caught:
        _prepare(
            seeded,
            invocation_id="provider-invocation-b2-reservation-unreserved",
            generation_attempt_id=second_attempt,
            admitted_input=QualifiedAdmittedInput(
                request_manifest_id="request-manifest-b2-reservation-unreserved",
                request_manifest_digest=MANIFEST_DIGEST,
                count_kind="exact",
                input_tokens=10,
                counter_id="provider-counter-b2",
                counter_version="v1",
                evidence_ref="qualification:provider-counter-b2-v1",
                qualified_at_us=base.BASE_US + 31,
            ),
            reserved_at_us=base.BASE_US + 31,
        )
    assert caught.value.decision.reason == REASON_RUN_DISPATCH_UNRESERVED
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations "
        "WHERE invocation_id = 'provider-invocation-b2-reservation-unreserved'"
    ).fetchone() == (0,)


def test_input_qualification_after_dispatch_reservation_is_refused_without_writes(
    seeded: Any,
) -> None:
    late = QualifiedAdmittedInput(
        request_manifest_id=MANIFEST_ID,
        request_manifest_digest=MANIFEST_DIGEST,
        count_kind="exact",
        input_tokens=100,
        counter_id="provider-counter-b2",
        counter_version="v1",
        evidence_ref="qualification:provider-counter-b2-v1",
        qualified_at_us=base.BASE_US + 30,
    )
    with pytest.raises(ValueError, match="qualified before dispatch-attempt"):
        _prepare(seeded, admitted_input=late)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations WHERE invocation_id = ?",
        (INVOCATION_ID,),
    ).fetchone() == (0,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_admitted_input_qualifications"
    ).fetchone() == (0,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_token_reservations"
    ).fetchone() == (0,)


def test_later_request_manifest_must_match_the_qualified_id_and_digest(
    seeded: Any,
) -> None:
    manifest_body = {"schemaVersion": 1, "kind": "test-b2-manifest"}
    manifest_digest = _manifest_digest(manifest_body)
    _prepare(
        seeded,
        admitted_input=QualifiedAdmittedInput(
            request_manifest_id=MANIFEST_ID,
            request_manifest_digest=manifest_digest,
            count_kind="exact",
            input_tokens=100,
            counter_id="provider-counter-b2",
            counter_version="v1",
            evidence_ref="qualification:provider-counter-b2-v1",
            qualified_at_us=base.BASE_US + 28,
        ),
    )
    with pytest.raises(sqlite3.IntegrityError, match="request manifest conflicts"), base.writer(
        seeded
    ) as writer:
        writer.append_request_manifest(
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            trigger_message_id=base.TRIGGER_MESSAGE_ID,
            provider_invocation_id=INVOCATION_ID,
            request_manifest_id=MANIFEST_ID,
            idempotency_key="b2-manifest-idempotency",
            manifest_body=manifest_body,
            manifest_digest="sha256:" + "f" * 64,
            created_at_us=base.BASE_US + 31,
        )
    assert chat.read_request_manifest(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_attempt_id=base.ATTEMPT_ID,
    ) is None
    with base.writer(seeded) as writer:
        writer.append_request_manifest(
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            trigger_message_id=base.TRIGGER_MESSAGE_ID,
            provider_invocation_id=INVOCATION_ID,
            request_manifest_id=MANIFEST_ID,
            idempotency_key="b2-manifest-idempotency",
            manifest_body=manifest_body,
            manifest_digest=manifest_digest,
            created_at_us=base.BASE_US + 31,
        )
    stored = chat.read_request_manifest(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_attempt_id=base.ATTEMPT_ID,
    )
    assert stored is not None
    assert stored.manifest_digest == manifest_digest


def test_storage_refuses_a_naked_token_reservation_without_qualification(
    seeded: Any,
) -> None:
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
        created_at_us=base.BASE_US + 30,
    )
    candidate = b2_token_reservations.ProviderTokenReservation(
        workspace_id=WORKSPACE_ID,
        reservation_id="reservation-b2-naked-input",
        workflow_run_id=_run_id(seeded),
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        provider_invocation_id=INVOCATION_ID,
        policy_digest=f"sha256:{B2_PILOT_V1.digest()}",
        input_tokens=100,
        output_tokens=200,
        total_tokens=300,
        reserved_at_us=base.BASE_US + 30,
    )
    with pytest.raises(
        sqlite3.IntegrityError, match="requires admitted-input qualification"
    ), base.writer(seeded):
        b2_token_reservations.transaction_local_writer(
            seeded.connection, workspace_id=WORKSPACE_ID
        ).append(candidate)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_token_reservations"
    ).fetchone() == (0,)


def test_reservations_are_append_only_even_for_the_service_writer(seeded: Any) -> None:
    _prepare(seeded)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), base.writer(seeded):
        seeded.connection.execute(
            "UPDATE omnivia_provider_token_reservations SET total_tokens = 1 "
            "WHERE provider_invocation_id = ?",
            (INVOCATION_ID,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), base.writer(seeded):
        seeded.connection.execute(
            "UPDATE omnivia_b2_admitted_input_qualifications SET input_tokens = 1 "
            "WHERE provider_invocation_id = ?",
            (INVOCATION_ID,),
        )
