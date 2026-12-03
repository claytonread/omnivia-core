"""Governed actions slice 5: durable lifecycle race ordering."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import test_application_audit_idempotency_migration as m1
import test_governed_action_approval as a
import test_rt102_agent_runtime_migration as m18
from omnivia_core_runtime.service.action_lifecycle import (
    ActionLifecycleCommand,
    ActionLifecycleService,
)
from omnivia_core_runtime.storage.agent_runtime import issue_effect, read_approval
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_head

TABLE = "omnivia_runtime_action_lifecycle"
MS = 1_000


@pytest.fixture
def action(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    a.l2a.seed(holder)
    a.declare(holder, 1)
    a.ask(holder)
    yield holder
    holder.connection.close()


def service(holder: m1.Owned) -> ActionLifecycleService:
    return ActionLifecycleService(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
    )


def command(kind: str = "cancelled", **overrides: object) -> ActionLifecycleCommand:
    values: dict[str, object] = {
        "lifecycle_event_id": f"lifecycle-{kind}",
        "approval_id": "apr-0001",
        "effect_intent_id": a.iid(1),
        "request_digest": a.DIGEST,
        "target_key": a.TARGET,
        "lifecycle_kind": kind,
        "actor_reference": "native-broker:owner",
        "recorded_at_us": a.BASE_US + 3 * MS,
        "audit_reference": m18.audit_ref_for(m18.JOB_ID),
    }
    values.update(overrides)
    return ActionLifecycleCommand(**values)  # type: ignore[arg-type]


def approve(holder: m1.Owned) -> None:
    a.broker_decides(holder, a.broker_decision())


def issue(holder: m1.Owned) -> None:
    issue_effect(
        holder.connection,
        holder.identity,
        workspace_id=a.WORKSPACE_ID,
        fencing_generation=holder.generation,
        effect_intent_id=a.iid(1),
        effect_settlement_id="issue-0001",
        issued_at_us=a.BASE_US + 2 * MS,
        audit_ref=m18.audit_ref_for(m18.JOB_ID),
    )


def rows(holder: m1.Owned) -> list[tuple[object, ...]]:
    return holder.connection.execute(
        f"SELECT lifecycle_event_id, lifecycle_kind, disposition FROM {TABLE}"
    ).fetchall()


def test_expiry_before_issue_is_atomic_durable_and_blocks_later_decision(
    action: m1.Owned,
) -> None:
    expired = command(
        "expired",
        recorded_at_us=a.BASE_US + 600_001 * MS,
    )
    with pytest.raises(StorageError, match="has not expired"):
        service(action).record(expired, core_now_us=a.BASE_US + 599_999 * MS)
    record = service(action).record(expired, core_now_us=a.BASE_US + 600_001 * MS)
    assert record.disposition == "prevented_before_issue"
    assert read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    ).outcome == "not_committed"
    restarted = service(action)
    assert restarted.read(approval_id="apr-0001") == record
    with pytest.raises((StorageError, sqlite3.IntegrityError)):
        approve(action)
    assert read_approval(
        action.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
    ).decision is None  # type: ignore[union-attr]


@pytest.mark.parametrize("kind", ["revoked", "cancelled"])
def test_lifecycle_before_issue_wins_and_issue_cannot_append_unknown(
    action: m1.Owned, kind: str
) -> None:
    approve(action)
    record = service(action).record(command(kind), core_now_us=a.BASE_US + 3 * MS)
    assert record.disposition == "prevented_before_issue"
    with pytest.raises((StorageError, sqlite3.IntegrityError)):
        issue(action)
    head = read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    )
    assert (head.outcome, len(rows(action))) == ("not_committed", 1)


def test_issue_before_cancellation_retains_unknown_and_receipt_can_settle(
    action: m1.Owned,
) -> None:
    approve(action)
    a.allow_dispatch(action)
    issue(action)
    record = service(action).record(command(), core_now_us=a.BASE_US + 3 * MS)
    assert record.disposition == "requested_after_issue"
    assert read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    ).outcome == "unknown"
    a.l2a.retain(action)
    a.l2a.link(action)
    assert read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    ).outcome == "committed"
    with pytest.raises(StorageError):
        issue(action)


def test_late_lifecycle_keeps_denial_terminal_unchanged(action: m1.Owned) -> None:
    a.broker_decides(action, a.broker_decision(decision="rejected"))
    before = read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    )
    record = service(action).record(command("revoked"), core_now_us=a.BASE_US + 3 * MS)
    after = read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    )
    assert record.disposition == "terminal_unchanged"
    assert after == before and after.outcome == "not_committed"


def test_replay_converges_and_conflicting_replay_fails_closed(action: m1.Owned) -> None:
    approve(action)
    lifecycle = command("revoked")
    first = service(action).record(lifecycle, core_now_us=a.BASE_US + 3 * MS)
    assert service(action).record(lifecycle, core_now_us=a.BASE_US + 4 * MS) == first
    with pytest.raises(StorageError, match="different immutable identity"):
        service(action).record(
            replace(lifecycle, lifecycle_kind="cancelled"),
            core_now_us=a.BASE_US + 4 * MS,
        )
    assert len(rows(action)) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"approval_id": "apr-other"},
        {"effect_intent_id": "intent-other"},
        {"request_digest": "sha256:" + "f" * 64},
        {"target_key": "memory-store:other"},
    ],
)
def test_foreign_action_identity_cannot_inhibit_this_action(
    action: m1.Owned, overrides: dict[str, object]
) -> None:
    approve(action)
    with pytest.raises(StorageError):
        service(action).record(command("revoked", **overrides), core_now_us=a.BASE_US + 3 * MS)
    assert rows(action) == []
    a.allow_dispatch(action)
    issue(action)
    assert read_effect_head(
        action.connection, workspace_id=a.WORKSPACE_ID, effect_intent_id=a.iid(1)
    ).outcome == "unknown"


def test_denial_and_not_committed_roll_back_together(action: m1.Owned) -> None:
    a.register_challenge(action)  # 0100 admits a challenge only before any settlement
    with a.l2a.writer(action) as writer:
        writer.settle_effect_not_issued(
            effect_intent_id=a.iid(1),
            effect_settlement_id="prior-terminal",
            settled_at_us=a.BASE_US + MS,
            reason="test.prior",
            audit_ref=m18.audit_ref_for(m18.JOB_ID),
        )
    with pytest.raises(StorageError, match="already carries a settlement"):
        a.broker_decides(action, a.broker_decision(decision="rejected"))
    stored = read_approval(
        action.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
    )
    assert stored is not None and stored.decision is None
    assert action.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_approval_broker_decisions"
    ).fetchone()[0] == 0


@pytest.mark.parametrize("verb", ["UPDATE", "DELETE"])
def test_lifecycle_rows_are_append_only(action: m1.Owned, verb: str) -> None:
    approve(action)
    service(action).record(command(), core_now_us=a.BASE_US + 3 * MS)
    statement = (
        f"UPDATE {TABLE} SET actor_reference = actor_reference"
        if verb == "UPDATE"
        else f"DELETE FROM {TABLE}"
    )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), a.guarded(action):
        action.connection.execute(statement)
    assert len(rows(action)) == 1
