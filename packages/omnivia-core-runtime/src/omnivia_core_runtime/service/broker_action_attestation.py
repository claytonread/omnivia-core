"""Pure verifier for a signed broker action-review envelope (B1 finding 2).

Verifies a P-256 ECDSA/SHA-256 DER signature against one configured
SubjectPublicKeyInfo DER trust anchor and checks every configured binding and
the clock window before returning a typed value. The envelope schema is closed,
so a response cannot carry a key; none is ever read from it.

`verify_broker_action_review` is pure: no storage and no replay state.
`BrokerActionReviewVerifier` adapts it to the storage `BrokerDecisionVerifier` seam; the
registered challenge comparison and replay consumption happen later, inside
`record_broker_decision`'s transaction. Unwired: no caller in production composition,
and this module must not be treated as activatable alone.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_der_public_key,
)

from omnivia_core_runtime.contracts.broker.v1.action_review import (
    ALGORITHM,
    PROTOCOL,
    ActionReviewPayload,
    BrokerEnvelopeError,
    parse_action_review_envelope,
)
from omnivia_core_runtime.storage.agent_runtime import BrokerDecision


class BrokerAttestationRefused(ValueError):
    """The envelope was not accepted; ``reason`` is a stable machine code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class BrokerAttestationConfig:
    team_id: str
    broker_bundle_id: str
    broker_generation: str
    protocol: str
    algorithm: str
    workspace_id: str
    requesting_session_id: str
    broker_session_id: str
    trusted_public_key_der: bytes
    # Accept a decision at most `max_age` before `now` and at most
    # `max_future_skew` after it.
    max_age: timedelta
    max_future_skew: timedelta

    def __post_init__(self) -> None:
        for name in (
            "team_id",
            "broker_bundle_id",
            "broker_generation",
            "workspace_id",
            "requesting_session_id",
            "broker_session_id",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name}: non-empty string required")
        if self.protocol != PROTOCOL or self.algorithm != ALGORITHM:
            raise ValueError("protocol and algorithm must be the frozen v1 constants")
        if self.max_age < timedelta(0) or self.max_future_skew < timedelta(0):
            raise ValueError("clock window must not be negative")
        key = _load_key(self.trusted_public_key_der)
        if key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo) != (
            self.trusted_public_key_der
        ):
            raise ValueError("trusted_public_key_der: not canonical DER")


@dataclass(frozen=True, slots=True)
class VerifiedBrokerActionReview:
    payload: ActionReviewPayload
    signed_bytes: bytes
    signature: bytes


def _load_key(der: bytes) -> ec.EllipticCurvePublicKey:
    try:
        key = load_der_public_key(der)
    except (ValueError, TypeError) as error:
        raise ValueError(
            "trusted_public_key_der: not SubjectPublicKeyInfo DER"
        ) from error
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise TypeError("trusted_public_key_der: P-256 key required")
    return key


def verify_broker_action_review(
    raw: bytes, config: BrokerAttestationConfig, *, now: datetime
) -> VerifiedBrokerActionReview:
    """Return the verified decision or raise `BrokerAttestationRefused`."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now: timezone-aware datetime required")
    try:
        envelope = parse_action_review_envelope(raw)
    except BrokerEnvelopeError as error:
        raise BrokerAttestationRefused("envelope_invalid", str(error)) from error
    payload = envelope.payload
    signed = payload.signed_bytes()
    try:
        r, s = decode_dss_signature(envelope.signature)
        if encode_dss_signature(r, s) != envelope.signature:
            raise ValueError("non-canonical DER signature")
        _load_key(config.trusted_public_key_der).verify(
            envelope.signature, signed, ec.ECDSA(hashes.SHA256())
        )
    except (InvalidSignature, ValueError) as error:
        raise BrokerAttestationRefused("signature_invalid") from error
    for name in (
        "team_id",
        "broker_bundle_id",
        "broker_generation",
        "protocol",
        "algorithm",
        "workspace_id",
        "requesting_session_id",
        "broker_session_id",
    ):
        if getattr(payload, name) != getattr(config, name):
            raise BrokerAttestationRefused(f"{name}_mismatch")
    decided = payload.decided_at_instant
    if decided < now - config.max_age:
        raise BrokerAttestationRefused("decision_stale")
    if decided > now + config.max_future_skew:
        raise BrokerAttestationRefused("decision_in_future")
    return VerifiedBrokerActionReview(payload, signed, envelope.signature)


class BrokerActionReviewVerifier:
    """Production `BrokerDecisionVerifier`: the pure verifier plus a supplied clock.

    The trust anchor is the configured key alone; a response never supplies one. Every
    signed payload field is carried into the `BrokerDecision` so storage can compare it
    with the registered challenge. `decided_by` names the attested broker identity (the
    payload carries no human principal), and ``denied`` maps to the approval
    vocabulary's ``rejected``.
    """

    def __init__(
        self, config: BrokerAttestationConfig, clock: Callable[[], datetime]
    ) -> None:
        self._config = config
        self._clock = clock

    def verify(self, attestation: bytes) -> BrokerDecision:
        # One reading of the clock: the same instant checks staleness and is carried as
        # `verified_at`, so storage can prove the approval was unexpired at this moment.
        now = self._clock()
        p = verify_broker_action_review(attestation, self._config, now=now).payload
        return BrokerDecision(
            broker_decision_id=p.broker_decision_id,
            approval_id=p.approval_id,
            effect_intent_id=p.effect_intent_id,
            request_digest=p.request_digest,
            target_key=p.target_key,
            decision="approved" if p.decision == "approved" else "rejected",
            decided_by=f"broker:{p.team_id}:{p.broker_bundle_id}",
            # The approval contract spells instants as UTC `Z`; the same instant.
            decided_at=p.decided_at_instant.astimezone(UTC).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            ),
            audit_reference=p.audit_reference,
            target_revision=p.target_revision,
            effect_fingerprint=p.effect_fingerprint,
            workspace_id=p.workspace_id,
            run_id=p.run_id,
            attempt_id=p.attempt_id,
            destination_id=p.destination_id,
            requesting_session_id=p.requesting_session_id,
            broker_session_id=p.broker_session_id,
            nonce=p.nonce,
            trusted_presence_result=p.trusted_presence_result,
            verified_at=now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            team_id=p.team_id,
            broker_bundle_id=p.broker_bundle_id,
            broker_generation=p.broker_generation,
            protocol=p.protocol,
            algorithm=p.algorithm,
        )
