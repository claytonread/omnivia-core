"""Signed broker action-review envelope, v1.

Closed wire shape, stdlib only. The outer envelope carries exactly ``payload``
and ``signature`` (standard base64 of the DER signature). The signed bytes are
the RFC 8785 canonical form of the payload object, produced by
``omnivia_core.contracts.v1.canonical_json``. Input bytes are accepted only if
they are themselves the canonical encoding of the parsed envelope, so there is
exactly one byte string per value. No key material ever appears on the wire.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, fields
from datetime import datetime

from omnivia_core.contracts.v1 import ContractDecodeError
from omnivia_core.contracts.v1.canonical_json import (
    canonical_bytes,
    parse_json_document,
)

PROTOCOL = "omnivia.b1.action-review.v1"
ALGORITHM = "ecdsa-p256-sha256-der"
DECISIONS = ("approved", "denied")
#: The one presence result either decision may carry: the broker attests a trusted
#: presence check succeeded before it signed. Anything else is refused, not judged.
TRUSTED_PRESENCE_RESULTS = ("present",)
ENVELOPE_FIELDS = ("payload", "signature")
PAYLOAD_FIELDS = (
    "broker_decision_id",
    "approval_id",
    "effect_intent_id",
    "request_digest",
    "target_key",
    "target_revision",
    "effect_fingerprint",
    "workspace_id",
    "run_id",
    "attempt_id",
    "destination_id",
    "requesting_session_id",
    "broker_session_id",
    "nonce",
    "decision",
    "trusted_presence_result",
    "decided_at",
    "audit_reference",
    "team_id",
    "broker_bundle_id",
    "broker_generation",
    "protocol",
    "algorithm",
)
_HEX = frozenset("0123456789abcdef")
_CHECKSUM_PREFIX = "sha256:"
_RFC3339 = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})"
)


class BrokerEnvelopeError(ValueError):
    """The bytes or values are not a valid v1 action-review envelope."""


def parse_instant(text: str) -> datetime:
    """Parse a timezone-aware RFC 3339 instant, refusing every looser spelling."""
    if not _RFC3339.fullmatch(text):
        raise BrokerEnvelopeError("decided_at: not an RFC 3339 timestamp")
    try:
        instant = datetime.fromisoformat(text)
    except ValueError as error:
        raise BrokerEnvelopeError("decided_at: not a valid timestamp") from error
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise BrokerEnvelopeError("decided_at: timezone required")
    return instant


@dataclass(frozen=True, slots=True)
class ActionReviewPayload:
    broker_decision_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    target_revision: str
    effect_fingerprint: str
    workspace_id: str
    run_id: str
    attempt_id: str
    destination_id: str
    requesting_session_id: str
    broker_session_id: str
    nonce: str
    decision: str
    trusted_presence_result: str
    decided_at: str
    audit_reference: str
    team_id: str
    broker_bundle_id: str
    broker_generation: str
    protocol: str
    algorithm: str

    def __post_init__(self) -> None:
        for name in PAYLOAD_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise BrokerEnvelopeError(f"{name}: non-empty string required")
        # Core's canonical checksum grammar for the request; the fingerprint is bare.
        digest = self.request_digest
        if (
            len(digest) != len(_CHECKSUM_PREFIX) + 64
            or not digest.startswith(_CHECKSUM_PREFIX)
            or not _HEX.issuperset(digest[len(_CHECKSUM_PREFIX) :])
        ):
            raise BrokerEnvelopeError(
                "request_digest: sha256: plus lowercase 64-hex required"
            )
        fingerprint = self.effect_fingerprint
        if len(fingerprint) != 64 or not _HEX.issuperset(fingerprint):
            raise BrokerEnvelopeError("effect_fingerprint: lowercase 64-hex required")
        if self.decision not in DECISIONS:
            raise BrokerEnvelopeError("decision: must be approved or denied")
        if self.trusted_presence_result not in TRUSTED_PRESENCE_RESULTS:
            raise BrokerEnvelopeError("trusted_presence_result: must be present")
        parse_instant(self.decided_at)

    @property
    def decided_at_instant(self) -> datetime:
        return parse_instant(self.decided_at)

    def to_wire(self) -> dict[str, str]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def signed_bytes(self) -> bytes:
        """The exact bytes the broker signs: RFC 8785 canonical payload."""
        return _canonical(self.to_wire())


@dataclass(frozen=True, slots=True)
class ActionReviewEnvelope:
    payload: ActionReviewPayload
    signature: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.signature, bytes) or not self.signature:
            raise BrokerEnvelopeError("signature: non-empty bytes required")

    def to_bytes(self) -> bytes:
        return _canonical(
            {
                "payload": self.payload.to_wire(),
                "signature": base64.b64encode(self.signature).decode("ascii"),
            }
        )


def _canonical(value: object) -> bytes:
    try:
        return canonical_bytes(value)
    except ContractDecodeError as error:
        raise BrokerEnvelopeError(f"not canonicalizable: {error}") from error


def _closed(value: object, names: tuple[str, ...], label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise BrokerEnvelopeError(f"{label}: object required")
    unknown = sorted(set(value) - set(names))
    if unknown:
        raise BrokerEnvelopeError(f"{label}: unknown keys {unknown}")
    missing = [name for name in names if name not in value]
    if missing:
        raise BrokerEnvelopeError(f"{label}: missing keys {missing}")
    return value


def parse_action_review_envelope(raw: bytes) -> ActionReviewEnvelope:
    """Parse canonical envelope bytes into closed typed values, or refuse."""
    if not isinstance(raw, bytes):
        raise BrokerEnvelopeError("envelope: bytes required")
    try:
        document = parse_json_document(raw)
    except ContractDecodeError as error:
        raise BrokerEnvelopeError(f"envelope: malformed JSON: {error}") from error
    outer = _closed(document, ENVELOPE_FIELDS, "envelope")
    wire = _closed(outer["payload"], PAYLOAD_FIELDS, "payload")
    encoded = outer["signature"]
    if not isinstance(encoded, str):
        raise BrokerEnvelopeError("signature: string required")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise BrokerEnvelopeError("signature: invalid base64") from error
    if base64.b64encode(signature).decode("ascii") != encoded:
        raise BrokerEnvelopeError("signature: non-canonical base64")
    payload = ActionReviewPayload(**wire)  # type: ignore[arg-type]  # values checked in __post_init__
    envelope = ActionReviewEnvelope(payload, signature)
    if envelope.to_bytes() != raw:
        raise BrokerEnvelopeError("envelope: bytes are not RFC 8785 canonical")
    return envelope
