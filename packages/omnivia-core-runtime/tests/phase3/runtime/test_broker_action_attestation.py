"""Broker action-review envelope contract and pure verifier (B1 finding 2, checkpoint 1)."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from omnivia_core_runtime.contracts.broker.v1 import action_review
from omnivia_core_runtime.contracts.broker.v1.action_review import (
    ALGORITHM,
    PAYLOAD_FIELDS,
    PROTOCOL,
    ActionReviewPayload,
    BrokerEnvelopeError,
    parse_action_review_envelope,
    parse_instant,
)
from omnivia_core_runtime.service.broker_action_attestation import (
    BrokerAttestationConfig,
    BrokerAttestationRefused,
    verify_broker_action_review,
)

from omnivia_core.contracts.v1.canonical_json import canonical_bytes

NOW = datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC)
DIGEST_A = "sha256:" + hashlib.sha256(b"request").hexdigest()
DIGEST_B = hashlib.sha256(b"effect").hexdigest()
BARE_A = DIGEST_A.removeprefix("sha256:")


def _key(label: bytes) -> ec.EllipticCurvePrivateKey:
    secret = int.from_bytes(hashlib.sha256(label).digest(), "big")
    return ec.derive_private_key(secret, ec.SECP256R1())


KEY = _key(b"omnivia broker attestation test key a")
OTHER_KEY = _key(b"omnivia broker attestation test key b")


def _spki(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )


def _payload(**overrides: str) -> dict[str, str]:
    wire = {
        "broker_decision_id": "decision-1",
        "approval_id": "approval-1",
        "effect_intent_id": "intent-1",
        "request_digest": DIGEST_A,
        "target_key": "target-key-1",
        "target_revision": "rev-1",
        "effect_fingerprint": DIGEST_B,
        "workspace_id": "workspace-1",
        "run_id": "run-1",
        "attempt_id": "attempt-1",
        "destination_id": "destination-1",
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "nonce": "nonce-1",
        "decision": "approved",
        "trusted_presence_result": "present",
        "decided_at": "2026-11-09T11:59:30Z",
        "audit_reference": "audit-1",
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "protocol": PROTOCOL,
        "algorithm": ALGORITHM,
    }
    wire.update(overrides)
    return wire


def _envelope(
    payload: dict[str, Any] | None = None,
    key: ec.EllipticCurvePrivateKey = KEY,
    **extra: Any,
) -> bytes:
    payload = _payload() if payload is None else payload
    signature = key.sign(canonical_bytes(payload), ec.ECDSA(hashes.SHA256()))
    outer = {"payload": payload, "signature": base64.b64encode(signature).decode()}
    outer.update(extra)
    return canonical_bytes(outer)


def _config(**overrides: Any) -> BrokerAttestationConfig:
    values: dict[str, Any] = {
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "protocol": PROTOCOL,
        "algorithm": ALGORITHM,
        "workspace_id": "workspace-1",
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "trusted_public_key_der": _spki(KEY),
        "max_age": timedelta(minutes=5),
        "max_future_skew": timedelta(seconds=30),
    }
    values.update(overrides)
    return BrokerAttestationConfig(**values)


def _refused(raw: bytes, **config: Any) -> str:
    with pytest.raises(BrokerAttestationRefused) as caught:
        verify_broker_action_review(raw, _config(**config), now=NOW)
    return caught.value.reason


def test_frozen_wire_contract() -> None:
    assert PROTOCOL == "omnivia.b1.action-review.v1"
    assert ALGORITHM == "ecdsa-p256-sha256-der"
    assert PAYLOAD_FIELDS == (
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
    assert action_review.ENVELOPE_FIELDS == ("payload", "signature")
    assert action_review.DECISIONS == ("approved", "denied")
    assert action_review.TRUSTED_PRESENCE_RESULTS == ("present",)
    assert len(DIGEST_A) == 71 and len(DIGEST_B) == 64
    assert set(_payload()) == set(PAYLOAD_FIELDS)


def test_valid_envelope_verifies_and_preserves_every_field() -> None:
    raw = _envelope()
    verified = verify_broker_action_review(raw, _config(), now=NOW)
    assert verified.payload.to_wire() == _payload()
    assert verified.signed_bytes == canonical_bytes(_payload())
    assert verified.signature == parse_action_review_envelope(raw).signature
    assert verified.payload.decided_at_instant == datetime(
        2026, 11, 9, 11, 59, 30, tzinfo=UTC
    )


def test_denied_decision_is_returned_not_judged() -> None:
    raw = _envelope(_payload(decision="denied"))
    assert (
        verify_broker_action_review(raw, _config(), now=NOW).payload.decision
        == "denied"
    )


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"not json",
        b"[]",
        b"null",
        b"\xff\xfe",
        b'{"payload":{},"signature":"x"} x',
    ],
)
def test_malformed_json_is_refused(raw: bytes) -> None:
    with pytest.raises(BrokerEnvelopeError):
        parse_action_review_envelope(raw)
    assert _refused(raw) == "envelope_invalid"


def test_duplicate_keys_are_refused() -> None:
    raw = _envelope()
    duplicate = raw.replace(
        b'"nonce":"nonce-1"', b'"nonce":"nonce-1","nonce":"nonce-2"'
    )
    assert duplicate != raw
    with pytest.raises(BrokerEnvelopeError, match="malformed JSON"):
        parse_action_review_envelope(duplicate)
    outer_duplicate = raw[:-1] + b',"signature":"AA=="}'
    with pytest.raises(BrokerEnvelopeError, match="malformed JSON"):
        parse_action_review_envelope(outer_duplicate)


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(BrokerEnvelopeError, match="payload: unknown keys"):
        parse_action_review_envelope(_envelope(_payload() | {"extra": "x"}))
    with pytest.raises(BrokerEnvelopeError, match="envelope: unknown keys"):
        parse_action_review_envelope(_envelope(trace="x"))


@pytest.mark.parametrize("name", PAYLOAD_FIELDS)
def test_missing_payload_key_is_refused(name: str) -> None:
    payload = _payload()
    del payload[name]
    with pytest.raises(BrokerEnvelopeError, match="payload: missing keys"):
        parse_action_review_envelope(_envelope(payload))


def test_missing_outer_key_is_refused() -> None:
    raw = canonical_bytes({"payload": _payload()})
    with pytest.raises(BrokerEnvelopeError, match="envelope: missing keys"):
        parse_action_review_envelope(raw)


def test_response_supplied_key_is_refused_by_schema() -> None:
    other = base64.b64encode(_spki(OTHER_KEY)).decode()
    for raw in (
        _envelope(public_key=other),
        _envelope(_payload() | {"public_key": other}, key=OTHER_KEY),
    ):
        with pytest.raises(BrokerEnvelopeError, match="unknown keys"):
            parse_action_review_envelope(raw)
        assert _refused(raw) == "envelope_invalid"


def test_non_canonical_outer_bytes_are_refused() -> None:
    raw = _envelope()
    pretty = json.dumps(json.loads(raw), indent=2).encode()
    outer = json.loads(raw)
    reordered = json.dumps(
        {"signature": outer["signature"], "payload": outer["payload"]},
        separators=(",", ":"),
    ).encode()
    assert reordered != raw
    for candidate in (pretty, raw + b"\n", b" " + raw, reordered):
        with pytest.raises(BrokerEnvelopeError, match="not RFC 8785 canonical"):
            parse_action_review_envelope(candidate)
        assert _refused(candidate) == "envelope_invalid"


def test_non_canonical_payload_bytes_are_refused() -> None:
    raw = _envelope()
    spaced = raw.replace(b'"approval_id":"approval-1"', b'"approval_id": "approval-1"')
    escaped = raw.replace(b'"approval-1"', b'"approv\\u0061l-1"')
    for candidate in (spaced, escaped):
        assert candidate != raw
        with pytest.raises(BrokerEnvelopeError, match="not RFC 8785 canonical"):
            parse_action_review_envelope(candidate)


@pytest.mark.parametrize(
    "spelling",
    [
        "AQID=",  # excess padding: decodes to 01 02 03 but re-encodes as AQID
        "AQID==",  # excess padding, two characters
        "AQI=\n",  # trailing whitespace
        " AQI=",  # leading whitespace
        "AQI*",  # outside the standard alphabet
        "AQI-",  # url-safe alphabet
    ],
)
def test_non_canonical_signature_encoding_is_refused(spelling: str) -> None:
    outer = json.loads(_envelope())
    outer["signature"] = spelling
    with pytest.raises(BrokerEnvelopeError, match="signature"):
        parse_action_review_envelope(canonical_bytes(outer))


@pytest.mark.parametrize("value", [1, None, ["a"], {"a": "b"}, True, ""])
def test_non_string_or_empty_values_are_refused(value: Any) -> None:
    for name in PAYLOAD_FIELDS:
        with pytest.raises(BrokerEnvelopeError):
            parse_action_review_envelope(_envelope(_payload() | {name: value}))


def test_tampered_payload_fails_signature() -> None:
    outer = json.loads(_envelope())
    outer["payload"]["target_revision"] = "rev-2"
    assert _refused(canonical_bytes(outer)) == "signature_invalid"


def test_wrong_key_signature_is_refused() -> None:
    assert _refused(_envelope(key=OTHER_KEY)) == "signature_invalid"
    assert (
        _refused(_envelope(), trusted_public_key_der=_spki(OTHER_KEY))
        == "signature_invalid"
    )


def test_garbage_signature_is_refused() -> None:
    outer = json.loads(_envelope())
    outer["signature"] = base64.b64encode(b"\x30\x00").decode()
    assert _refused(canonical_bytes(outer)) == "signature_invalid"


@pytest.mark.parametrize(
    ("payload_field", "config_field", "wrong"),
    [
        ("team_id", "team_id", "OTHERTEAM1"),
        ("broker_bundle_id", "broker_bundle_id", "com.example.other"),
        ("broker_generation", "broker_generation", "8"),
        ("protocol", "protocol", "omnivia.b1.action-review.v0"),
        ("algorithm", "algorithm", "ed25519"),
        ("workspace_id", "workspace_id", "workspace-2"),
        ("requesting_session_id", "requesting_session_id", "session-req-2"),
        ("broker_session_id", "broker_session_id", "session-broker-2"),
    ],
)
def test_binding_mismatch_is_refused_after_valid_signature(
    payload_field: str, config_field: str, wrong: str
) -> None:
    raw = _envelope(_payload(**{payload_field: wrong}))
    assert parse_action_review_envelope(raw).payload.to_wire()[payload_field] == wrong
    assert _refused(raw) == f"{config_field}_mismatch"


@pytest.mark.parametrize("field", ["protocol", "algorithm"])
def test_config_cannot_relax_frozen_constants(field: str) -> None:
    with pytest.raises(ValueError, match="frozen v1 constants"):
        _config(**{field: "other"})


def test_config_requires_non_empty_bindings_and_a_p256_spki_key() -> None:
    for name in (
        "team_id",
        "broker_bundle_id",
        "broker_generation",
        "workspace_id",
        "requesting_session_id",
        "broker_session_id",
    ):
        with pytest.raises(ValueError, match=name):
            _config(**{name: ""})
    with pytest.raises(ValueError, match="trusted_public_key_der"):
        _config(trusted_public_key_der=b"not der")
    p384_secret = int.from_bytes(
        hashlib.sha256(b"omnivia broker attestation wrong-curve test key").digest(),
        "big",
    )
    p384 = ec.derive_private_key(p384_secret, ec.SECP384R1())
    with pytest.raises(TypeError, match="P-256"):
        _config(trusted_public_key_der=_spki(p384))


def test_stale_and_future_decisions_are_refused() -> None:
    stale = _envelope(_payload(decided_at="2026-11-09T11:54:59Z"))
    assert _refused(stale) == "decision_stale"
    future = _envelope(_payload(decided_at="2026-11-09T12:00:31Z"))
    assert _refused(future) == "decision_in_future"
    edge_old = _envelope(_payload(decided_at="2026-11-09T11:55:00Z"))
    edge_new = _envelope(_payload(decided_at="2026-11-09T12:00:30Z"))
    for raw in (edge_old, edge_new):
        verify_broker_action_review(raw, _config(), now=NOW)


def test_offset_instant_is_compared_as_an_instant() -> None:
    raw = _envelope(_payload(decided_at="2026-11-09T22:59:30+11:00"))
    verify_broker_action_review(raw, _config(), now=NOW)


@pytest.mark.parametrize(
    "instant",
    [
        "2026-11-09T11:59:30",
        "2026-11-09 11:59:30Z",
        "2026-11-09t11:59:30z",
        "2026-11-09",
        "20261109T115930Z",
        "2026-11-09T11:59:30+1100",
        "2026-13-09T11:59:30Z",
        "2026-11-09T11:59:30.1234567Z",
    ],
)
def test_instant_must_be_timezone_aware_rfc3339(instant: str) -> None:
    with pytest.raises(BrokerEnvelopeError, match="decided_at"):
        parse_action_review_envelope(_envelope(_payload(decided_at=instant)))


@pytest.mark.parametrize(
    "bad",
    [
        BARE_A,  # the bare grammar belongs to the fingerprint only
        DIGEST_A.upper(),
        DIGEST_A[:-1],
        DIGEST_A + "0",
        "sha256:" + "g" * 64,
        "SHA256:" + BARE_A,
        "sha256:" + BARE_A.upper(),
        "sha512:" + BARE_A,
        " " + DIGEST_A,
    ],
)
def test_invalid_request_digest_is_refused(bad: str) -> None:
    with pytest.raises(BrokerEnvelopeError, match="request_digest: sha256: plus"):
        parse_action_review_envelope(_envelope(_payload(request_digest=bad)))


@pytest.mark.parametrize(
    "bad",
    [
        DIGEST_B.upper(),
        DIGEST_B[:-1],
        DIGEST_B + "0",
        "g" * 64,
        "sha256:" + DIGEST_B,  # the prefixed grammar belongs to the request digest only
    ],
)
def test_invalid_effect_fingerprint_is_refused(bad: str) -> None:
    with pytest.raises(BrokerEnvelopeError, match="effect_fingerprint: lowercase"):
        parse_action_review_envelope(_envelope(_payload(effect_fingerprint=bad)))


@pytest.mark.parametrize("bad", ["absent", "failed", "Present", "unknown", " present"])
@pytest.mark.parametrize("decision", ["approved", "denied"])
def test_trusted_presence_is_a_closed_vocabulary(bad: str, decision: str) -> None:
    raw = _envelope(_payload(decision=decision, trusted_presence_result=bad))
    with pytest.raises(BrokerEnvelopeError, match="trusted_presence_result"):
        parse_action_review_envelope(raw)
    assert _refused(raw) == "envelope_invalid"


@pytest.mark.parametrize("bad", ["Approved", "approve", "deny", "pending", " approved"])
def test_invalid_decision_is_refused(bad: str) -> None:
    with pytest.raises(BrokerEnvelopeError, match="decision"):
        parse_action_review_envelope(_envelope(_payload(decision=bad)))


def test_naive_now_is_a_caller_error() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        verify_broker_action_review(
            _envelope(), _config(), now=NOW.replace(tzinfo=None)
        )


# Cross-repository canonical fixture (Platform e07e0de1). The checked-in copy is
# byte-pinned; any drift from Platform must change this hash in the same commit.
FIXTURE_PATH = (
    Path(__file__).resolve().parents[5]
    / "contracts/broker/v1/fixtures/broker-action-review-v1.canonical-fixture.json"
)
FIXTURE_SHA256 = "f91b300f995328e80cf49f45d882f776a140995129c0a22c3c9b3d7a990c674f"
FIXTURE_BYTES = FIXTURE_PATH.read_bytes()
FIXTURE: dict[str, Any] = json.loads(FIXTURE_BYTES)
HOSTILE = FIXTURE["hostile"]


def _hostile_payload(case: dict[str, Any]) -> dict[str, Any]:
    payload = dict(FIXTURE["valid"]["payload"])
    for name in case.get("remove", []):
        del payload[name]
    payload.update(case.get("set", {}))
    return payload


def test_fixture_file_is_byte_pinned() -> None:
    assert hashlib.sha256(FIXTURE_BYTES).hexdigest() == FIXTURE_SHA256


def test_fixture_constants_match_core_contract() -> None:
    constants = FIXTURE["constants"]
    assert constants["protocol"] == PROTOCOL
    assert constants["algorithm"] == ALGORITHM
    assert tuple(constants["decisions"]) == action_review.DECISIONS
    assert (
        tuple(constants["trustedPresenceResults"])
        == action_review.TRUSTED_PRESENCE_RESULTS
    )
    assert tuple(constants["envelopeFields"]) == action_review.ENVELOPE_FIELDS
    assert tuple(constants["payloadFields"]) == PAYLOAD_FIELDS
    assert len(PAYLOAD_FIELDS) == 23 and len(set(PAYLOAD_FIELDS)) == 23
    assert list(FIXTURE["valid"]["payload"]) == list(PAYLOAD_FIELDS)


def test_fixture_valid_payload_canonical_encoding() -> None:
    valid = FIXTURE["valid"]
    payload = ActionReviewPayload(**valid["payload"])
    signed = payload.signed_bytes()
    assert signed == valid["canonicalPayload"].encode("utf-8")
    assert signed.hex() == valid["canonicalPayloadUtf8Hex"]
    assert hashlib.sha256(signed).hexdigest() == valid["canonicalPayloadSha256"]
    assert signed == canonical_bytes(valid["payload"])
    # The same bytes round-trip through the full envelope parser and verifier.
    raw = _envelope(valid["payload"])
    verified = verify_broker_action_review(
        raw, _config(), now=datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC)
    )
    assert verified.signed_bytes == signed
    assert verified.payload.to_wire() == valid["payload"]


@pytest.mark.parametrize("instant", FIXTURE["decidedAt"]["accepted"])
def test_fixture_decided_at_accepted(instant: str) -> None:
    assert parse_instant(instant).tzinfo is not None
    payload = _payload(decided_at=instant)
    parsed = parse_action_review_envelope(_envelope(payload))
    assert parsed.payload.decided_at == instant


@pytest.mark.parametrize("instant", FIXTURE["decidedAt"]["refused"])
def test_fixture_decided_at_refused(instant: str) -> None:
    with pytest.raises(BrokerEnvelopeError):
        parse_instant(instant)
    with pytest.raises(BrokerEnvelopeError, match="^decided_at"):
        parse_action_review_envelope(_envelope(_payload(decided_at=instant)))


@pytest.mark.parametrize(
    "case", [c for c in HOSTILE if c["coreStage"] == "parse"], ids=lambda c: c["name"]
)
def test_fixture_hostile_parse_cases_are_refused_at_the_recorded_boundary(
    case: dict[str, Any],
) -> None:
    raw = _envelope(_hostile_payload(case))
    with pytest.raises(BrokerEnvelopeError) as caught:
        parse_action_review_envelope(raw)
    assert str(caught.value).startswith(f"{case['refused']}:")
    assert _refused(raw) == "envelope_invalid"


@pytest.mark.parametrize(
    "case",
    [c for c in HOSTILE if c["coreStage"] == "verifier"],
    ids=lambda c: c["name"],
)
def test_fixture_hostile_verifier_cases_parse_then_are_refused_by_constants(
    case: dict[str, Any],
) -> None:
    raw = _envelope(_hostile_payload(case))
    parse_action_review_envelope(raw)
    assert _refused(raw) == f"{case['refused']}_mismatch"


def test_fixture_hostile_cases_cover_only_known_stages() -> None:
    assert {c["coreStage"] for c in HOSTILE} == {"parse", "verifier"}
    assert len({c["name"] for c in HOSTILE}) == len(HOSTILE)


def test_no_response_supplied_key_field_enters_the_closed_shape() -> None:
    key_cases = [
        c
        for c in HOSTILE
        if c["name"] in {"unknown_field_public_key", "unknown_field_publicKey"}
    ]
    assert len(key_cases) == 2
    for case in key_cases:
        (name,) = case["set"]
        assert name not in PAYLOAD_FIELDS and name not in action_review.ENVELOPE_FIELDS
        with pytest.raises(BrokerEnvelopeError, match="payload: unknown keys"):
            parse_action_review_envelope(_envelope(_hostile_payload(case)))
        with pytest.raises(BrokerEnvelopeError, match="envelope: unknown keys"):
            parse_action_review_envelope(_envelope(**{name: "x"}))
