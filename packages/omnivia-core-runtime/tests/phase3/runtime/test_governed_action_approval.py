"""Governed actions slice 4: an action approval bound to its intent, decided by the broker.

Migration 0092 and the writer over it. An approval for an action is bound, in its
request, to one declared intent of its own run, that intent's exact request digest and
its resolved target; one intent is bound at most once. Under B1 the native broker owns
the decision: a bound approval is decided only through `record_broker_decision`, which
records the broker-attested principal and refuses a decision about any other action.
A new approval waits while an effect of the same kind on the same target is unresolved
(N5): any intent of that kind declaring that target, bound or not. An action intent
declares its resolved target, and an approval binds only that very target, so a legacy
intent that declared none is never bound. And the records, read back, drive the gateway: approved through the broker
authorizes, a denial authorizes nothing and leaves the intent predeclared.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_text_transport_migration as t34
import test_rt102_agent_runtime_migration as m18
import test_rt203_approval_capability_grant_repository as r203
import test_rt203_effect_guards_migration as m90
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.contracts.broker.v1.action_review import ALGORITHM, PROTOCOL
from omnivia_core_runtime.service.capability_gateway import (
    ActionProposal,
    BindingCandidate,
    CapabilityGatewayRefusal,
    DeterministicBindingResolver,
    RuntimeAuthority,
    authorize_invocation,
)
from omnivia_core_runtime.service.effect_reconciliation import (
    ACTION_EFFECT_SETTLED_NOT_APPLIED,
    read_action_effect_state,
)
from omnivia_core_runtime.storage.agent_runtime import (
    BrokerActionReviewChallenge,
    BrokerDecision,
    read_approval,
    read_capability_grant,
    read_effect_intent,
    read_policy_snapshot,
    record_approval_decision,
    record_broker_decision,
    register_broker_action_review_challenge,
    request_approval,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    fingerprint_schema,
    foreign_key_check,
    integrity_check,
    open_database,
)
from omnivia_core_runtime.storage.inventory import capture_inventory
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    canonical_schema_fingerprint,
    load_migrations,
    materialise_phase0_baseline,
)
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    read_effect_head,
)

from omnivia_core.contracts.v1 import Approval

MIGRATION_VERSION = 92
MIGRATION_NAME = "0092_runtime_action_approvals.sql"
WORKSPACE_ID = m18.WORKSPACE_ID
RUN_ID = m18.RUN_ID
BASE_US = m18.BASE_US
DIGEST = m18.DIGEST
OTHER_DIGEST = "sha256:" + "e" * 64
TARGET = "memory-store:local"
BINDINGS = "omnivia_runtime_approval_intents"
BROKER = "omnivia_runtime_approval_broker_decisions"
TARGETS = "omnivia_runtime_effect_intent_targets"
CONSUMPTIONS = "omnivia_runtime_action_review_consumptions"
FINGERPRINT = hashlib.sha256(b"effect").hexdigest()
OTHER_TARGET = "memory-store:other"

guarded = l2a.guarded
iid = l2a.iid


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: m1.Owned) -> m1.Owned:
    """A running run with an open attempt and a grant, and action intent 1 declared."""
    l2a.seed(owned)
    declare(owned, 1)
    return owned


def declare(holder: m1.Owned, n: int, target: str = TARGET) -> None:
    """Declare action intent `n`, with the target Core resolved for it."""
    l2a.declare(holder, n, target_key=target)


def allow_dispatch(holder: m1.Owned) -> None:
    """Append approval 1's allowed dispatch audit row, which 0101 requires before its issue."""
    with guarded(holder):
        l2a.insert(
            holder,
            "omnivia_runtime_action_dispatch_audit",
            {
                "workspace_id": WORKSPACE_ID,
                "audit_event_id": "test-allow-1",
                "allowed": 1,
                "reason": "current_permission_allows_dispatch",
                "transport_kind": "authenticated_local_ipc",
                "process_id": "process-1",
                "worker_id": "worker-1",
                "tenant_id": "tenant-1",
                "project_id": "project-1",
                "run_id": RUN_ID,
                "attempt_id": m18.ATTEMPT_ID,
                "capability_id": "memory.read",
                "binding_id": "binding-1",
                "approval_id": "apr-0001",
                "effect_intent_id": iid(1),
                "request_digest": DIGEST,
                "target_key": TARGET,
                "effect_kind": "memory.write",
                "destination_origin": "https://api.example.com",
                "decision_id": "broker-0001",
                "permission_revision": "perm-1",
                "recorded_at_us": BASE_US + 10_000,
            },
        )


def wait_id(n: int) -> str:
    return m18.WAIT_ID if n == 1 else f"wait-{n:04d}"


def approval(n: int = 1, **overrides: Any) -> Approval:
    """A pending approval request on its own wait, bound to intent `n`."""
    values: dict[str, Any] = {
        "approval_id": f"apr-{n:04d}",
        "wait_id": wait_id(n),
        "effect_intent_id": iid(n),
        "request_digest": DIGEST,
        "target_key": TARGET,
        # An action approval states the owner's deadline; r203's own far-off instant.
        "expires_at": r203.at(600_000),
    }
    values.update(overrides)
    return r203.approval(**values)


def ask(holder: m1.Owned, n: int = 1, **overrides: Any) -> None:
    if n != 1:
        # A step holds one unresolved wait, so each further approval waits on a step
        # of its own in the same run.
        with guarded(holder):
            m18.insert_step(holder, run_step_id=f"step-{n:04d}", ordinal=n)
            m18.insert_wait(holder, wait_id=wait_id(n), run_step_id=f"step-{n:04d}")
    request_approval(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        approval=approval(n, **overrides),
    )


def broker_decision(n: int = 1, **overrides: Any) -> BrokerDecision:
    """A complete attested decision, the shape 0100 requires; `register_challenge` is its pair."""
    values: dict[str, Any] = {
        "broker_decision_id": f"broker-{n:04d}",
        "approval_id": f"apr-{n:04d}",
        "effect_intent_id": iid(n),
        "request_digest": DIGEST,
        "target_key": TARGET,
        "decision": "approved",
        "decided_by": "owner-attested-by-broker",
        "decided_at": r203.at(1),
        "audit_reference": m18.audit_ref_for(m18.JOB_ID),
        "target_revision": "rev-1",
        "effect_fingerprint": FINGERPRINT,
        "workspace_id": WORKSPACE_ID,
        "run_id": RUN_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "destination_id": "destination-1",
        "requesting_session_id": "session-req-1",
        "broker_session_id": "session-broker-1",
        "nonce": f"nonce-{n:04d}",
        "trusted_presence_result": "present",
        "verified_at": r203.at(2),
        "team_id": "TEAM123456",
        "broker_bundle_id": "com.omnivia.broker",
        "broker_generation": "7",
        "protocol": PROTOCOL,
        "algorithm": ALGORITHM,
    }
    values.update(overrides)
    return BrokerDecision(**values)


def minimal_broker_decision(n: int = 1, **overrides: Any) -> BrokerDecision:
    """The pre-0100 shape: no payload beyond the binding. Refused on the current schema."""
    return minimal_broker_decision_of(broker_decision(n, **overrides))


def minimal_broker_decision_of(full: BrokerDecision) -> BrokerDecision:
    return BrokerDecision(
        **{
            f: getattr(full, f)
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
    )


def register_challenge(holder: m1.Owned, approval_id: str = "apr-0001") -> None:
    """Register the challenge `broker_decision` answers, from what Core stored for it."""
    row = read_approval(
        holder.connection, workspace_id=WORKSPACE_ID, approval_id=approval_id
    )
    assert row is not None and row.effect_intent_id is not None
    register_broker_action_review_challenge(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        challenge=BrokerActionReviewChallenge(
            approval_id=approval_id,
            effect_intent_id=row.effect_intent_id,
            request_digest=row.request_digest or "",
            target_key=row.target_key or "",
            target_revision="rev-1",
            effect_fingerprint=FINGERPRINT,
            run_id=row.run_id,
            attempt_id=m18.ATTEMPT_ID,
            destination_id="destination-1",
            requesting_session_id="session-req-1",
            broker_session_id="session-broker-1",
            nonce=f"nonce-{approval_id.removeprefix('apr-')}",
            team_id="TEAM123456",
            broker_bundle_id="com.omnivia.broker",
            broker_generation="7",
            registered_at=r203.at(1),
        ),
    )


def seed_consumption(holder: m1.Owned, n: int, broker_id: str) -> None:
    """Challenge + consumption for approval `n` by guarded SQL, so a test can write the
    0092 broker row directly behind it."""
    register_challenge(holder, f"apr-{n:04d}")
    with guarded(holder):
        l2a.insert(
            holder,
            CONSUMPTIONS,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": f"apr-{n:04d}",
                "effect_intent_id": iid(n),
                "broker_decision_id": broker_id,
                "nonce": f"nonce-{n:04d}",
                "requesting_session_id": "session-req-1",
                "broker_session_id": "session-broker-1",
                "decision": "approved",
                "trusted_presence_result": "present",
                "decided_at_us": BASE_US + 1000,
                "verified_at_us": BASE_US + 2000,
            },
        )


class Verifier:
    """Stands in for the B1-0 verifier: answers with what it was built with."""

    def __init__(self, answer: BrokerDecision | Exception | object) -> None:
        self.answer = answer
        self.attestations: list[bytes] = []

    def verify(self, attestation: bytes) -> BrokerDecision:
        self.attestations.append(attestation)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]


def has_review(holder: m1.Owned) -> bool:
    return (
        holder.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?",
            ("omnivia_runtime_action_review_challenges",),
        ).fetchone()
        is not None
    )


def broker_decides(
    holder: m1.Owned, answer: BrokerDecision | Exception | object
) -> None:
    if isinstance(answer, BrokerDecision) and not has_review(holder):
        # A workspace stopped before 0100 stores only the minimal decision.
        answer = minimal_broker_decision_of(answer)
    elif isinstance(answer, BrokerDecision):
        row = read_approval(
            holder.connection, workspace_id=WORKSPACE_ID, approval_id=answer.approval_id
        )
        if (
            row is not None
            and row.effect_intent_id is not None
            and row.decision is None
            and not holder.connection.execute(
                "SELECT 1 FROM omnivia_runtime_action_review_challenges "
                "WHERE approval_id = ?",
                (answer.approval_id,),
            ).fetchone()
        ):
            register_challenge(holder, answer.approval_id)
    record_broker_decision(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        attestation=b"signed-by-the-broker",
        verifier=Verifier(answer),
    )


def stored(holder: m1.Owned, n: int = 1) -> Approval | None:
    return read_approval(
        holder.connection, workspace_id=WORKSPACE_ID, approval_id=f"apr-{n:04d}"
    )


def count(holder: m1.Owned, table: str) -> int:
    return int(holder.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# --- the migration ---------------------------------------------------------------------


def test_0092_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == MIGRATION_VERSION]
    assert [m.name for m in found] == [MIGRATION_NAME]
    assert applied_migrations(owned.connection)[MIGRATION_VERSION] == found[0].checksum


@pytest.mark.parametrize("table", [TARGETS, BINDINGS, BROKER])
@pytest.mark.parametrize("statement", ["UPDATE {} SET workspace_id = workspace_id", "DELETE FROM {}"])
def test_every_0092_table_is_append_only_even_for_the_owner(
    seeded: m1.Owned, table: str, statement: str
) -> None:
    ask(seeded)
    broker_decides(seeded, broker_decision())
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), guarded(seeded):
        seeded.connection.execute(statement.format(table))


# --- the binding -----------------------------------------------------------------------


def test_a_bound_approval_reads_back_with_its_intent_digest_and_target(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    assert stored(seeded) == approval()


def test_a_binding_must_carry_its_intents_exact_digest(seeded: m1.Owned) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="exact request digest"):
        ask(seeded, request_digest=OTHER_DIGEST)
    assert stored(seeded) is None


def test_an_intent_is_bound_to_at_most_one_approval(seeded: m1.Owned) -> None:
    """One approval confirms one intent; a changed request is a new intent."""
    ask(seeded)
    with pytest.raises(sqlite3.IntegrityError, match="at most one approval"):
        ask(seeded, 2, effect_intent_id=iid(1))
    assert stored(seeded, 2) is None


@pytest.mark.parametrize("settled", ["issued", "declined", "committed"])
def test_an_approval_is_never_bound_to_an_intent_already_issued_or_settled(
    seeded: m1.Owned, settled: str
) -> None:
    """Bound while predeclared or never: after any settlement it confirms nothing."""
    if settled == "declined":
        l2a.decline(seeded, 1)
    else:
        l2a.issue(seeded, 1)
        if settled == "committed":
            l2a.retain(seeded, 1)
            l2a.link(seeded, 1)
    with pytest.raises(StorageError, match="only while it is predeclared"):
        ask(seeded)
    assert stored(seeded) is None
    assert count(seeded, BINDINGS) == 0


def test_the_schema_refuses_binding_an_issued_intent_for_any_writer(
    seeded: m1.Owned,
) -> None:
    """A raw fenced binding of an issued, unbound intent aborts; and it still blocks N5."""
    l2a.issue(seeded, 1)
    with pytest.raises(sqlite3.IntegrityError, match="only predeclared"):
        plain_approval_bound_raw(seeded, 1, TARGET)
    assert count(seeded, BINDINGS) == 0
    with pytest.raises(StorageError, match="unresolved or branched"):
        second_ask(seeded)
    assert stored(seeded, 2) is None


def test_a_binding_lands_only_before_its_approval_is_decided(seeded: m1.Owned) -> None:
    """An approval decided unbound is never made an action approval afterwards."""
    request_approval(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        approval=r203.approval(),
    )
    record_approval_decision(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        approval=r203.decided(),
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="before it is decided"),
        guarded(seeded),
    ):
        l2a.insert(
            seeded,
            BINDINGS,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": r203.APPROVAL_ID,
                "effect_intent_id": iid(1),
                "request_digest": DIGEST,
                "target_key": TARGET,
            },
        )
    assert count(seeded, BINDINGS) == 0


def test_an_approval_is_bound_only_to_a_declared_intent_of_its_own_run(
    seeded: m1.Owned,
) -> None:
    with pytest.raises(StorageError, match="not declared"):
        ask(seeded, effect_intent_id=iid(9))
    request_approval(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        approval=r203.approval(),
    )
    with pytest.raises(sqlite3.IntegrityError, match="of its own run"), guarded(seeded):
        l2a.insert(
            seeded,
            BINDINGS,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": r203.APPROVAL_ID,
                "effect_intent_id": iid(9),
                "request_digest": DIGEST,
                "target_key": TARGET,
            },
        )


# --- decided only through the broker ---------------------------------------------------


def test_the_broker_decision_is_recorded_with_the_principal_it_attested(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    broker_decides(seeded, broker_decision())
    assert stored(seeded) == replace(
        approval(),
        decision="approved",
        decided_at=r203.at(1),
        decided_by="owner-attested-by-broker",
        audit_reference=m18.audit_ref_for(m18.JOB_ID),
        broker_decision_id="broker-0001",
    )


def test_a_bound_approval_is_never_decided_around_the_broker(seeded: m1.Owned) -> None:
    ask(seeded)
    decided = replace(
        approval(),
        decision="approved",
        decided_at=r203.at(1),
        decided_by="renderer-click",
        audit_reference=m18.audit_ref_for(m18.JOB_ID),
        broker_decision_id="broker-0001",
    )
    with pytest.raises(StorageError, match="only through the native broker"):
        record_approval_decision(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            approval=decided,
        )
    # And the schema holds it for any writer: a raw decision with no broker row aborts.
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="only through the native broker|consumed review decided",
        ),
        guarded(seeded),
    ):
        l2a.insert(
            seeded,
            r203.DECISIONS,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": "apr-0001",
                "decision": "approved",
                "decided_at_us": BASE_US + 1000,
                "decided_by": "renderer-click",
                "audit_ref": m18.audit_ref_for(m18.JOB_ID),
            },
        )
    assert stored(seeded) == approval()


@pytest.mark.parametrize(
    "edited",
    [
        pytest.param({"request_digest": OTHER_DIGEST}, id="edited_request"),
        pytest.param({"target_key": "memory-store:other"}, id="moved_target"),
        pytest.param({"effect_intent_id": iid(2)}, id="another_intent"),
    ],
)
def test_a_broker_decision_about_another_action_records_nothing(
    seeded: m1.Owned, edited: dict[str, str]
) -> None:
    """Chat showed one action; an edit to it needs a fresh approval, not this one."""
    ask(seeded)
    with pytest.raises(StorageError, match="an edit needs a fresh approval"):
        broker_decides(seeded, broker_decision(**edited))
    assert stored(seeded) == approval()
    assert count(seeded, BROKER) == 0


def test_the_broker_decides_only_an_action_approval(seeded: m1.Owned) -> None:
    request_approval(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        approval=r203.approval(),
    )
    with pytest.raises(StorageError, match="not an action approval"):
        broker_decides(seeded, broker_decision(approval_id=r203.APPROVAL_ID))


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(ValueError("signature does not verify"), id="verifier_refuses"),
        pytest.param(object(), id="verifier_answers_nonsense"),
    ],
)
def test_an_unverified_attestation_records_nothing(seeded: m1.Owned, answer: object) -> None:
    ask(seeded)
    with pytest.raises((ValueError, StorageError)):
        broker_decides(seeded, answer)
    assert stored(seeded) == approval()


def test_one_broker_decision_decides_one_approval(seeded: m1.Owned) -> None:
    ask(seeded)
    broker_decides(seeded, broker_decision())
    declare(seeded, 2, OTHER_TARGET)
    ask(seeded, 2, target_key=OTHER_TARGET)
    with pytest.raises(
        sqlite3.IntegrityError, match="decides one approval|consumed once"
    ):
        broker_decides(
            seeded,
            broker_decision(
                2, broker_decision_id="broker-0001", target_key="memory-store:other"
            ),
        )
    assert stored(seeded, 2) == approval(2, target_key="memory-store:other")


# --- N5: no new approval while the same effect is unresolved ---------------------------


def second_ask(holder: m1.Owned, **overrides: Any) -> None:
    declare(holder, 2, overrides.get("target_key", TARGET))
    ask(holder, 2, **overrides)


def test_a_new_approval_waits_while_the_same_effect_is_undecided(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    with pytest.raises(StorageError, match="unresolved or branched"):
        second_ask(seeded)
    assert stored(seeded, 2) is None


def test_a_new_approval_waits_while_the_same_effect_is_issued_unknown(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    broker_decides(seeded, broker_decision())
    allow_dispatch(seeded)
    l2a.issue(seeded, 1)
    with pytest.raises(StorageError, match="unresolved or branched"):
        second_ask(seeded)


@pytest.mark.parametrize("settle", ["declined", "committed"])
def test_a_new_approval_is_admitted_once_the_same_effect_settles(
    seeded: m1.Owned, settle: str
) -> None:
    ask(seeded)
    if settle == "declined":
        l2a.decline(seeded, 1)
    else:
        broker_decides(seeded, broker_decision())
        allow_dispatch(seeded)
        l2a.issue(seeded, 1)
        l2a.retain(seeded, 1)
        l2a.link(seeded, 1)
    second_ask(seeded)
    assert stored(seeded, 2) == approval(2)


def test_another_target_is_another_effect(seeded: m1.Owned) -> None:
    ask(seeded)
    second_ask(seeded, target_key=OTHER_TARGET)
    assert stored(seeded, 2) == approval(2, target_key=OTHER_TARGET)


@pytest.mark.parametrize("issued", [False, True], ids=["predeclared", "issued"])
def test_an_intent_never_bound_to_an_approval_still_blocks_the_same_effect(
    seeded: m1.Owned, issued: bool
) -> None:
    """Intent 1 was never approved, yet it is the same effect in the world as 2."""
    if issued:
        l2a.issue(seeded, 1)
    assert count(seeded, BINDINGS) == 0
    with pytest.raises(StorageError, match="unresolved or branched"):
        second_ask(seeded)
    assert stored(seeded, 2) is None


def test_a_new_approval_waits_while_the_same_effect_is_branched(seeded: m1.Owned) -> None:
    l2a.issue(seeded, 1)
    m90.raw_settlement(seeded, 1, "stray-0001", "unknown")
    head = read_effect_head(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
    )
    assert head.resolution == EFFECT_HEAD_BRANCHED
    with pytest.raises(StorageError, match="unresolved or branched"):
        second_ask(seeded)
    assert stored(seeded, 2) is None


# --- the declared target ---------------------------------------------------------------


def plain_approval_bound_raw(holder: m1.Owned, n: int, target: str) -> None:
    """Any writer's binding of a plain approval to intent `n`, around the writer."""
    request_approval(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        approval=r203.approval(),
    )
    with guarded(holder):
        l2a.insert(
            holder,
            BINDINGS,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": r203.APPROVAL_ID,
                "effect_intent_id": iid(n),
                "request_digest": DIGEST,
                "target_key": target,
            },
        )


def test_an_action_intent_reads_back_with_its_declared_target(seeded: m1.Owned) -> None:
    l2a.declare(seeded, 2)
    assert read_effect_intent(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
    ) == l2a.intent(1, target_key=TARGET)
    assert read_effect_intent(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(2)
    ) == l2a.intent(2)
    assert count(seeded, TARGETS) == 1


def test_an_intent_target_lands_only_in_the_fenced_owners_workspace(
    seeded: m1.Owned,
) -> None:
    l2a.declare(seeded, 2)
    row = {"workspace_id": WORKSPACE_ID, "effect_intent_id": iid(2), "target_key": TARGET}
    with guarded(seeded), pytest.raises(sqlite3.IntegrityError, match="unguarded INSERT"):
        l2a.insert(seeded, TARGETS, {**row, "workspace_id": "ws-another-0001"})
    with guarded(seeded):
        l2a.insert(seeded, TARGETS, row)
    assert count(seeded, TARGETS) == 2


def test_an_intent_that_declared_no_target_is_never_bound(seeded: m1.Owned) -> None:
    """A legacy or non-action intent states no target, so no approval confirms one."""
    l2a.declare(seeded, 2)
    with pytest.raises(StorageError, match="declares no target"):
        ask(seeded, 2)
    assert stored(seeded, 2) is None
    with pytest.raises(sqlite3.IntegrityError, match="declared target of its intent"):
        plain_approval_bound_raw(seeded, 2, TARGET)


def test_an_approval_binds_only_the_target_its_intent_declared(seeded: m1.Owned) -> None:
    with pytest.raises(StorageError, match="names a target other than"):
        ask(seeded, target_key=OTHER_TARGET)
    assert stored(seeded) is None
    with pytest.raises(sqlite3.IntegrityError, match="declared target of its intent"):
        plain_approval_bound_raw(seeded, 1, OTHER_TARGET)
    assert count(seeded, BINDINGS) == 0


def test_a_workspace_stopped_before_0092_declares_and_reads_as_before(
    tmp_path: Path,
) -> None:
    """Shared code over a 0091 workspace: a legacy intent works, a target is refused."""
    path = tmp_path / "at-0091.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(MIGRATION_VERSION - 1):
        m1.bootstrap_and_migrate(path)
        holder = m1.take_ownership(path)
        try:
            l2a.seed(holder)
            l2a.declare(holder, 1)
            assert read_effect_intent(
                holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
            ) == l2a.intent(1)
            with pytest.raises(StorageError, match="predates 0092"):
                declare(holder, 2)
            assert (
                read_effect_intent(
                    holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(2)
                )
                is None
            )
        finally:
            holder.connection.close()


# --- the stored records drive the gateway ----------------------------------------------


def authorize(holder: m1.Owned, now: datetime) -> object:
    intent = read_effect_intent(holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1))
    grant = read_capability_grant(
        holder.connection, workspace_id=WORKSPACE_ID, capability_grant_id=r203.GRANT_ID
    )
    assert intent is not None and grant is not None
    policy = read_policy_snapshot(
        holder.connection,
        workspace_id=WORKSPACE_ID,
        policy_snapshot_id=grant.grant.policy_snapshot_id,
    )
    assert policy is not None
    authority = RuntimeAuthority(
        workspace_id=WORKSPACE_ID,
        run_id=RUN_ID,
        installation_id="install-1",
        run_status="running",
        policy=policy.snapshot,
        grant=grant.grant,
        permitted_effect_classes=frozenset({"local_mutation"}),
        effect_intent=intent,
        approval=stored(holder),
    )
    proposal = ActionProposal(
        workspace_id=WORKSPACE_ID,
        run_id=RUN_ID,
        capability_id=intent.capability_id,
        minimum_version="1.0",
        effect_class="local_mutation",
        purpose=grant.grant.purpose,
        requested_scopes=grant.grant.scopes,
        idempotency_key=intent.idempotency_key,
        request_digest=intent.request_digest,
        target_key=TARGET,
    )
    resolver = DeterministicBindingResolver(
        candidates=(
            BindingCandidate(
                binding_id="binding-1",
                source_id="core-local",
                capability_id=intent.capability_id,
                version="1.0",
                effect_class="local_mutation",
                scopes=grant.grant.scopes,
                workspace_id=WORKSPACE_ID,
                installation_id="install-1",
                approved=True,
                healthy=True,
                trusted=True,
                discovery_only=False,
            ),
        )
    )
    return authorize_invocation(proposal, authority=authority, resolver=resolver, now=now)


def decided_instant() -> datetime:
    return datetime.fromisoformat(r203.at(1))


def test_approved_through_the_broker_the_stored_records_authorize_that_intent(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    with pytest.raises(CapabilityGatewayRefusal):
        authorize(seeded, decided_instant())  # pending: no decision yet
    broker_decides(seeded, broker_decision())
    invocation = authorize(seeded, decided_instant() + timedelta(seconds=1))
    assert invocation.effect_intent_id == iid(1)  # type: ignore[attr-defined]
    assert invocation.approval_id == "apr-0001"  # type: ignore[attr-defined]


def test_a_denial_authorizes_nothing_and_settles_the_intent_not_committed(
    seeded: m1.Owned,
) -> None:
    ask(seeded)
    broker_decides(seeded, broker_decision(decision="rejected"))
    with pytest.raises(CapabilityGatewayRefusal):
        authorize(seeded, decided_instant() + timedelta(seconds=1))
    assert (
        read_action_effect_state(
            seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
        )
        == ACTION_EFFECT_SETTLED_NOT_APPLIED
    )


# --- REPLACE never rewrites an immutable identity --------------------------------------
#
# recursive_triggers is off, so INSERT OR REPLACE / REPLACE INTO deletes the conflicting
# row without running its DELETE guard. Each insert guard refuses an existing identity
# before conflict handling, and the row it would have replaced is still there.

REPLACE_VERBS = pytest.mark.parametrize(
    "verb", ["INSERT OR REPLACE INTO", "REPLACE INTO"]
)


def replace_row(
    holder: m1.Owned, verb: str, table: str, values: dict[str, object]
) -> None:
    holder.connection.execute(
        f"{verb} {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def rows(holder: m1.Owned, table: str) -> list[tuple[object, ...]]:
    return holder.connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()


def binding_row(n: int, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "workspace_id": WORKSPACE_ID,
        "approval_id": f"apr-{n:04d}",
        "effect_intent_id": iid(n),
        "request_digest": DIGEST,
        "target_key": TARGET,
    }
    values.update(overrides)
    return values


def broker_row(n: int, broker_id: str) -> dict[str, object]:
    return {
        "workspace_id": WORKSPACE_ID,
        "approval_id": f"apr-{n:04d}",
        "broker_decision_id": broker_id,
    }


@REPLACE_VERBS
def test_a_declared_target_is_never_replaced(seeded: m1.Owned, verb: str) -> None:
    before = rows(seeded, TARGETS)
    moved = {
        "workspace_id": WORKSPACE_ID,
        "effect_intent_id": iid(1),
        "target_key": OTHER_TARGET,
    }
    with (
        pytest.raises(sqlite3.IntegrityError, match="declares its target once"),
        guarded(seeded),
    ):
        replace_row(seeded, verb, TARGETS, moved)
    assert rows(seeded, TARGETS) == before == [(WORKSPACE_ID, iid(1), TARGET)]
    intent = read_effect_intent(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
    )
    assert intent is not None and intent.target_key == TARGET


@REPLACE_VERBS
def test_an_approvals_binding_is_never_replaced(seeded: m1.Owned, verb: str) -> None:
    """Primary key: apr-0001 cannot be re-pointed at another intent."""
    ask(seeded)
    declare(seeded, 2)
    before = rows(seeded, BINDINGS)
    with pytest.raises(sqlite3.IntegrityError, match="bound once"), guarded(seeded):
        replace_row(seeded, verb, BINDINGS, binding_row(1, effect_intent_id=iid(2)))
    assert rows(seeded, BINDINGS) == before
    assert stored(seeded) == approval()


@REPLACE_VERBS
def test_an_intents_binding_is_never_taken_by_another_approval(
    seeded: m1.Owned, verb: str
) -> None:
    """Unique key: apr-0002 cannot steal intent 1 from apr-0001."""
    ask(seeded)
    ask(seeded, 2, effect_intent_id=None, request_digest=None, target_key=None)
    before = rows(seeded, BINDINGS)
    with (
        pytest.raises(sqlite3.IntegrityError, match="at most one approval"),
        guarded(seeded),
    ):
        replace_row(seeded, verb, BINDINGS, binding_row(2, effect_intent_id=iid(1)))
    assert rows(seeded, BINDINGS) == before
    assert stored(seeded) == approval()


@REPLACE_VERBS
def test_an_approvals_broker_decision_is_never_replaced(
    seeded: m1.Owned, verb: str
) -> None:
    """Primary key: a broker row on an undecided approval is not swapped for another."""
    ask(seeded)
    seed_consumption(seeded, 1, "broker-0001")
    with guarded(seeded):
        l2a.insert(seeded, BROKER, broker_row(1, "broker-0001"))
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="one broker decision|consumed its challenge"
        ),
        guarded(seeded),
    ):
        replace_row(seeded, verb, BROKER, broker_row(1, "broker-0009"))
    assert rows(seeded, BROKER) == [(WORKSPACE_ID, "apr-0001", "broker-0001")]


@REPLACE_VERBS
def test_a_broker_decision_is_never_taken_by_another_approval(
    seeded: m1.Owned, verb: str
) -> None:
    """Unique key: apr-0002 cannot take broker-0001 from apr-0001."""
    ask(seeded)
    declare(seeded, 2, OTHER_TARGET)
    ask(seeded, 2, target_key=OTHER_TARGET)
    seed_consumption(seeded, 1, "broker-0001")
    with guarded(seeded):
        l2a.insert(seeded, BROKER, broker_row(1, "broker-0001"))
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="decides one approval|consumed its challenge"
        ),
        guarded(seeded),
    ):
        replace_row(seeded, verb, BROKER, broker_row(2, "broker-0001"))
    assert rows(seeded, BROKER) == [(WORKSPACE_ID, "apr-0001", "broker-0001")]


@REPLACE_VERBS
@pytest.mark.parametrize("kind", ["action", "plain"])
def test_a_rejected_approval_never_flips_to_approved(
    seeded: m1.Owned, verb: str, kind: str
) -> None:
    """0022's decision key: a REPLACE cannot re-answer a rejection."""
    if kind == "action":
        ask(seeded)
        broker_decides(seeded, broker_decision(decision="rejected"))
    else:
        request_approval(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            approval=r203.approval(),
        )
        record_approval_decision(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            approval=r203.decided(decision="rejected"),
        )
    before = rows(seeded, r203.DECISIONS)
    flipped = {
        "workspace_id": WORKSPACE_ID,
        "approval_id": "apr-0001",
        "decision": "approved",
        "decided_at_us": BASE_US + 2000,
        "decided_by": "renderer-click",
        "audit_ref": m18.audit_ref_for(m18.JOB_ID),
    }
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="one decision|consumed review decided"
        ),
        guarded(seeded),
    ):
        replace_row(seeded, verb, r203.DECISIONS, flipped)
    assert rows(seeded, r203.DECISIONS) == before
    approval_now = stored(seeded)
    assert approval_now is not None and approval_now.decision == "rejected"


# --- a populated 0091 workspace reaches 0092 -------------------------------------------

#: Every object 0092 creates, by sqlite_master type and name.
OBJECTS_0092 = {
    ("table", TARGETS),
    ("table", BINDINGS),
    ("table", BROKER),
    # WITHOUT ROWID: the primary key is the table; only each UNIQUE gets an index.
    ("index", f"sqlite_autoindex_{BINDINGS}_2"),
    ("index", f"sqlite_autoindex_{BROKER}_2"),
    *(
        ("trigger", f"omnivia_guard_runtime_{name}_{verb}")
        for name in (
            "effect_intent_targets",
            "approval_intents",
            "approval_broker_decisions",
        )
        for verb in ("insert", "update", "delete")
    ),
    ("trigger", "omnivia_guard_runtime_approval_decisions_through_broker"),
    ("trigger", "omnivia_guard_runtime_approval_decisions_never_replaced"),
}


def schema_objects(connection: sqlite3.Connection) -> dict[tuple[str, str], str | None]:
    return {
        (str(kind), str(name)): sql
        for kind, name, sql in connection.execute(
            "SELECT type, name, sql FROM sqlite_master"
        )
    }


def test_a_populated_0091_workspace_reaches_0092_with_every_prior_fact_intact(
    tmp_path: Path,
) -> None:
    """Legacy intents keep no target, legacy decisions keep their answer, nothing backfills.

    Before 0092: intent 1 declared and 3 issued, neither stating a target, and a plain
    approval rejected through the writer. 0092 adds only its own objects; afterwards the
    legacy rows read exactly as before, and the new guards hold for new rows and old.
    """
    path = tmp_path / "at-0091.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(MIGRATION_VERSION - 1):
        m1.bootstrap_and_migrate(path)
        holder = m1.take_ownership(path)
        try:
            l2a.seed(holder)
            l2a.declare(holder, 1)
            l2a.declare(holder, 3)
            l2a.issue(holder, 3)
            request_approval(
                holder.connection,
                holder.identity,
                workspace_id=WORKSPACE_ID,
                fencing_generation=holder.generation,
                approval=r203.approval(),
            )
            record_approval_decision(
                holder.connection,
                holder.identity,
                workspace_id=WORKSPACE_ID,
                fencing_generation=holder.generation,
                approval=r203.decided(decision="rejected"),
            )
            legacy_intents = {
                n: read_effect_intent(
                    holder.connection,
                    workspace_id=WORKSPACE_ID,
                    effect_intent_id=iid(n),
                )
                for n in (1, 3)
            }
            legacy_approval = stored(holder)
            legacy_head = read_effect_head(
                holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(3)
            )
            before = capture_inventory(holder.connection)
            objects_before = schema_objects(holder.connection)
        finally:
            holder.connection.close()
    assert legacy_intents == {1: l2a.intent(1), 3: l2a.intent(3)}
    assert legacy_approval == r203.decided(decision="rejected")

    with m1.migration_catalogue_through(MIGRATION_VERSION):
        applied = [m.version for m in t34.apply_remaining_migrations(path)]
    assert applied == [MIGRATION_VERSION]

    (migration,) = [m for m in load_migrations() if m.version == MIGRATION_VERSION]
    assert migration.name == MIGRATION_NAME
    assert (
        hashlib.sha256(migration.sql.encode("utf-8")).hexdigest() == migration.checksum
    )
    authority = json.loads(
        (
            Path(__file__).resolve().parents[5]
            / "contracts"
            / "migrations"
            / "v1"
            / "allocations.json"
        ).read_text(encoding="utf-8")
    )
    (entry,) = [e for e in authority["allocations"] if e["number"] == MIGRATION_VERSION]
    assert (entry["filename"], entry["state"], entry["predecessor"]) == (
        MIGRATION_NAME,
        "candidate",
        MIGRATION_VERSION - 1,
    )
    assert entry["sha256"] == migration.checksum

    with m1.migration_catalogue_through(MIGRATION_VERSION), closing(
        open_database(path, OpenMode.EPHEMERAL)
    ) as upgraded:
        assert applied_migrations(upgraded)[MIGRATION_VERSION] == migration.checksum
        after = capture_inventory(upgraded)
        ledger = {"omnivia_migration_attempts", "omnivia_schema_migrations"}
        for table in before.tables:
            if table.name not in ledger:
                assert after.table(table.name) == table, table.name
        objects_after = schema_objects(upgraded)
        # No prior object changed, and 0092 created exactly its own.
        assert {k: objects_after.get(k) for k in objects_before} == objects_before
        assert set(objects_after) - set(objects_before) == OBJECTS_0092
        for table in (TARGETS, BINDINGS, BROKER):
            assert after.table(table) is not None and after.table(table).row_count == 0  # type: ignore[union-attr]
        assert integrity_check(upgraded) == []
        assert foreign_key_check(upgraded) == []
        assert fingerprint_schema(upgraded).matches(canonical_schema_fingerprint())

    holder = m1.take_ownership(path)
    try:
        # Pre-0092 paths read as they did: no target, the same answer, the same head.
        for n in (1, 3):
            assert (
                read_effect_intent(
                    holder.connection,
                    workspace_id=WORKSPACE_ID,
                    effect_intent_id=iid(n),
                )
                == legacy_intents[n]
            )
        assert stored(holder) == legacy_approval
        assert (
            read_effect_head(
                holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(3)
            )
            == legacy_head
        )
        # The new guards hold, for new rows and old.
        declare(holder, 2)
        with (
            pytest.raises(sqlite3.IntegrityError, match="declares its target once"),
            guarded(holder),
        ):
            replace_row(
                holder,
                "REPLACE INTO",
                TARGETS,
                {
                    "workspace_id": WORKSPACE_ID,
                    "effect_intent_id": iid(2),
                    "target_key": OTHER_TARGET,
                },
            )
        ask(holder, 2)
        with pytest.raises(sqlite3.IntegrityError, match="bound once"), guarded(holder):
            replace_row(
                holder,
                "REPLACE INTO",
                BINDINGS,
                binding_row(2, effect_intent_id=iid(1)),
            )
        broker_decides(holder, broker_decision(2))
        with (
            pytest.raises(
                sqlite3.IntegrityError,
                match="one broker decision|consumed its challenge",
            ),
            guarded(holder),
        ):
            replace_row(holder, "REPLACE INTO", BROKER, broker_row(2, "broker-0009"))
        legacy_flip = {
            "workspace_id": WORKSPACE_ID,
            "approval_id": r203.APPROVAL_ID,
            "decision": "approved",
            "decided_at_us": BASE_US + 2000,
            "decided_by": "renderer-click",
            "audit_ref": m18.audit_ref_for(m18.JOB_ID),
        }
        with (
            pytest.raises(sqlite3.IntegrityError, match="one decision"),
            guarded(holder),
        ):
            replace_row(holder, "INSERT OR REPLACE INTO", r203.DECISIONS, legacy_flip)
        assert stored(holder) == legacy_approval
        # A legacy intent states no target, so nothing binds it; none was backfilled.
        with pytest.raises(StorageError, match="declares no target"):
            ask(holder, 3, effect_intent_id=iid(1))
        assert rows(holder, TARGETS) == [(WORKSPACE_ID, iid(2), TARGET)]
    finally:
        holder.connection.close()
