"""Production dispatch authority for a governed action (R151 B1 finding 2, migration 0101).

The Core-owned `CurrentPermissionResolver`, the durable `DispatchAuditSink` and their one
composition. What is proved: an allow returns the existing 18-field permit only after the
allowed audit row and the `unknown` issue settlement committed together; the resolver
re-reads Core's own state on every call and refuses any substitution or any state that
is no longer the approved, review-consumed, still-unissued action; a failure in the
resolver, the audit or the issue returns no permit and leaves neither row; one approval,
intent or broker decision yields at most one allowed dispatch; and a refusal is a
bounded, secret-free row of its own.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_governed_action_approval as a
import test_rt102_agent_runtime_migration as m18
import test_rt203_approval_capability_grant_repository as r203
from omnivia_core_runtime.service.action_dispatch_authority import (
    DispatchBinding,
    ProductionPermissionResolver,
    authorize_governed_action_dispatch,
)
from omnivia_core_runtime.service.action_lifecycle import (
    ActionLifecycleCommand,
    ActionLifecycleService,
)
from omnivia_core_runtime.service.capability_gateway import AuthorizedInvocation
from omnivia_core_runtime.service.gateway_dispatch_authority import (
    ALLOW_REASON,
    REFUSE_AUDIT_UNAVAILABLE,
    REFUSE_MALFORMED_CONTEXT,
    REFUSE_PERMISSION_UNAVAILABLE,
    TRANSPORT_CLOUD_SERVICE,
    TRANSPORT_LOCAL_IPC,
    DispatchContext,
    DispatchPermit,
    GatewayDispatchRefusal,
)
from omnivia_core_runtime.storage.agent_runtime import (
    BrokerActionReviewChallenge,
    issue_effect,
    register_broker_action_review_challenge,
)
from omnivia_core_runtime.storage.connection import StorageError, authorised
from omnivia_core_runtime.storage.migrations import applied_migrations, load_migrations
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    runtime_stop_writer,
)

AUDIT = "omnivia_runtime_action_dispatch_audit"
ORIGIN = "https://api.example.com"
SECRET = "ghp_" + "A" * 36
AUDIT_REF = m18.audit_ref_for(m18.JOB_ID)
BINDING = DispatchBinding(
    process_id="process-1",
    worker_id="worker-1",
    tenant_id="tenant-1",
    project_id="project-1",
    transport_kind=TRANSPORT_LOCAL_IPC,
    binding_id="binding-1",
    destination_id="destination-1",
    destination_origin=ORIGIN,
)
PERMIT_FIELDS = {
    "decision_id",
    "process_id",
    "worker_id",
    "tenant_id",
    "project_id",
    "run_id",
    "attempt_id",
    "capability_id",
    "binding_id",
    "approval_id",
    "effect_intent_id",
    "request_digest",
    "target_key",
    "effect_kind",
    "destination_origin",
    "permission_revision",
    "authorized_at",
    "expires_at",
}


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    a.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    a.l2a.seed(holder)
    a.declare(holder, 1)
    a.ask(holder)
    yield holder
    holder.connection.close()


def at(ms: int) -> datetime:
    return datetime.fromisoformat(r203.at(ms))


def approve(
    holder: m1.Owned,
    n: int = 1,
    *,
    target_revision: str = "rev-1",
    effect_fingerprint: str = a.FINGERPRINT,
    decision: str = "approved",
) -> None:
    """Register approval `n`'s challenge, then let the broker decide it."""
    register_broker_action_review_challenge(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        challenge=BrokerActionReviewChallenge(
            approval_id=f"apr-{n:04d}",
            effect_intent_id=a.iid(n),
            request_digest=a.DIGEST,
            target_key=a.TARGET if n == 1 else a.OTHER_TARGET,
            target_revision=target_revision,
            effect_fingerprint=effect_fingerprint,
            run_id=a.RUN_ID,
            attempt_id=m18.ATTEMPT_ID,
            destination_id="destination-1",
            requesting_session_id="session-req-1",
            broker_session_id="session-broker-1",
            nonce=f"nonce-{n:04d}",
            team_id="TEAM123456",
            broker_bundle_id="com.omnivia.broker",
            broker_generation="7",
            registered_at=r203.at(1),
        ),
    )
    a.broker_decides(
        holder,
        a.broker_decision(
            n,
            decision=decision,
            target_key=a.TARGET if n == 1 else a.OTHER_TARGET,
            target_revision=target_revision,
            effect_fingerprint=effect_fingerprint,
        ),
    )


def invocation(**overrides: Any) -> AuthorizedInvocation:
    values: dict[str, Any] = {
        "workspace_id": a.WORKSPACE_ID,
        "run_id": a.RUN_ID,
        "capability_id": "memory.read",
        "binding_id": "binding-1",
        "binding_source_id": "source-1",
        "binding_version": "1.0.0",
        "effect_class": "external_write",
        "scopes": (),
        "purpose": "operations.support",
        "capability_grant_id": r203.GRANT_ID,
        "policy_snapshot_id": r203.POLICY_ID,
        "idempotency_key": "effect-key-0001",
        "request_digest": a.DIGEST,
        "effect_intent_id": a.iid(1),
        "target_key": a.TARGET,
        "effect_kind": "memory.write",
        "evidence_item_ids": (),
        "authorized_at": at(5),
        "approval_id": "apr-0001",
    }
    values.update(overrides)
    return AuthorizedInvocation(**values)


def context(**overrides: Any) -> DispatchContext:
    values: dict[str, Any] = {
        "process_id": "process-1",
        "worker_id": "worker-1",
        "tenant_id": "tenant-1",
        "project_id": "project-1",
        "run_id": a.RUN_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "transport_kind": TRANSPORT_LOCAL_IPC,
        "destination": ORIGIN,
        "ambient_database_authority": False,
        "ambient_secret_authority": False,
    }
    values.update(overrides)
    return DispatchContext(**values)


def dispatch(
    holder: m1.Owned,
    *,
    inv: AuthorizedInvocation | None = None,
    ctx: DispatchContext | None = None,
    binding: DispatchBinding = BINDING,
    now_ms: int = 10,
    event: str = "dispatch-audit-1",
    settlement: str = "dispatch-issue-1",
    audit_ref: str = AUDIT_REF,
) -> DispatchPermit:
    return authorize_governed_action_dispatch(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        binding=binding,
        invocation=inv or invocation(),
        context=ctx or context(),
        now=at(now_ms),
        audit_event_id=event,
        issue_settlement_id=settlement,
        issue_audit_ref=audit_ref,
    )


def audit_rows(holder: m1.Owned) -> list[tuple[Any, ...]]:
    return holder.connection.execute(
        f"SELECT audit_event_id, allowed, reason, decision_id, permission_revision "
        f"FROM {AUDIT} ORDER BY audit_event_id"
    ).fetchall()


def allowed_count(holder: m1.Owned) -> int:
    return int(
        holder.connection.execute(
            f"SELECT COUNT(*) FROM {AUDIT} WHERE allowed = 1"
        ).fetchone()[0]
    )


def settlements(holder: m1.Owned) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in holder.connection.execute(
            f"SELECT effect_settlement_id, outcome FROM {a.m90.m23.SETTLEMENTS} "
            "ORDER BY effect_settlement_id"
        )
    ]


def refused(holder: m1.Owned, reason: str, **kwargs: Any) -> None:
    """The call refused with `reason`, and neither an allowed row nor an issue exists."""
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(holder, **kwargs)
    assert caught.value.reason == reason
    assert allowed_count(holder) == 0
    assert settlements(holder) == []


# --- the migration ---------------------------------------------------------------------


def test_0101_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 101]
    assert [m.name for m in found] == ["0101_runtime_action_dispatch_audit.sql"]
    assert applied_migrations(owned.connection)[101] == found[0].checksum


@pytest.mark.parametrize(
    "statement", ["UPDATE {} SET reason = reason", "DELETE FROM {}"]
)
def test_the_audit_table_is_append_only_even_for_the_owner(
    owned: m1.Owned, statement: str
) -> None:
    approve(owned)
    dispatch(owned)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), a.guarded(owned):
        owned.connection.execute(statement.format(AUDIT))


def audit_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": a.WORKSPACE_ID,
        "audit_event_id": "raw-1",
        "allowed": 1,
        "reason": ALLOW_REASON,
        "transport_kind": TRANSPORT_LOCAL_IPC,
        "process_id": "process-1",
        "worker_id": "worker-1",
        "tenant_id": "tenant-1",
        "project_id": "project-1",
        "run_id": a.RUN_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "capability_id": "memory.read",
        "binding_id": "binding-1",
        "approval_id": "apr-0001",
        "effect_intent_id": a.iid(1),
        "request_digest": a.DIGEST,
        "target_key": a.TARGET,
        "effect_kind": "memory.write",
        "destination_origin": ORIGIN,
        "decision_id": "broker-0001",
        "permission_revision": "perm-1",
        "recorded_at_us": a.BASE_US + 10_000,
    }
    values.update(overrides)
    return values


def raw_insert(holder: m1.Owned, **overrides: Any) -> None:
    with a.guarded(holder):
        a.l2a.insert(holder, AUDIT, audit_row(**overrides))


def test_an_allowed_row_names_an_approved_consumed_action(owned: m1.Owned) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="approved, review-consumed"):
        raw_insert(owned)  # approval 1 is still pending
    approve(owned)
    raw_insert(owned)
    assert allowed_count(owned) == 1


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"approval_id": "apr-0002"}, "approved, review-consumed"),
        ({"effect_intent_id": a.iid(2)}, "at most one|approved, review-consumed"),
        ({"request_digest": a.OTHER_DIGEST}, "approved, review-consumed"),
        ({"target_key": a.OTHER_TARGET}, "approved, review-consumed"),
        ({"decision_id": "broker-9999"}, "approved, review-consumed"),
        ({"capability_id": "memory.write"}, "approved, review-consumed"),
        ({"effect_kind": "memory.other"}, "approved, review-consumed"),
        ({"attempt_id": "att-other"}, "approved, review-consumed"),
        ({"recorded_at_us": a.BASE_US + 600_000_000_000}, "approved, review-consumed"),
        ({"permission_revision": None}, "NOT NULL|CHECK"),
        ({"destination_origin": "http://api.example.com"}, "CHECK"),
        ({"reason": "other_reason"}, "CHECK"),
    ],
)
def test_an_allowed_row_is_complete_exact_and_unexpired(
    owned: m1.Owned, overrides: dict[str, Any], message: str
) -> None:
    approve(owned)
    with pytest.raises(sqlite3.IntegrityError, match=message):
        raw_insert(owned, **overrides)
    assert audit_rows(owned) == []


def test_one_approval_intent_and_decision_allow_at_most_one_dispatch(
    owned: m1.Owned,
) -> None:
    approve(owned)
    raw_insert(owned)
    with pytest.raises(sqlite3.IntegrityError, match="at most one allowed"):
        raw_insert(owned, audit_event_id="raw-2")
    with pytest.raises(sqlite3.IntegrityError, match="never replaced"):
        raw_insert(owned)
    with pytest.raises(sqlite3.IntegrityError), a.guarded(owned):
        owned.connection.execute(
            f"INSERT OR REPLACE INTO {AUDIT} SELECT * FROM {AUDIT}"
        )
    assert allowed_count(owned) == 1


def test_an_allowed_row_is_refused_after_an_issue_a_lifecycle_or_a_closed_attempt(
    owned: m1.Owned,
) -> None:
    approve(owned)
    with a.guarded(owned):
        m18.insert_attempt_outcome(owned)
    with pytest.raises(sqlite3.IntegrityError, match="open attempt"):
        raw_insert(owned)


def test_a_refusal_row_keeps_only_what_was_proved_and_is_unconstrained_by_the_action(
    owned: m1.Owned,
) -> None:
    raw_insert(
        owned,
        allowed=0,
        reason="malformed_dispatch_context",
        process_id=None,
        approval_id="apr-9999",
        decision_id=None,
        permission_revision=None,
    )
    assert audit_rows(owned) == [("raw-1", 0, "malformed_dispatch_context", None, None)]
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        raw_insert(
            owned, audit_event_id="raw-2", allowed=0
        )  # allow reason, refusal flag


# --- the happy path --------------------------------------------------------------------


def test_an_allow_returns_the_exact_permit_after_audit_and_issue_committed(
    owned: m1.Owned,
) -> None:
    approve(owned)
    permit = dispatch(owned)
    assert {f.name for f in fields(DispatchPermit)} == PERMIT_FIELDS
    assert len(fields(permit)) == 18
    assert (
        permit.decision_id,
        permit.process_id,
        permit.worker_id,
        permit.tenant_id,
        permit.project_id,
        permit.run_id,
        permit.attempt_id,
        permit.capability_id,
        permit.binding_id,
        permit.approval_id,
        permit.effect_intent_id,
        permit.request_digest,
        permit.target_key,
        permit.effect_kind,
        permit.destination_origin,
        permit.authorized_at,
        permit.expires_at,
    ) == (
        "broker-0001",
        "process-1",
        "worker-1",
        "tenant-1",
        "project-1",
        a.RUN_ID,
        m18.ATTEMPT_ID,
        "memory.read",
        "binding-1",
        "apr-0001",
        a.iid(1),
        a.DIGEST,
        a.TARGET,
        "memory.write",
        ORIGIN,
        at(10),
        at(10) + timedelta(minutes=1),
    )
    assert permit.permission_revision.startswith("perm-")
    # Both durable facts exist and nothing is pending: the service connection holds an
    # exclusive lock, so a second reader cannot open; instead a ROLLBACK finds no
    # transaction to undo, which is the commit having happened before the return.
    assert not owned.connection.in_transaction
    with pytest.raises(sqlite3.OperationalError, match="no transaction"):
        owned.connection.execute("ROLLBACK")
    assert owned.connection.execute(
        f"SELECT allowed, reason, decision_id, permission_revision FROM {AUDIT}"
    ).fetchall() == [(1, ALLOW_REASON, "broker-0001", permit.permission_revision)]
    assert settlements(owned) == [("dispatch-issue-1", "unknown")]


def test_the_window_never_outlives_the_approval_deadline(owned: m1.Owned) -> None:
    approve(owned)
    deadline = datetime.fromisoformat(r203.at(600_000))
    permit = dispatch(owned, now_ms=599_990)
    assert permit.expires_at == deadline


def test_the_permission_revision_is_stable_and_binds_the_challenge_facts(
    owned: m1.Owned, tmp_path: Path
) -> None:
    approve(owned)
    resolver = ProductionPermissionResolver(
        owned.connection, workspace_id=a.WORKSPACE_ID, binding=BINDING, now=at(10)
    )
    first = resolver.resolve(context(), invocation())
    assert resolver.resolve(context(), invocation()) == first
    assert first.decision_id == "broker-0001"
    revisions = {first.permission_revision}
    for index, overrides in enumerate(
        [{"target_revision": "rev-2"}, {"effect_fingerprint": "e" * 64}]
    ):
        path = tmp_path / f"other-{index}.sqlite"
        a.materialise_phase0_baseline(path)
        m1.bootstrap_and_migrate(path)
        other = m1.take_ownership(path)
        try:
            a.l2a.seed(other)
            a.declare(other, 1)
            a.ask(other)
            approve(other, **overrides)
            changed = ProductionPermissionResolver(
                other.connection,
                workspace_id=a.WORKSPACE_ID,
                binding=BINDING,
                now=at(10),
            ).resolve(context(), invocation())
            revisions.add(changed.permission_revision)
        finally:
            other.connection.close()
    assert len(revisions) == 3


# --- the resolver refuses substitutions ------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"workspace_id": "ws-other"},
        {"run_id": "run-other"},
        {"approval_id": "apr-0002"},
        {"effect_intent_id": a.iid(2)},
        {"request_digest": a.OTHER_DIGEST},
        {"target_key": a.OTHER_TARGET},
        {"effect_kind": "memory.other"},
        {"capability_id": "memory.write"},
        {"capability_grant_id": "cap-0002"},
        {"policy_snapshot_id": "policy-other"},
        {"binding_id": "binding-2"},
        {"idempotency_key": "effect-key-9999"},
    ],
)
def test_the_resolver_refuses_a_substituted_invocation(
    owned: m1.Owned, overrides: dict[str, Any]
) -> None:
    approve(owned)
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE, inv=invocation(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"process_id": "process-2"},
        {"worker_id": "worker-2"},
        {"tenant_id": "tenant-2"},
        {"project_id": "project-2"},
        {"run_id": "run-other"},
        {"attempt_id": "att-other"},
        {"transport_kind": TRANSPORT_CLOUD_SERVICE},
        {"destination": "https://other.example.com"},
    ],
)
def test_the_resolver_refuses_a_substituted_context(
    owned: m1.Owned, overrides: dict[str, Any]
) -> None:
    approve(owned)
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE, ctx=context(**overrides))


def test_the_resolver_refuses_another_configured_destination(owned: m1.Owned) -> None:
    approve(owned)
    # The challenge named destination-1; a binding for another destination is not it.
    elsewhere = replace(BINDING, destination_id="destination-2")
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE, binding=elsewhere)


def test_a_challenge_fact_that_is_gone_cannot_be_omitted(owned: m1.Owned) -> None:
    approve(owned)
    with authorised(owned.connection, mutations=True, ddl=True):
        owned.connection.execute(
            "DROP TRIGGER omnivia_guard_runtime_action_review_consumptions_delete"
        )
        owned.connection.execute(
            "DELETE FROM omnivia_runtime_action_review_consumptions"
        )
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE)


# --- the resolver refuses states that are no longer the approved action ----------------


def test_a_pending_approval_is_refused(owned: m1.Owned) -> None:
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE)


def test_a_denied_approval_is_refused(owned: m1.Owned) -> None:
    approve(owned, decision="rejected")
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned)
    assert caught.value.reason == REFUSE_PERMISSION_UNAVAILABLE
    assert allowed_count(owned) == 0
    # Only the denial's own not-issued answer exists; nothing was issued.
    assert [outcome for _, outcome in settlements(owned)] == ["not_committed"]


def test_an_expired_approval_is_refused(owned: m1.Owned) -> None:
    approve(owned)
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE, now_ms=600_000)


def test_a_lifecycle_fact_is_refused(owned: m1.Owned) -> None:
    approve(owned)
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
            audit_reference=AUDIT_REF,
        ),
        core_now_us=a.BASE_US + 3_000,
    )
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned)
    assert caught.value.reason == REFUSE_PERMISSION_UNAVAILABLE
    assert allowed_count(owned) == 0
    # Only the lifecycle's own not-issued answer exists; nothing was issued.
    assert [outcome for _, outcome in settlements(owned)] == ["not_committed"]


def test_a_closed_attempt_is_refused(owned: m1.Owned) -> None:
    approve(owned)
    with a.guarded(owned):
        m18.insert_attempt_outcome(owned)
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE)


def test_a_run_that_is_not_running_is_refused(owned: m1.Owned) -> None:
    approve(owned)
    with a.guarded(owned):
        m18.insert_event(
            owned,
            sequence=2,
            runtime_event_id="evt-0003",
            occurred_at_us=a.BASE_US + 5,
            event_kind="run_cancelled",
            run_status="cancelled",
        )
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE)


# --- failures return no permit and leave nothing ---------------------------------------


def test_an_issue_failure_after_the_audit_rolls_both_back(owned: m1.Owned) -> None:
    approve(owned)
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned, audit_ref="aud-missing")
    assert caught.value.reason == REFUSE_AUDIT_UNAVAILABLE
    assert audit_rows(owned) == []
    assert settlements(owned) == []
    assert not owned.connection.in_transaction
    # Nothing was consumed by the failure: the same action still dispatches once.
    assert dispatch(owned, event="dispatch-audit-2").decision_id == "broker-0001"


def test_an_audit_failure_issues_nothing(owned: m1.Owned) -> None:
    approve(owned)
    with pytest.raises(GatewayDispatchRefusal):
        dispatch(owned, ctx=context(worker_id=SECRET), event="dispatch-audit-1")
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned, event="dispatch-audit-1")  # the event id is already taken
    assert caught.value.reason == REFUSE_AUDIT_UNAVAILABLE
    assert allowed_count(owned) == 0
    assert settlements(owned) == []


def test_a_change_between_resolve_and_issue_issues_nothing(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve(owned)
    real = ProductionPermissionResolver.resolve
    calls: list[int] = []

    def drift(
        self: ProductionPermissionResolver,
        ctx: DispatchContext,
        inv: AuthorizedInvocation,
    ) -> Any:
        calls.append(1)
        permission = real(self, ctx, inv)
        if len(calls) == 2:  # the re-proof inside the issue transaction
            return replace(permission, permission_revision="perm-changed")
        return permission

    monkeypatch.setattr(ProductionPermissionResolver, "resolve", drift)
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned)
    assert (caught.value.reason, len(calls)) == (REFUSE_AUDIT_UNAVAILABLE, 2)
    assert audit_rows(owned) == []
    assert settlements(owned) == []


def test_a_caller_transaction_is_refused_rather_than_joined(owned: m1.Owned) -> None:
    approve(owned)
    owned.connection.execute("BEGIN")
    try:
        with pytest.raises(GatewayDispatchRefusal) as caught:
            dispatch(owned)
        assert caught.value.reason == REFUSE_AUDIT_UNAVAILABLE
    finally:
        owned.connection.execute("ROLLBACK")
    assert allowed_count(owned) == 0
    assert settlements(owned) == []


# --- one dispatch only -----------------------------------------------------------------


def test_a_repeat_or_restart_yields_no_second_audit_issue_or_permit(
    owned: m1.Owned,
) -> None:
    approve(owned)
    first = dispatch(owned)
    for attempt in (2, 3):  # a retry, and a restart's fresh composition
        with pytest.raises(GatewayDispatchRefusal) as caught:
            dispatch(
                owned,
                event=f"dispatch-audit-{attempt}",
                settlement=f"dispatch-issue-{attempt}",
            )
        assert caught.value.reason == REFUSE_PERMISSION_UNAVAILABLE
    assert allowed_count(owned) == 1
    assert settlements(owned) == [("dispatch-issue-1", "unknown")]
    assert first.decision_id == "broker-0001"
    assert first.permission_revision.startswith("perm-")
    # The refusals are rows of their own, never allows.
    assert [(r[0], r[1]) for r in audit_rows(owned)] == [
        ("dispatch-audit-1", 1),
        ("dispatch-audit-2", 0),
        ("dispatch-audit-3", 0),
    ]


# --- the issue door: an approved action is issued only behind its allowed audit -------


ISSUE_RULE = "issued only after its allowed dispatch audit"


def public_issue(holder: m1.Owned, n: int = 1) -> None:
    issue_effect(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        effect_intent_id=a.iid(n),
        effect_settlement_id=f"direct-issue-{n}",
        issued_at_us=a.BASE_US + 10_000,
        audit_ref=AUDIT_REF,
    )


def raw_unknown(holder: m1.Owned, n: int = 1) -> None:
    with a.guarded(holder):
        a.l2a.insert(
            holder,
            a.m90.m23.SETTLEMENTS,
            {
                "workspace_id": a.WORKSPACE_ID,
                "effect_settlement_id": f"raw-issue-{n}",
                "run_id": a.RUN_ID,
                "effect_intent_id": a.iid(n),
                "outcome": "unknown",
                "effect_receipt_id": None,
                "settled_at_us": a.BASE_US + 10_000,
                "reason": "effect.issued",
                "audit_ref": AUDIT_REF,
            },
        )


def test_the_public_issue_path_cannot_issue_an_approved_action_without_an_audit(
    owned: m1.Owned,
) -> None:
    approve(owned)
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE):
        public_issue(owned)
    assert settlements(owned) == []
    assert not owned.connection.in_transaction
    # The governed composition is the way in, and it still works afterwards.
    assert dispatch(owned).decision_id == "broker-0001"
    assert settlements(owned) == [("dispatch-issue-1", "unknown")]


def test_raw_guarded_settlement_sql_cannot_bypass_the_audit_rule(
    owned: m1.Owned,
) -> None:
    approve(owned)
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE):
        raw_unknown(owned)
    # A refusal row is not an allow: it does not open the door either.
    with pytest.raises(GatewayDispatchRefusal):
        dispatch(owned, ctx=context(worker_id=SECRET))
    assert [row[1] for row in audit_rows(owned)] == [0]
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE):
        raw_unknown(owned)
    assert settlements(owned) == []
    # An allowed row for the exact action does, in the same order the sink uses.
    raw_insert(owned)
    raw_unknown(owned)
    assert settlements(owned) == [("raw-issue-1", "unknown")]


def test_an_allowed_audit_for_another_action_does_not_open_this_ones_door(
    owned: m1.Owned,
) -> None:
    a.declare(owned, 2, a.OTHER_TARGET)
    a.ask(owned, 2, target_key=a.OTHER_TARGET)
    approve(owned)
    approve(owned, 2)
    raw_insert(owned, audit_event_id="raw-2")  # approval 1's allow
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE):
        raw_unknown(owned, 2)
    assert settlements(owned) == []


def test_a_non_action_effect_intent_keeps_the_direct_issue_path(
    owned: m1.Owned,
) -> None:
    a.declare(owned, 2)  # declared, never bound to an approval
    public_issue(owned, 2)
    assert settlements(owned) == [("direct-issue-2", "unknown")]
    assert allowed_count(owned) == 0


def test_the_governed_composition_writes_one_allow_and_one_unknown_and_one_permit(
    owned: m1.Owned,
) -> None:
    approve(owned)
    permit = dispatch(owned)
    assert isinstance(permit, DispatchPermit)
    assert [(r[0], r[1]) for r in audit_rows(owned)] == [("dispatch-audit-1", 1)]
    assert settlements(owned) == [("dispatch-issue-1", "unknown")]


def test_an_unsettled_stop_request_refuses_and_issues_nothing(
    owned: m1.Owned,
) -> None:
    approve(owned)
    with runtime_stop_writer(
        owned.connection,
        owned.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        writer.record_stop_intent(
            RunStopRequest(
                stop_request_id="stop-0001",
                run_id=a.RUN_ID,
                requested_at_us=a.BASE_US + 500,
                requested_by="core-operator",
                reason="operator.cancelled",
                audit_ref=AUDIT_REF,
            )
        )
    resolver = ProductionPermissionResolver(
        owned.connection, workspace_id=a.WORKSPACE_ID, binding=BINDING, now=at(10)
    )
    with pytest.raises(StorageError, match="unsettled stop request"):
        resolver.resolve(context(), invocation())
    refused(owned, REFUSE_PERMISSION_UNAVAILABLE)


# --- refusal rows ----------------------------------------------------------------------


def test_a_refusal_is_a_bounded_secret_free_row_of_its_own(owned: m1.Owned) -> None:
    approve(owned)
    with pytest.raises(GatewayDispatchRefusal) as caught:
        dispatch(owned, ctx=context(worker_id=SECRET))
    assert caught.value.reason == REFUSE_MALFORMED_CONTEXT
    rows = owned.connection.execute(f"SELECT * FROM {AUDIT}").fetchall()
    assert len(rows) == 1
    assert SECRET not in repr(rows)
    columns = [c[1] for c in owned.connection.execute(f"PRAGMA table_info({AUDIT})")]
    row = dict(zip(columns, rows[0], strict=True))
    assert (row["allowed"], row["reason"], row["worker_id"]) == (
        0,
        REFUSE_MALFORMED_CONTEXT,
        None,
    )
    assert settlements(owned) == []


def test_the_audit_names_no_request_body_or_credential_column(owned: m1.Owned) -> None:
    columns = {c[1] for c in owned.connection.execute(f"PRAGMA table_info({AUDIT})")}
    assert not {c for c in columns if "body" in c or "secret" in c or "credential" in c}


def test_a_dispatch_binding_must_be_canonical_and_authenticated() -> None:
    for overrides in (
        {"transport_kind": "unauthenticated"},
        {"destination_origin": "https://api.example.com/path"},
        {"worker_id": SECRET},
        {"destination_id": "line\nbreak"},
    ):
        with pytest.raises(ValueError, match="dispatch binding"):
            replace(BINDING, **overrides)


def test_the_storage_error_type_is_what_a_resolver_failure_raises(
    owned: m1.Owned,
) -> None:
    resolver = ProductionPermissionResolver(
        owned.connection, workspace_id=a.WORKSPACE_ID, binding=BINDING, now=at(10)
    )
    with pytest.raises(StorageError):
        resolver.resolve(context(), invocation())  # approval 1 is pending
