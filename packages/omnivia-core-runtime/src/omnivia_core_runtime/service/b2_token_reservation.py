"""Atomic provider invocation plus token reservation for the B2 enforced-budget slice.

This is a deliberately incomplete prerequisite, not B2 activation. It proves one durable
property the final dispatch path needs: a qualified admitted-input count, new provider
invocation identity, and maximum token exposure appear together or not at all. The caller
still has to obtain accepted counter evidence and qualify the adapter's enforced output
allowance before using this seam.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.b2_pilot_budget import DispatchDecision, may_dispatch
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1, PilotPolicy
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
from omnivia_core_runtime.storage import (
    b2_admitted_input,
    b2_run_dispatch,
    b2_token_reservations,
    chat,
)

__all__ = [
    "B2TokenReservationRefused",
    "ProviderDispatchReservation",
    "QualifiedAdmittedInput",
    "prepare_provider_dispatch",
]

REASON_LEGACY_UNRESERVED_INVOCATION: Final = "legacy_unreserved_invocation"
REASON_LEGACY_UNQUALIFIED_RESERVATION: Final = "legacy_unqualified_reservation"
REASON_RUN_DISPATCH_UNRESERVED: Final = "run_dispatch_unreserved"
REASON_RUN_DISPATCH_IDENTITY_MISMATCH: Final = "run_dispatch_identity_mismatch"
REASON_EXECUTION_WINDOW_EXPIRED: Final = "execution_window_expired"

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_COUNTER_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")
_EVIDENCE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,255}$")
_COUNT_KINDS: Final = frozenset({"exact", "conservative_upper_bound"})


class B2TokenReservationRefused(ValueError):
    """The dispatch cannot acquire a provable token reservation."""

    def __init__(self, decision: DispatchDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason or "token_reservation_refused")


@dataclass(frozen=True, slots=True)
class QualifiedAdmittedInput:
    """A separately qualified count over one exact request-manifest preimage.

    ``conservative_upper_bound`` is admitted as exposure exactly like an exact count; it
    is never reduced merely because later provider usage reports a smaller input.
    """

    request_manifest_id: str
    request_manifest_digest: str
    count_kind: str
    input_tokens: int
    counter_id: str
    counter_version: str
    evidence_ref: str
    qualified_at_us: int


@dataclass(frozen=True, slots=True)
class ProviderDispatchReservation:
    invocation: chat.ProviderInvocation
    admitted_input: b2_admitted_input.AdmittedInputQualification
    reservation: b2_token_reservations.ProviderTokenReservation
    #: True only for the transaction that created all three durable facts. A replay is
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


def _positive_instant(name: str, value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, found {value!r}")
    return value


def _qualified_input(value: object) -> QualifiedAdmittedInput:
    if not isinstance(value, QualifiedAdmittedInput):
        raise TypeError("admitted_input must be a QualifiedAdmittedInput")
    if _IDENTIFIER.fullmatch(value.request_manifest_id) is None:
        raise ValueError("request_manifest_id must be a bounded identifier")
    if _DIGEST.fullmatch(value.request_manifest_digest) is None:
        raise ValueError("request_manifest_digest must be a sha256 digest")
    if value.count_kind not in _COUNT_KINDS:
        raise ValueError("count_kind must be exact or conservative_upper_bound")
    _count("admitted_input.input_tokens", value.input_tokens, positive=False)
    for name, item in (
        ("counter_id", value.counter_id),
        ("counter_version", value.counter_version),
    ):
        if not isinstance(item, str) or _COUNTER_REF.fullmatch(item) is None:
            raise ValueError(f"{name} must be a bounded opaque reference")
    if (
        not isinstance(value.evidence_ref, str)
        or _EVIDENCE_REF.fullmatch(value.evidence_ref) is None
    ):
        raise ValueError("evidence_ref must be a bounded opaque reference")
    _positive_instant("qualified_at_us", value.qualified_at_us)
    return value


def _refusal(reason: str) -> B2TokenReservationRefused:
    return B2TokenReservationRefused(DispatchDecision(False, None, reason))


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
    admitted_input: QualifiedAdmittedInput,
    output_tokens: int,
    reserved_at_us: int,
    policy: PilotPolicy = B2_PILOT_V1,
) -> ProviderDispatchReservation:
    """Atomically persist one new invocation and its maximum token exposure.

    An identical replay returns the existing triple. An invocation or reservation that
    predates admitted-input qualification is not retrofitted: it may already have escaped,
    so its exposure is unresolved and the caller must reconcile it instead of manufacturing
    a pre-dispatch fact after dispatch.
    """
    qualified = _qualified_input(admitted_input)
    admitted_tokens = qualified.input_tokens
    admitted_output = _count("output_tokens", output_tokens, positive=True)
    requested_tokens = admitted_tokens + admitted_output
    if requested_tokens > 100_000_000:
        raise ValueError("the reservation total exceeds the storage bound")
    reserved_at = _positive_instant("reserved_at_us", reserved_at_us)
    policy_digest = f"sha256:{policy.digest()}"
    reservation_id = derive_id("b2-provider-token-reservation", workspace_id, invocation_id)
    qualification_id = derive_id(
        "b2-admitted-input-qualification", workspace_id, invocation_id
    )

    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        dispatch_attempt = b2_run_dispatch.read_run_dispatch_attempt(
            connection,
            workspace_id=workspace_id,
            generation_attempt_id=generation_attempt_id,
        )
        if dispatch_attempt is None:
            raise _refusal(REASON_RUN_DISPATCH_UNRESERVED)
        if (
            dispatch_attempt.workflow_run_id != workflow_run_id
            or dispatch_attempt.generation_job_id != generation_job_id
        ):
            raise _refusal(REASON_RUN_DISPATCH_IDENTITY_MISMATCH)
        dispatch_window = b2_run_dispatch.read_run_dispatch_window(
            connection, workspace_id=workspace_id, workflow_run_id=workflow_run_id
        )
        if (
            dispatch_window is None
            or dispatch_window.generation_job_id != generation_job_id
            or dispatch_window.policy_digest != policy_digest
        ):
            raise _refusal(REASON_RUN_DISPATCH_IDENTITY_MISMATCH)
        if reserved_at >= dispatch_window.deadline_at_us:
            raise _refusal(REASON_EXECUTION_WINDOW_EXPIRED)
        if not qualified.qualified_at_us <= dispatch_attempt.reserved_at_us <= reserved_at:
            raise ValueError(
                "admitted input must be qualified before dispatch-attempt reservation"
            )

        reservation = b2_token_reservations.read_provider_token_reservation(
            connection,
            workspace_id=workspace_id,
            provider_invocation_id=invocation_id,
        )
        existing_qualification = b2_admitted_input.read_admitted_input_qualification(
            connection,
            workspace_id=workspace_id,
            provider_invocation_id=invocation_id,
        )
        existing_invocation = chat.read_provider_invocation(
            connection, workspace_id=workspace_id, invocation_id=invocation_id
        )
        qualification = b2_admitted_input.AdmittedInputQualification(
            workspace_id=workspace_id,
            qualification_id=qualification_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            provider_invocation_id=invocation_id,
            request_manifest_id=qualified.request_manifest_id,
            request_manifest_digest=qualified.request_manifest_digest,
            policy_digest=policy_digest,
            count_kind=qualified.count_kind,
            input_tokens=admitted_tokens,
            counter_id=qualified.counter_id,
            counter_version=qualified.counter_version,
            evidence_ref=qualified.evidence_ref,
            qualified_at_us=qualified.qualified_at_us,
        )
        candidate = b2_token_reservations.ProviderTokenReservation(
            workspace_id=workspace_id,
            reservation_id=reservation_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            provider_invocation_id=invocation_id,
            policy_digest=policy_digest,
            input_tokens=admitted_tokens,
            output_tokens=admitted_output,
            total_tokens=requested_tokens,
            reserved_at_us=reserved_at,
        )
        if reservation is not None:
            if existing_qualification is None:
                raise _refusal(REASON_LEGACY_UNQUALIFIED_RESERVATION)
            stored_qualification = b2_admitted_input.transaction_local_writer(
                connection, workspace_id=workspace_id
            ).append(qualification)
            stored = b2_token_reservations.transaction_local_writer(
                connection, workspace_id=workspace_id
            ).append(candidate)
            assert existing_invocation is not None  # 0094's foreign key
            return ProviderDispatchReservation(
                existing_invocation, stored_qualification, stored, False
            )
        if existing_invocation is not None or existing_qualification is not None:
            raise _refusal(REASON_LEGACY_UNRESERVED_INVOCATION)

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
            created_at_us=reserved_at,
        )
        stored_qualification = b2_admitted_input.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append(qualification)
        stored = b2_token_reservations.transaction_local_writer(
            connection, workspace_id=workspace_id
        ).append(candidate)
        return ProviderDispatchReservation(
            invocation, stored_qualification, stored, True
        )
