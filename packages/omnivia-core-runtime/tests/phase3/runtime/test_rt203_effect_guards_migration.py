"""Governed actions slice 2b: migration 0090's effect guards and the Attempt latch table.

The guards slice 2a's writer enforces, now held by the schema for every writer: a
receipt needs an issued intent, an intent retains one receipt, `not_committed` is never
written over a receipt, and an intent has one settlement chain. Each is shown refusing
the raw row it exists to refuse, and the writer's legal sequences -- plus 0024's own
PARTIAL-then-answer history -- are shown still admitted. The latch table is fenced and
append-only. A populated 0088 workspace, legacy rows the guards would now refuse
included, reaches 0090 with every prior fact intact and nothing re-judged.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_text_transport_migration as t34
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_ledger_writer as l2a
import test_rt203_effect_reconciliation_migration as m24
import test_rt203_effect_transaction_migration as m23
from omnivia_core_runtime.service.effect_reconciliation import read_action_effect_state
from omnivia_core_runtime.service.material_dispatch_safety import (
    EFFECT_ISSUED_UNKNOWN,
    EFFECT_SETTLED_APPLIED,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    foreign_key_check,
    integrity_check,
    open_database,
)
from omnivia_core_runtime.storage.inventory import capture_inventory
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    EFFECT_HEAD_SETTLED,
    EffectHead,
)

MIGRATION_VERSION = 90
MIGRATION_NAME = "0090_runtime_effect_guards_and_attempt_latches.sql"
#: The last migration before the guards existed.
PRE_GUARD_VERSION = 89
WORKSPACE_ID = m18.WORKSPACE_ID
BASE_US = m18.BASE_US
MS = l2a.MS
LATCHES = "omnivia_runtime_attempt_latches"
EFFECT_GUARDS = {
    "omnivia_guard_runtime_effect_receipts_issued_once",
    "omnivia_guard_runtime_effect_settlements_one_chain",
    "omnivia_guard_runtime_effect_reconciliations_one_chain",
}
LATCH_GUARDS = {
    f"omnivia_guard_runtime_attempt_latches_{statement}"
    for statement in ("insert", "update", "delete")
}

iid = l2a.iid
guarded = m23.guarded
insert = m23._insert


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def raw_receipt(holder: m1.Owned, n: int, receipt_id: str) -> None:
    with guarded(holder):
        insert(
            holder,
            m23.RECEIPTS,
            m23.receipt_row(
                effect_receipt_id=receipt_id,
                effect_intent_id=iid(n),
                observed_at_us=BASE_US + 3 * MS,
            ),
        )


def raw_settlement(
    holder: m1.Owned, n: int, settlement_id: str, outcome: str, at_ms: int = 5
) -> None:
    with guarded(holder):
        insert(
            holder,
            m23.SETTLEMENTS,
            m23.settlement_row(
                effect_settlement_id=settlement_id,
                effect_intent_id=iid(n),
                outcome=outcome,
                effect_receipt_id=None,
                reason="still_unreachable",
                settled_at_us=BASE_US + at_ms * MS,
            ),
        )


def raw_link(
    holder: m1.Owned,
    n: int,
    source: str,
    result: str,
    outcome: str,
    at_ms: int = 5,
) -> None:
    with guarded(holder):
        insert(
            holder,
            m24.RECONCILIATIONS,
            m24.reconciliation_row(
                effect_reconciliation_id=f"link-{source}-{result}",
                effect_intent_id=iid(n),
                source_effect_settlement_id=source,
                resulting_effect_settlement_id=result,
                outcome=outcome,
                reconciled_at_us=BASE_US + at_ms * MS,
            ),
        )


def trigger_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        )
    }


# --- the migration ---------------------------------------------------------------------


def test_0090_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == MIGRATION_VERSION]
    assert [m.name for m in found] == [MIGRATION_NAME]
    assert applied_migrations(owned.connection)[MIGRATION_VERSION] == found[0].checksum
    assert EFFECT_GUARDS | LATCH_GUARDS <= trigger_names(owned.connection)
    assert integrity_check(owned.connection) == []
    assert foreign_key_check(owned.connection) == []


# --- the guards refuse what they exist to refuse ---------------------------------------


def test_a_receipt_requires_an_issued_intent(owned: m1.Owned) -> None:
    l2a.seed(owned)
    l2a.declare(owned, 1)
    l2a.declare(owned, 2)
    l2a.decline(owned, 2)

    for n in (1, 2):  # predeclared, and settled as never issued
        with pytest.raises(sqlite3.IntegrityError, match="requires an issued intent"):
            raw_receipt(owned, n, f"receipt-{n}")
        assert l2a.count(owned.connection, m23.RECEIPTS, n) == 0


def test_an_intent_retains_one_receipt(owned: m1.Owned) -> None:
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.issue(owned)
    l2a.retain(owned)

    with pytest.raises(sqlite3.IntegrityError, match="retains one receipt"):
        raw_receipt(owned, 1, "effect-receipt-0001-second")
    assert l2a.count(owned.connection, m23.RECEIPTS) == 1


def test_not_committed_is_never_written_over_a_retained_receipt(owned: m1.Owned) -> None:
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.issue(owned)
    l2a.retain(owned)

    with pytest.raises(sqlite3.IntegrityError, match="over a retained receipt"):
        raw_settlement(owned, 1, "absent-0001", "not_committed")
    assert l2a.settlements(owned.connection) == [("issue-0001", "unknown")]


def test_a_second_issue_after_not_committed_is_refused(owned: m1.Owned) -> None:
    """N1: the unlinked `unknown` that would read as branched for good."""
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.decline(owned)

    with pytest.raises(sqlite3.IntegrityError, match="one settlement chain"):
        raw_settlement(owned, 1, "issue-0001-again", "unknown")
    assert l2a.settlements(owned.connection) == [("decline-0001", "not_committed")]


def test_no_settlement_follows_a_committed_answer(owned: m1.Owned) -> None:
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.issue(owned)
    l2a.retain(owned)
    l2a.link(owned)

    with pytest.raises(sqlite3.IntegrityError, match="one settlement chain"):
        raw_settlement(owned, 1, "issue-0001-again", "unknown")
    assert l2a.head(owned.connection) == EffectHead(
        iid(1), EFFECT_HEAD_SETTLED, "commit-0001", "committed"
    )


def test_a_superseded_settlement_is_never_superseded_again(owned: m1.Owned) -> None:
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.issue(owned)  # issue-0001, unknown
    raw_settlement(owned, 1, "partial-0001", "unknown")
    raw_link(owned, 1, "issue-0001", "partial-0001", "PARTIAL")
    raw_settlement(owned, 1, "absent-0001", "not_committed", at_ms=6)

    # A second link out of `issue-0001` would put two arms on one chain.
    with pytest.raises(sqlite3.IntegrityError, match="superseded at most once"):
        raw_link(owned, 1, "issue-0001", "absent-0001", "NOT_APPLIED", at_ms=6)
    # The chain's own end is the one place a link may go.
    raw_link(owned, 1, "partial-0001", "absent-0001", "NOT_APPLIED", at_ms=6)
    assert l2a.head(owned.connection) == EffectHead(
        iid(1), EFFECT_HEAD_SETTLED, "absent-0001", "not_committed"
    )


def test_a_branch_left_unlinked_is_frozen_never_resolved(owned: m1.Owned) -> None:
    """What a trigger cannot see: a later settlement committed without its link.

    The branch it leaves is read as branched, and every later settlement for that
    intent is refused, so no side is ever chosen.
    """
    l2a.seed(owned)
    l2a.declare(owned)
    l2a.issue(owned)
    raw_settlement(owned, 1, "stray-0001", "unknown")
    assert l2a.head(owned.connection).resolution == EFFECT_HEAD_BRANCHED

    for outcome in ("unknown", "not_committed"):
        with pytest.raises(sqlite3.IntegrityError, match="one settlement chain"):
            raw_settlement(owned, 1, f"third-{outcome}", outcome, at_ms=6)
    assert l2a.head(owned.connection).resolution == EFFECT_HEAD_BRANCHED
    assert l2a.obligations(owned.connection) != ()


# --- and admit what is legal -----------------------------------------------------------


def test_the_writers_legal_sequences_and_0024_history_are_admitted(
    owned: m1.Owned,
) -> None:
    l2a.seed(owned)
    for n in (1, 2, 3, 4):
        if n == 3:
            l2a.declare_local(owned, n)
        else:
            l2a.declare(owned, n)
    l2a.approve_local(owned, 3)
    l2a.issue(owned, 1)
    l2a.retain(owned, 1)
    l2a.link(owned, 1)
    l2a.decline(owned, 2)
    l2a.local(owned, 3)
    # 0024's history: a still-unknown answer superseded again by a later one.
    l2a.issue(owned, 4)
    raw_settlement(owned, 4, "partial-0004", "unknown")
    raw_link(owned, 4, "issue-0004", "partial-0004", "PARTIAL")
    raw_settlement(owned, 4, "absent-0004", "not_committed", at_ms=6)
    raw_link(owned, 4, "partial-0004", "absent-0004", "NOT_APPLIED", at_ms=6)

    assert {n: l2a.head(owned.connection, n) for n in (1, 2, 3, 4)} == {
        1: EffectHead(iid(1), EFFECT_HEAD_SETTLED, "commit-0001", "committed"),
        2: EffectHead(iid(2), EFFECT_HEAD_SETTLED, "decline-0002", "not_committed"),
        3: EffectHead(iid(3), EFFECT_HEAD_SETTLED, "commit-0003", "committed"),
        4: EffectHead(iid(4), EFFECT_HEAD_SETTLED, "absent-0004", "not_committed"),
    }
    assert l2a.obligations(owned.connection) == ()


# --- the latch table -------------------------------------------------------------------


def latch_row(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "workspace_id": WORKSPACE_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "stop_reason": "dispatch_uncertain",
        "reconciliation_required": 1,
        "effect_intent_id": None,
        "latched_at_us": BASE_US + 5 * MS,
    }
    values.update(overrides)
    return values


def test_a_latch_is_written_by_the_fenced_owner_and_never_cleared(
    owned: m1.Owned,
) -> None:
    l2a.seed(owned)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized|unguarded INSERT"):
        insert(owned, LATCHES, latch_row())

    with guarded(owned):
        insert(owned, LATCHES, latch_row())
    for statement in (
        f"UPDATE {LATCHES} SET reconciliation_required = 0",
        f"DELETE FROM {LATCHES}",
    ):
        with guarded(owned), pytest.raises(sqlite3.IntegrityError, match="append-only"):
            owned.connection.execute(statement)
    assert owned.connection.execute(
        f"SELECT attempt_id, stop_reason, reconciliation_required FROM {LATCHES}"
    ).fetchall() == [(m18.ATTEMPT_ID, "dispatch_uncertain", 1)]


@pytest.mark.parametrize(
    "overrides",
    [
        {"attempt_id": "attempt-not-there"},
        {"effect_intent_id": "effect-intent-not-there"},
        {"stop_reason": "Bearer sk-live-0123"},
        {"reconciliation_required": 2},
    ],
    ids=["unknown attempt", "unknown intent", "free text reason", "not a flag"],
)
def test_a_latch_names_a_real_attempt_and_holds_only_bounded_facts(
    owned: m1.Owned, overrides: dict[str, object]
) -> None:
    l2a.seed(owned)
    with guarded(owned), pytest.raises(sqlite3.IntegrityError):
        insert(owned, LATCHES, latch_row(**overrides))


# --- the upgrade -----------------------------------------------------------------------


def test_a_populated_0088_workspace_reaches_0090_with_every_prior_fact_intact(
    tmp_path: Path,
) -> None:
    """Rows written before the guards are kept and read as they were, not re-judged.

    1 is committed the writer's way; 2 carries a receipt with no issue record, and 3 a
    stray second `unknown` -- two rows 0090 now refuses, written while nothing did.
    """
    path = tmp_path / "at-0088.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(PRE_GUARD_VERSION):
        m1.bootstrap_and_migrate(path)
        holder = m1.take_ownership(path)
        try:
            l2a.seed(holder)
            for n in (1, 2, 3):
                l2a.declare(holder, n)
            l2a.issue(holder, 1)
            l2a.retain(holder, 1)
            l2a.link(holder, 1)
            raw_receipt(holder, 2, "legacy-receipt-0002")
            l2a.issue(holder, 3)
            raw_settlement(holder, 3, "stray-0003", "unknown")
            raw_settlement(holder, 3, "stray-0003-b", "unknown")
            before = capture_inventory(holder.connection)
            triggers_before = trigger_names(holder.connection)
        finally:
            holder.connection.close()

    # The catalogue stops at 0090 so this upgrade proves 0090 alone; later
    # migrations (0091 trigger schedules, 0092 action approvals) add tables of their own.
    with m1.migration_catalogue_through(MIGRATION_VERSION):
        applied = [m.version for m in t34.apply_remaining_migrations(path)]
    assert applied == [MIGRATION_VERSION]

    with closing(open_database(path, OpenMode.EPHEMERAL)) as upgraded:
        after = capture_inventory(upgraded)
        ledger = {"omnivia_migration_attempts", "omnivia_schema_migrations"}
        for entry in before.tables:
            if entry.name not in ledger:
                assert after.table(entry.name) == entry, entry.name
        assert set(after.table_names) - set(before.table_names) == {LATCHES}
        assert trigger_names(upgraded) - triggers_before == EFFECT_GUARDS | LATCH_GUARDS
        assert integrity_check(upgraded) == []
        assert foreign_key_check(upgraded) == []

    holder = m1.take_ownership(path)
    try:

        def state(n: int) -> str | None:
            return read_action_effect_state(
                holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(n)
            )

        assert [state(n) for n in (1, 2, 3)] == [
            EFFECT_SETTLED_APPLIED,
            EFFECT_ISSUED_UNKNOWN,
            "branched",
        ]
        # The guards hold for every row written from here on.
        with pytest.raises(sqlite3.IntegrityError, match="requires an issued intent"):
            raw_receipt(holder, 2, "legacy-receipt-0002-second")
        # And a link may not paper over the legacy branch by choosing one stray.
        with pytest.raises(sqlite3.IntegrityError, match="one settlement chain"):
            raw_link(holder, 3, "issue-0003", "stray-0003", "PARTIAL")
    finally:
        holder.connection.close()
