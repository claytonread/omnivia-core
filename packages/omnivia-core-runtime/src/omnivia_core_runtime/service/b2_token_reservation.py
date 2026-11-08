"""Atomic provider invocation plus token reservation for the B2 enforced-budget slice.

This is a deliberately incomplete prerequisite, not B2 activation. It proves one durable
property the final dispatch path needs: a new provider invocation identity and its maximum
token exposure appear together or not at all. The caller still has to qualify the adapter's
input count and enforced output allowance before using this seam.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.b2_pilot_budget import DispatchDecision, may_dispatch
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1, PilotPolicy
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
from omnivia_core_runtime.storage import b2_token_reservations, chat

__all__ = [
    "B2TokenReservationRefused",
    "ProviderDispatchReservation",
    "prepare_provider_dispatch",
]

REASON_LEGACY_UNRESERVED_INVOCATION: Final = "legacy_unreserved_invocation"


class B2TokenReservationRefused(ValueError):
    """The dispatch cannot acquire a provable token reservation."""

    def __init__(self, decision: DispatchDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason or "token_reservation_refused")


@dataclass(frozen=True, slots=True)
class ProviderDispatchReservation:
    invocation: chat.ProviderInvocation
    reservation: b2_token_reservations.ProviderTokenReservation
    #: True only for the transaction that created both durable facts. A replay is
    #: reconciliation-only: without a durable provider outcome, it must not cause a
    #: second external invocation merely because the reservation call is idempotent.
    newly_reserved: bool


def _count(name: str, value: object, *, positive: bool) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < (1 if positive else 0)
        or value > 100_000_000
    ):
        kind = "positive" if positive else "non-negative"
        raise ValueError(f"{name} must be a {kind} bounded integer, found {value!r}")
    return value


def prepare_provider_dispatch(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    workflow_run_id: str,
    invocation_id: str,
    conversation_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    configured_connection_id: str,
    configured_model_id: str,
    input_tokens: int,
    output_tokens: int,
    reserved_at_us: int,
    policy: PilotPolicy = B2_PILOT_V1,
) -> ProviderDispatchReservation:
    """Atomically persist one new invocation and its maximum token exposure.

    An identical replay returns the existing pair. An invocation that predates a reservation
    is not retrofitted: it may already have escaped, so its exposure is unresolved and the
    caller must reconcile it instead of manufacturing a pre-dispatch fact after dispatch.
    """
    admitted_input = _count("input_tokens", input_tokens, positive=False)
    admitted_output = _count("output_tokens", output_tokens, positive=True)
    requested_tokens = admitted_input + admitted_output
    if requested_tokens > 100_000_000:
        raise ValueError("the reservation total exceeds the storage bound")
    policy_digest = f"sha256:{policy.digest()}"
    reservation_id = derive_id("b2-provider-token-reservation", workspace_id, invocation_id)

    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        reservation = b2_token_reservations.read_provider_token_reservation(
            connection,
            workspace_id=workspace_id,
            provider_invocation_id=invocation_id,
        )
        existing_invocation = chat.read_provider_invocation(
            connection, workspace_id=workspace_id, invocation_id=invocation_id
        )
        candidate = b2_token_reservations.ProviderTokenReservation(
            workspace_id=workspace_id,
            reservation_id=reservation_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            provider_invocation_id=invocation_id,
            policy_digest=policy_digest,
            input_tokens=admitted_input,
            output_tokens=admitted_output,
            total_tokens=requested_tokens,
            reserved_at_us=reserved_at_us,
        )
        if reservation is not None:
            stored = b2_token_reservations.transaction_local_writer(
                connection, workspace_id=workspace_id
            ).append(candidate)
            assert existing_invocation is not None  # 0094's foreign key
            return ProviderDispatchReservation(existing_invocation, stored, False)
        if existing_invocation is not None:
            raise B2TokenReservationRefused(
                DispatchDecision(False, None, REASON_LEGACY_UNRESERVED_INVOCATION)
            )

        decision = may_dispatch(
            policy,
            read_budget_state(
                connection,
                workspace_id=workspace_id,
                workflow_run_id=workflow_run_id,
            ),
            requested_tokens=requested_tokens,
        )
        if not decision.allowed:
            raise B2TokenReservationRefused(decision)

        invocation = chat.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append_provider_invocation(
            invocation_id=invocation_id,
            conversation_id=conversation_id,
            job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            configured_connection_id=configured_connection_id,
            configured_model_id=configured_model_id,
            created_at_us=reserved_at_us,
        )
        stored = b2_token_reservations.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append(candidate)
        return ProviderDispatchReservation(invocation, stored, True)
