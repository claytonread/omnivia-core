"""Broker action-review challenge, replay consumption and decision atomicity (B1 finding 2).

Migration 0100 and the writer over it. Core registers one closed review challenge for a
pending action approval; a signed decision is verified (no write), compared field for
field with that challenge, consumes it exactly once and appends the approval decision in
one `runtime_writer` transaction, so a mismatch or a failure leaves no authority behind.
"""

from __future__ import annotations

import base64
import hashlib
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_governed_action_approval as a
import test_rt102_agent_runtime_migration as m18
import test_rt203_approval_capability_grant_repository as r203
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from omnivia_core_runtime.contracts.broker.v1.action_review import ALGORITHM, PROTOCOL
from omnivia_core_runtime.service.action_lifecycle import (
    ActionLifecycleCommand,
    ActionLifecycleService,
)
from omnivia_core_runtime.service.broker_action_attestation import (
    BrokerActionReviewVerifier,
    BrokerAttestationConfig,
    BrokerAttestationRefused,
)
from omnivia_core_runtime.storage.agent_runtime import (
    BrokerActionReviewChallenge,
    BrokerDecision,
    read_approval,
    record_broker_decision,
    register_broker_action_review_challenge,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_head

from omnivia_core.contracts.v1 import ContractDecodeError
from omnivia_core.contracts.v1.canonical_json import canonical_bytes

CHALLENGES = "omnivia_runtime_action_review_challenges"
CONSUMPTIONS = "omnivia_runtime_action_review_consumptions"
FINGERPRINT = hashlib.sha256(b"effect").hexdigest()
SPKI = Encoding.DER, PublicFormat.SubjectPublicKeyInfo
KEY = ec.derive_private_key(
    int.from_bytes(hashlib.sha256(b"omnivia review replay test key").digest(), "big"),
    ec.SECP256R1(),
)
Refusal = (StorageError, sqlite3.IntegrityError, ContractDecodeError)


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    a.l2a.seed(holder)
    a.declare(holder, 1)
    a.ask(holder)
    yield holder
    holder.connection.close()


def second(holder: m1.Owned) -> None:
    """Approval 2 on its own target: a second pending approval of the same kind waits."""
    a.declare(holder, 2, a.OTHER_TARGET)
    a.ask(holder, 2, target_key=a.OTHER_TARGET)


def instant(ms: int) -> datetime:
    return datetime.fromisoformat(r203.at(ms))


def challenge(n: int = 1, **overrides: Any) -> BrokerActionReviewChallenge:
    values: dict[str, Any] = {
        "approval_id": f"apr-{n:04d}",
        "effect_intent_id": a.iid(n),
        "request_digest": a.DIGEST,
        "target_key": a.TARGET,
        "target_revision": "rev-1",
        "effect_fingerprint": FINGERPRINT,
        "run_id": a.RUN_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "destination_id": "destination-1",
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "nonce": f"nonce-{n}",
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "registered_at": r203.at(2),
    }
    values.update(overrides)
    return BrokerActionReviewChallenge(**values)


def register(holder: m1.Owned, item: BrokerActionReviewChallenge | None = None) -> None:
    register_broker_action_review_challenge(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        challenge=item or challenge(),
    )


def payload(n: int = 1, **overrides: str) -> dict[str, str]:
    wire = {
        "broker_decision_id": f"broker-{n:04d}",
        "approval_id": f"apr-{n:04d}",
        "effect_intent_id": a.iid(n),
        "request_digest": a.DIGEST,
        "target_key": a.TARGET,
        "target_revision": "rev-1",
        "effect_fingerprint": FINGERPRINT,
        "workspace_id": a.WORKSPACE_ID,
        "run_id": a.RUN_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "destination_id": "destination-1",
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "nonce": f"nonce-{n}",
        "decision": "approved",
        "trusted_presence_result": "present",
        "decided_at": r203.at(3),
        "audit_reference": m18.audit_ref_for(m18.JOB_ID),
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "protocol": PROTOCOL,
        "algorithm": ALGORITHM,
    }
    wire.update(overrides)
    return wire


def envelope(wire: dict[str, str]) -> bytes:
    signature = KEY.sign(canonical_bytes(wire), ec.ECDSA(hashes.SHA256()))
    return canonical_bytes(
        {"payload": wire, "signature": base64.b64encode(signature).decode()}
    )


def config(**overrides: Any) -> BrokerAttestationConfig:
    values: dict[str, Any] = {
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "protocol": PROTOCOL,
        "algorithm": ALGORITHM,
        "workspace_id": a.WORKSPACE_ID,
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "trusted_public_key_der": KEY.public_key().public_bytes(*SPKI),
        "max_age": timedelta(days=1),
        "max_future_skew": timedelta(seconds=30),
    }
    values.update(overrides)
    return BrokerAttestationConfig(**values)


def verifier(now_ms: int = 5, **overrides: Any) -> BrokerActionReviewVerifier:
    return BrokerActionReviewVerifier(config(**overrides), lambda: instant(now_ms))


def decide(holder: m1.Owned, who: Any, raw: bytes) -> None:
    record_broker_decision(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        attestation=raw,
        verifier=who,
    )


def count(holder: m1.Owned, table: str) -> int:
    return a.count(holder, table)


def untouched(holder: m1.Owned, n: int = 1) -> None:
    """No authority survived: no consumption, no broker row, no decision."""
    assert count(holder, CONSUMPTIONS) == 0
    assert count(holder, a.BROKER) == 0
    assert a.stored(holder, n).decision is None  # type: ignore[union-attr]


def verified_decision(**overrides: Any) -> BrokerDecision:
    return replace(verifier().verify(envelope(payload())), **overrides)


# --- the migration ---------------------------------------------------------------------


def test_0100_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 100]
    assert [m.name for m in found] == ["0100_runtime_broker_action_attestations.sql"]
    assert applied_migrations(owned.connection)[100] == found[0].checksum


@pytest.mark.parametrize("table", [CHALLENGES, CONSUMPTIONS])
@pytest.mark.parametrize(
    "statement", ["UPDATE {} SET workspace_id = workspace_id", "DELETE FROM {}"]
)
def test_both_tables_are_append_only_even_for_the_owner(
    owned: m1.Owned, table: str, statement: str
) -> None:
    register(owned)
    decide(owned, verifier(), envelope(payload()))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), a.guarded(owned):
        owned.connection.execute(statement.format(table))


# --- registration ----------------------------------------------------------------------


def test_registration_stores_every_challenge_fact_unaliased(owned: m1.Owned) -> None:
    register(owned)
    row = owned.connection.execute(
        f"SELECT target_key, target_revision, request_digest, effect_fingerprint, "
        f"destination_id, nonce, protocol, algorithm FROM {CHALLENGES}"
    ).fetchone()
    assert row == (
        a.TARGET,
        "rev-1",
        a.DIGEST,
        FINGERPRINT,
        "destination-1",
        "nonce-1",
        PROTOCOL,
        ALGORITHM,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"approval_id": "apr-9999"},
        {"effect_intent_id": a.iid(2)},
        {"request_digest": a.OTHER_DIGEST},
        {"target_key": a.OTHER_TARGET},
        {"run_id": "run-other"},
        {"attempt_id": "att-other"},
        {"registered_at": r203.at(600_000)},  # the approval's own deadline
        {"registered_at": r203.at(-1)},  # before the approval was requested
        {"protocol": "other"},
        {"algorithm": "other"},
        {"target_revision": "line\nbreak"},
        {"effect_fingerprint": "sha256:" + FINGERPRINT},
        {"nonce": ""},
    ],
)
def test_registration_refuses_anything_core_cannot_prove(
    owned: m1.Owned, overrides: dict[str, Any]
) -> None:
    a.declare(owned, 2)
    with pytest.raises(Refusal):
        register(owned, challenge(**overrides))
    assert count(owned, CHALLENGES) == 0


def test_registration_refuses_a_second_challenge_and_a_reused_nonce(
    owned: m1.Owned,
) -> None:
    second(owned)
    register(owned)
    with pytest.raises(Refusal):
        register(owned, challenge(nonce="nonce-fresh"))
    with pytest.raises(sqlite3.IntegrityError, match="nonce"):
        register(owned, challenge(2, target_key=a.OTHER_TARGET, nonce="nonce-1"))
    assert count(owned, CHALLENGES) == 1


def test_registration_refuses_a_decided_settled_or_lifecycle_stopped_approval(
    owned: m1.Owned,
) -> None:
    second(owned)
    a.broker_decides(owned, a.broker_decision(2, target_key=a.OTHER_TARGET))
    with pytest.raises(StorageError, match="already decided"):
        register(owned, challenge(2, target_key=a.OTHER_TARGET))
    ActionLifecycleService(
        owned.connection,
        owned.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=owned.generation,
    ).record(
        ActionLifecycleCommand(
            lifecycle_event_id="lifecycle-cancelled",
            approval_id="apr-0001",
            effect_intent_id=a.iid(1),
            request_digest=a.DIGEST,
            target_key=a.TARGET,
            lifecycle_kind="cancelled",
            actor_reference="native-broker:owner",
            recorded_at_us=a.BASE_US + 3_000,
            audit_reference=m18.audit_ref_for(m18.JOB_ID),
        ),
        core_now_us=a.BASE_US + 3_000,
    )
    with pytest.raises(StorageError, match="lifecycle"):
        register(owned)
    # only approval 2's, which the helper registered to decide it
    assert owned.connection.execute(
        f"SELECT approval_id FROM {CHALLENGES}"
    ).fetchall() == [("apr-0002",)]


def test_registration_refuses_an_approval_that_is_not_an_action_approval(
    owned: m1.Owned,
) -> None:
    with pytest.raises(StorageError, match="not an action approval"):
        register(owned, challenge(approval_id="apr-9999"))
    assert (
        read_effect_head(
            owned.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
        ).outcome
        is None
    )


# --- the signed decision ---------------------------------------------------------------


def test_a_verified_approval_consumes_its_challenge_and_decides(
    owned: m1.Owned,
) -> None:
    register(owned)
    decide(owned, verifier(), envelope(payload()))
    decided = read_approval(
        owned.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
    )
    assert decided is not None
    assert (decided.decision, decided.broker_decision_id) == ("approved", "broker-0001")
    assert decided.decided_by == "broker:TEAM123456:com.omnivia.broker"
    assert owned.connection.execute(
        f"SELECT effect_intent_id, broker_decision_id, nonce, requesting_session_id, "
        f"broker_session_id, decision, trusted_presence_result FROM {CONSUMPTIONS}"
    ).fetchall() == [
        (
            a.iid(1),
            "broker-0001",
            "nonce-1",
            "session-req-1",
            "session-broker-1",
            "approved",
            "present",
        )
    ]


def test_a_verified_denial_decides_rejected_and_settles_not_issued(
    owned: m1.Owned,
) -> None:
    register(owned)
    decide(owned, verifier(), envelope(payload(decision="denied")))
    assert a.stored(owned).decision == "rejected"  # type: ignore[union-attr]
    assert owned.connection.execute(
        f"SELECT decision FROM {CONSUMPTIONS}"
    ).fetchone() == ("rejected",)
    assert (
        read_effect_head(
            owned.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
        ).outcome
        == "not_committed"
    )


def test_the_adapter_carries_every_signed_field_and_never_a_response_key(
    owned: m1.Owned,
) -> None:
    wire = payload()
    got = verifier().verify(envelope(wire))
    assert got.decision == "approved"
    for name, value in wire.items():
        if name not in {"decision", "decided_at"}:
            assert getattr(got, name) == value, name
    assert got.decided_at == instant(3).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert (
        verifier().verify(envelope(payload(decision="denied"))).decision == "rejected"
    )
    with pytest.raises(BrokerAttestationRefused) as caught:
        verifier().verify(envelope(wire | {"public_key": "AAAA"}))
    assert caught.value.reason == "envelope_invalid"
    with pytest.raises(BrokerAttestationRefused, match="decision_stale"):
        verifier(now_ms=3 + 2 * 24 * 3_600_000).verify(envelope(wire))


def test_verification_failure_writes_nothing(owned: m1.Owned) -> None:
    register(owned)
    with pytest.raises(BrokerAttestationRefused):
        decide(owned, verifier(), envelope(payload()) + b" ")
    with pytest.raises(BrokerAttestationRefused):
        decide(
            owned, verifier(trusted_public_key_der=_other_spki()), envelope(payload())
        )
    untouched(owned)


def _other_spki() -> bytes:
    other = ec.derive_private_key(
        int.from_bytes(hashlib.sha256(b"another key").digest(), "big"), ec.SECP256R1()
    )
    return other.public_key().public_bytes(*SPKI)


def test_a_replay_is_refused_and_converges(owned: m1.Owned) -> None:
    register(owned)
    raw = envelope(payload())
    decide(owned, verifier(), raw)
    before = (count(owned, CONSUMPTIONS), count(owned, a.BROKER))
    with pytest.raises(StorageError, match="already decided"):
        decide(owned, verifier(), raw)  # a restart replays the same bytes
    assert (count(owned, CONSUMPTIONS), count(owned, a.BROKER)) == before == (1, 1)


@pytest.mark.parametrize(
    "overrides",
    [
        {"broker_decision_id": "broker-0001"},  # substituted from approval 1
        {"nonce": "nonce-1"},
        {"approval_id": "apr-0001"},
        {"effect_intent_id": "effect-intent-0001"},
    ],
)
def test_a_decision_substituting_a_consumed_identity_leaves_the_second_pending(
    owned: m1.Owned, overrides: dict[str, str]
) -> None:
    second(owned)
    register(owned)
    register(owned, challenge(2, target_key=a.OTHER_TARGET))
    decide(owned, verifier(), envelope(payload()))
    with pytest.raises(Refusal):
        decide(
            owned,
            verifier(),
            envelope(payload(2, target_key=a.OTHER_TARGET, **overrides)),
        )
    assert count(owned, CONSUMPTIONS) == 1
    assert count(owned, a.BROKER) == 1
    assert a.stored(owned, 2).decision is None  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "name",
    [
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
        "team_id",
        "broker_bundle_id",
        "broker_generation",
        "protocol",
        "algorithm",
        "approval_id",
    ],
)
def test_every_signed_field_must_equal_the_registered_challenge(
    owned: m1.Owned, name: str
) -> None:
    register(owned)
    other = {
        "request_digest": a.OTHER_DIGEST,
        "effect_fingerprint": hashlib.sha256(b"other").hexdigest(),
        "approval_id": "apr-9999",
    }.get(name, "substituted")
    forged = verified_decision(**{name: other})
    with pytest.raises(StorageError):
        decide(owned, a.Verifier(forged), b"x")
    untouched(owned)


def test_a_decision_missing_or_with_weak_presence_is_refused(owned: m1.Owned) -> None:
    register(owned)
    with pytest.raises(StorageError, match="trusted presence"):
        decide(
            owned, a.Verifier(verified_decision(trusted_presence_result="absent")), b"x"
        )
    with pytest.raises(StorageError, match="every payload field"):
        BrokerDecision(**{**_legacy(), "nonce": "nonce-1"})
    untouched(owned)


def _legacy() -> dict[str, Any]:
    return {
        f: getattr(a.broker_decision(), f)
        for f in (
            "broker_decision_id",
            "approval_id",
            "effect_intent_id",
            "request_digest",
            "target_key",
            "decision",
            "decided_by",
            "decided_at",
            "audit_reference",
        )
    }


def test_a_challenged_approval_refuses_a_decision_without_the_payload(
    owned: m1.Owned,
) -> None:
    register(owned)
    with pytest.raises(StorageError, match="complete attested decision"):
        decide(owned, a.Verifier(a.minimal_broker_decision()), b"x")
    untouched(owned)


def test_an_unchallenged_minimal_decision_is_refused_on_the_current_schema(
    owned: m1.Owned,
) -> None:
    """No challenge was registered: the legacy shape is not a way around the review."""
    with pytest.raises(StorageError, match="complete attested decision"):
        decide(owned, a.Verifier(a.minimal_broker_decision()), b"x")
    untouched(owned)


def test_an_attested_decision_needs_a_registered_challenge(owned: m1.Owned) -> None:
    with pytest.raises(StorageError, match="no registered review challenge"):
        decide(owned, a.Verifier(verified_decision()), b"x")
    untouched(owned)


def test_a_decision_at_or_after_the_deadline_is_refused(owned: m1.Owned) -> None:
    register(owned)
    late = envelope(payload(decided_at=r203.at(600_000)))
    with pytest.raises(StorageError, match="expired"):
        decide(owned, verifier(now_ms=600_005), late)
    untouched(owned)


def test_a_decision_backdated_before_its_challenge_is_refused(owned: m1.Owned) -> None:
    register(owned)  # registered at at(2)
    with pytest.raises(StorageError, match="before its challenge was registered"):
        decide(owned, verifier(), envelope(payload(decided_at=r203.at(1))))
    untouched(owned)
    decide(owned, verifier(), envelope(payload(decided_at=r203.at(2))))  # equal is fine
    assert a.stored(owned).decision == "approved"  # type: ignore[union-attr]


def test_a_lifecycle_fact_after_registration_blocks_the_decision(
    owned: m1.Owned,
) -> None:
    register(owned)
    ActionLifecycleService(
        owned.connection,
        owned.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=owned.generation,
    ).record(
        ActionLifecycleCommand(
            lifecycle_event_id="lifecycle-revoked",
            approval_id="apr-0001",
            effect_intent_id=a.iid(1),
            request_digest=a.DIGEST,
            target_key=a.TARGET,
            lifecycle_kind="revoked",
            actor_reference="native-broker:owner",
            recorded_at_us=a.BASE_US + 3_000,
            audit_reference=m18.audit_ref_for(m18.JOB_ID),
        ),
        core_now_us=a.BASE_US + 3_000,
    )
    with pytest.raises(Refusal):
        decide(owned, verifier(), envelope(payload()))
    assert count(owned, CONSUMPTIONS) == 0
    assert a.stored(owned).decision is None  # type: ignore[union-attr]


# --- atomicity -------------------------------------------------------------------------


def test_a_failure_after_consumption_rolls_back_the_consumption(
    owned: m1.Owned,
) -> None:
    """The decision is invalid for the approval contract, so it fails after the consume."""
    register(owned)
    forged = verified_decision(decided_by="not a valid principal!")
    with pytest.raises(Refusal) as caught:
        decide(owned, a.Verifier(forged), b"x")
    assert "not a valid Identifier" in str(caught.value)
    untouched(owned)
    decide(owned, verifier(), envelope(payload()))  # the challenge was never spent
    assert a.stored(owned).decision == "approved"  # type: ignore[union-attr]


def test_the_database_refuses_a_decision_that_skips_or_contradicts_the_consumption(
    owned: m1.Owned,
) -> None:
    register(owned)
    with (
        pytest.raises(sqlite3.IntegrityError, match="consumed its challenge"),
        a.guarded(owned),
    ):
        owned.connection.execute(
            f"INSERT INTO {a.BROKER} VALUES (?, 'apr-0001', 'broker-0001')",
            (a.WORKSPACE_ID,),
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="exact review challenge"),
        a.guarded(owned),
    ):
        owned.connection.execute(
            f"INSERT INTO {CONSUMPTIONS} VALUES (?, 'apr-0001', ?, 'broker-0001', "
            "'nonce-other', 'session-req-1', 'session-broker-1', 'approved', "
            "'present', 1, 1)",
            (a.WORKSPACE_ID, a.iid(1)),
        )
    untouched(owned)


def test_the_adapter_reads_its_clock_once_and_carries_it_as_verified_at(
    owned: m1.Owned,
) -> None:
    reads: list[datetime] = []

    def clock() -> datetime:
        reads.append(instant(5 + len(reads)))
        return reads[-1]

    got = BrokerActionReviewVerifier(config(), clock).verify(envelope(payload()))
    assert len(reads) == 1
    assert got.verified_at == reads[0].strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def test_signed_before_the_deadline_but_verified_after_it_is_refused(
    owned: m1.Owned,
) -> None:
    """max_age is broad, so the signature is fresh; the approval itself had expired."""
    register(owned)
    signed = envelope(payload(decided_at=r203.at(599_000)))
    with pytest.raises(StorageError, match="expired when it was verified"):
        decide(owned, verifier(now_ms=600_001), signed)
    untouched(owned)
    decide(owned, verifier(now_ms=599_500), signed)  # the same bytes, in time
    assert a.stored(owned).decision == "approved"  # type: ignore[union-attr]
    assert owned.connection.execute(
        f"SELECT decided_at_us, verified_at_us FROM {CONSUMPTIONS}"
    ).fetchone() == (a.BASE_US + 599_000_000, a.BASE_US + 599_500_000)


def test_the_database_refuses_an_incoherent_or_late_verified_at(
    owned: m1.Owned,
) -> None:
    register(owned)
    row = (
        f"INSERT INTO {CONSUMPTIONS} VALUES (?, 'apr-0001', ?, 'broker-0001', 'nonce-1', "
        "'session-req-1', 'session-broker-1', 'approved', 'present', ?, ?)"
    )
    for decided, verified, message in (
        (a.BASE_US + 3_000, a.BASE_US + 2_000, "CHECK"),  # verified before decided
        (a.BASE_US + 3_000, a.BASE_US + 600_000_000, "before its approval expires"),
    ):
        with pytest.raises(sqlite3.IntegrityError, match=message), a.guarded(owned):
            owned.connection.execute(row, (a.WORKSPACE_ID, a.iid(1), decided, verified))
    with (
        pytest.raises(sqlite3.IntegrityError, match="no earlier than its challenge"),
        a.guarded(owned),
    ):  # registered at BASE_US + 2_000; signed a millisecond before, verified after
        owned.connection.execute(
            row, (a.WORKSPACE_ID, a.iid(1), a.BASE_US + 1_000, a.BASE_US + 3_000)
        )
    untouched(owned)


def test_the_database_refuses_an_action_decision_that_skips_challenge_and_consumption(
    owned: m1.Owned,
) -> None:
    """No challenge row exists at all: the triggers do not depend on one."""
    with (
        pytest.raises(sqlite3.IntegrityError, match="consumed its challenge"),
        a.guarded(owned),
    ):
        owned.connection.execute(
            f"INSERT INTO {a.BROKER} VALUES (?, 'apr-0001', 'broker-0001')",
            (a.WORKSPACE_ID,),
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="consumed review decided"),
        a.guarded(owned),
    ):
        owned.connection.execute(
            "INSERT INTO omnivia_runtime_approval_decisions "
            "(workspace_id, approval_id, decision, decided_at_us, decided_by, audit_ref) "
            "VALUES (?, 'apr-0001', 'approved', ?, 'renderer-click', ?)",
            (a.WORKSPACE_ID, a.BASE_US + 1000, m18.audit_ref_for(m18.JOB_ID)),
        )
    untouched(owned)
