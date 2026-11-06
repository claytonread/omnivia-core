"""Governed actions slice 2b: `MaterialDispatchCoordinator` over the real action store.

T-0688's rules (`test_t0688_material_dispatch_safety.py`, against its in-memory fake)
re-run here against :class:`ActionEffectStore` -- 0023/0024 plus 0090's latch -- in a
real migrated workspace, with the same journal and world fakes. What this adds for
actions: every ledger state maps the action way (every `not_committed` head is the
terminal `settled_not_applied`, never `proved_not_applied`); the issue record is on
disk before the effect can leave; the latch survives a restart; and the C05 stop gate
is always wired, with the ledger refusing the issue under a stop even without it.

`test_proved_not_applied_frees_a_new_attempt_but_not_the_uncertain_one` is not
applicable to actions (packet §1a, N1); its replacement here shows the transition is
refused and frees nothing.
"""

from __future__ import annotations

import inspect
import itertools
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_c05_stop_intent_dispatch_gate as c05g
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_guards_migration as m90
import test_rt203_effect_ledger_writer as l2a
import test_rt203_effect_transaction_migration as m23
import test_t0688_material_dispatch_safety as t0688
from omnivia_core_runtime.service.effect_reconciliation import (
    ActionEffectStore,
    action_dispatch_coordinator,
)
from omnivia_core_runtime.service.material_dispatch_safety import (
    COMMIT_COMMITTED,
    COMMIT_FAILED,
    COMMIT_UNCERTAIN,
    COMPUTATION_PURE,
    EFFECT_BRANCHED,
    EFFECT_ISSUED_UNKNOWN,
    EFFECT_PREDECLARED,
    EFFECT_PROVED_NOT_APPLIED,
    EFFECT_SETTLED_APPLIED,
    EFFECT_SETTLED_NOT_APPLIED,
    JOURNAL_PHASE_INTENT,
    JOURNAL_PHASE_RECEIPT,
    STOP_ATTEMPT_LATCHED,
    STOP_COMMIT_RETRIES_EXHAUSTED,
    STOP_COMMIT_UNCERTAIN,
    STOP_DISPATCH_UNCERTAIN,
    STOP_EFFECT_NOT_DECLARED,
    STOP_EFFECT_NOT_DISPATCHABLE,
    STOP_EFFECT_NOT_RECONCILABLE,
    STOP_EFFECT_STATE_RACED,
    STOP_RUN_STOP_REQUESTED,
    STOP_STALE_FENCE,
    AttemptLatch,
    DispatchOutcome,
    MaterialDispatchCoordinator,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    open_database,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_stop import StopObligation

WORKSPACE_ID = m18.WORKSPACE_ID
ATTEMPT = m18.ATTEMPT_ID
OTHER_ATTEMPT = "attempt-0002"
BASE_US = m18.BASE_US
MS = l2a.MS
LATCHES = m90.LATCHES

iid = l2a.iid
FakeJournal = t0688.FakeJournal
FakeWorld = t0688.FakeWorld


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


class LedgerJournal:
    """T-0688's scripted journal, whose committed receipt phase retains the receipt.

    For an action the intent phase has nothing left to record -- the intent is the
    predeclaration and the issue is the store's compare-and-set -- and the receipt phase
    is where the observation lands in the ledger.
    """

    def __init__(self, holder: m1.Owned, **phases: object) -> None:
        self.holder = holder
        self.fake = FakeJournal(**phases)

    def __call__(self, effect_id: str, phase: str) -> str:
        outcome = self.fake(effect_id, phase)
        if phase == JOURNAL_PHASE_RECEIPT and outcome == COMMIT_COMMITTED:
            l2a.retain(self.holder, int(effect_id.rsplit("-", 1)[1]))
        return outcome


def store(
    holder: m1.Owned, attempt_id: str = ATTEMPT, *, from_ms: int = 2
) -> ActionEffectStore:
    ticks = itertools.count(BASE_US + from_ms * MS, MS)
    return ActionEffectStore(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        attempt_id=attempt_id,
        audit_ref=l2a.AUDIT_REF,
        clock_us=lambda: next(ticks),
    )


def coordinator(
    holder: m1.Owned,
    ledger: ActionEffectStore,
    journal: Callable[[str, str], str] | None = None,
    world: Callable[[str], None] | None = None,
    *,
    fence: int | None = None,
    commit_retry_limit: int = 2,
) -> MaterialDispatchCoordinator:
    return action_dispatch_coordinator(
        ledger,
        journal or LedgerJournal(holder),
        world or FakeWorld(),
        fence=holder.generation if fence is None else fence,
        commit_retry_limit=commit_retry_limit,
    )


def seeded(holder: m1.Owned, *intents: int) -> ActionEffectStore:
    l2a.seed(holder)
    for n in intents:
        l2a.declare(holder, n)
    return store(holder)


def add_successor_attempt(holder: m1.Owned) -> None:
    """Close the first Attempt as uncertain and open a second one on the same step."""
    with l2a.guarded(holder):
        m18.insert_attempt_outcome(
            holder, status="uncertain", finished_at_us=BASE_US + 5 * MS
        )
        m18.insert_attempt(
            holder,
            attempt_id=OTHER_ATTEMPT,
            attempt_number=2,
            started_at_us=BASE_US + 5 * MS,
        )


def state(ledger: ActionEffectStore, n: int = 1) -> str | None:
    return ledger.read_effect_state(iid(n))


def latch_rows(holder: m1.Owned) -> list[tuple[Any, ...]]:
    return holder.connection.execute(
        f"SELECT attempt_id, stop_reason, reconciliation_required, effect_intent_id "
        f"FROM {LATCHES}"
    ).fetchall()


# --- the state mapping -----------------------------------------------------------------


def test_every_ledger_state_reads_the_action_way_and_only_predeclared_dispatches(
    owned: m1.Owned,
) -> None:
    """1 declared; 2 issued; 3 committed; 4 declined; 5 issued then proven absent; 6 a
    branch. Each non-predeclared one is refused, and only 1 is ever dispatched."""
    ledger = seeded(owned, 1, 2, 3, 4, 5, 6)
    for n in (2, 3, 5, 6):
        l2a.issue(owned, n)
    l2a.retain(owned, 3)
    l2a.link(owned, 3)
    l2a.decline(owned, 4)
    m90.raw_settlement(owned, 5, "absent-0005", "not_committed")
    m90.raw_link(owned, 5, "issue-0005", "absent-0005", "NOT_APPLIED")
    m90.raw_settlement(owned, 6, "stray-0006", "unknown")

    assert {n: state(ledger, n) for n in (1, 2, 3, 4, 5, 6, 99)} == {
        1: EFFECT_PREDECLARED,
        2: EFFECT_ISSUED_UNKNOWN,
        3: EFFECT_SETTLED_APPLIED,
        4: EFFECT_SETTLED_NOT_APPLIED,
        5: EFFECT_SETTLED_NOT_APPLIED,
        6: EFFECT_BRANCHED,
        99: None,
    }

    world = FakeWorld()
    action = coordinator(owned, ledger, world=world)
    refused = {
        n: action.dispatch_material(iid(n)) for n in (2, 3, 4, 5, 6, 99)
    }
    assert {n: (o.stop_reason, o.reconciliation_required) for n, o in refused.items()} == {
        2: (STOP_EFFECT_NOT_DISPATCHABLE, True),
        3: (STOP_EFFECT_NOT_DISPATCHABLE, False),
        4: (STOP_EFFECT_NOT_DISPATCHABLE, False),
        5: (STOP_EFFECT_NOT_DISPATCHABLE, False),
        6: (STOP_EFFECT_NOT_DISPATCHABLE, True),
        99: (STOP_EFFECT_NOT_DECLARED, False),
    }
    assert world.issued == []
    assert action.read_latch() is None

    assert action.dispatch_material(iid(1)).dispatched is True
    assert world.issued == [iid(1)]


# --- 1. the settled path ---------------------------------------------------------------


def test_an_action_is_issued_on_disk_before_it_leaves_dispatched_once_and_settled(
    owned: m1.Owned, tmp_path: Path
) -> None:
    ledger = seeded(owned, 1)
    world = FakeWorld()
    on_disk: list[list[tuple[str, str]]] = []

    def dispatch(effect_id: str) -> None:
        # What a crash at the moment of dispatch would leave: the issue is committed.
        with closing(
            open_database(l2a.crash_image(owned, tmp_path), OpenMode.EPHEMERAL)
        ) as disk:
            on_disk.append(l2a.settlements(disk))
        world(effect_id)

    journal = LedgerJournal(owned)
    action = coordinator(owned, ledger, journal, dispatch)
    outcome = action.dispatch_material(iid(1))

    assert outcome == DispatchOutcome(iid(1), True, 2, False, None)
    assert [[o for _, o in rows] for rows in on_disk] == [["unknown"]]
    assert world.issued == [iid(1)]
    assert journal.fake.calls == [
        (iid(1), JOURNAL_PHASE_INTENT),
        (iid(1), JOURNAL_PHASE_RECEIPT),
    ]
    assert state(ledger) == EFFECT_SETTLED_APPLIED
    assert [o for _, o in l2a.settlements(owned.connection)] == ["unknown", "committed"]
    assert l2a.obligations(owned.connection) == ()
    assert action.read_latch() is None

    again = action.dispatch_material(iid(1))
    assert again.stop_reason == STOP_EFFECT_NOT_DISPATCHABLE
    assert world.issued == [iid(1)]


# --- 2/3. bounded failure, immediate uncertainty ---------------------------------------


def test_exhausted_failed_commits_latch_and_issue_nothing(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1, 2)
    world = FakeWorld()
    action = coordinator(
        owned, ledger, LedgerJournal(owned, intent=COMMIT_FAILED), world
    )

    outcome = action.dispatch_material(iid(1))

    assert outcome == DispatchOutcome(
        iid(1), False, 3, True, STOP_COMMIT_RETRIES_EXHAUSTED, latched=True
    )
    assert state(ledger) == EFFECT_PREDECLARED
    assert l2a.settlements(owned.connection) == []
    assert latch_rows(owned) == [(ATTEMPT, STOP_COMMIT_RETRIES_EXHAUSTED, 1, iid(1))]
    assert action.dispatch_material(iid(2)).stop_reason == STOP_ATTEMPT_LATCHED
    assert world.issued == []


def test_an_uncertain_commit_stops_at_once_and_is_never_retried(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    journal = LedgerJournal(owned, intent=COMMIT_UNCERTAIN)
    action = coordinator(owned, ledger, journal, commit_retry_limit=5)

    outcome = action.dispatch_material(iid(1))

    assert outcome.stop_reason == STOP_COMMIT_UNCERTAIN
    assert outcome.commit_attempts == 1
    assert journal.fake.count(JOURNAL_PHASE_INTENT) == 1
    assert outcome.latched is True
    assert state(ledger) == EFFECT_PREDECLARED


# --- 4/5. the poison case, and the restart ---------------------------------------------


def test_a_restart_is_not_an_amnesty(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    world = FakeWorld()
    first = coordinator(owned, ledger, LedgerJournal(owned, receipt=COMMIT_FAILED), world)

    outcome = first.dispatch_material(iid(1))
    assert (outcome.dispatched, outcome.stop_reason, outcome.latched) == (
        True,
        STOP_COMMIT_RETRIES_EXHAUSTED,
        True,
    )
    assert state(ledger) == EFFECT_ISSUED_UNKNOWN
    [(issue_id, _)] = l2a.settlements(owned.connection)

    # A new process: the old connection is gone, a new owner holds a new generation,
    # and a fresh coordinator is built over a fresh store.
    restarted = c05g._restart(owned)
    try:
        revived = coordinator(restarted, store(restarted), world=world)
        assert revived.read_latch() == AttemptLatch(
            ATTEMPT, STOP_COMMIT_RETRIES_EXHAUSTED, True, iid(1)
        )
        replayed = revived.dispatch_material(iid(1))
        assert replayed.stop_reason == STOP_ATTEMPT_LATCHED
        assert replayed.reconciliation_required is True
        assert world.issued == [iid(1)], "the effect must not be issued a second time"
        assert l2a.obligations(restarted.connection) == (
            StopObligation(iid(1), issue_id),
        )
    finally:
        restarted.connection.close()


def test_the_issue_record_outranks_a_journal_with_no_record(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    l2a.issue(owned)  # issued, and no coordinator latched for it
    journal = LedgerJournal(owned, intent=COMMIT_FAILED, receipt=COMMIT_FAILED)
    world = FakeWorld()

    outcome = coordinator(owned, ledger, journal, world).dispatch_material(iid(1))

    assert outcome == DispatchOutcome(
        iid(1), False, 0, True, STOP_EFFECT_NOT_DISPATCHABLE
    )
    assert journal.fake.calls == []
    assert world.issued == []


def test_a_dispatch_that_raises_is_uncertain_rather_than_not_sent(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    outcome = coordinator(owned, ledger, world=FakeWorld(raises=True)).dispatch_material(
        iid(1)
    )

    assert (outcome.dispatched, outcome.stop_reason, outcome.latched) == (
        True,
        STOP_DISPATCH_UNCERTAIN,
        True,
    )
    assert outcome.reconciliation_required is True
    assert state(ledger) == EFFECT_ISSUED_UNKNOWN
    assert l2a.count(owned.connection, m23.RECEIPTS) == 0


# --- 6/7. reconciliation ---------------------------------------------------------------


def test_reconciliation_commits_only_from_the_retained_receipt(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1, 2)
    for n in (1, 2):
        l2a.issue(owned, n)
    l2a.retain(owned, 1)
    journal, world = LedgerJournal(owned), FakeWorld()
    action = coordinator(owned, ledger, journal, world)

    assert action.reconcile(iid(1), EFFECT_SETTLED_APPLIED) == DispatchOutcome(
        iid(1), False, 0, False, None
    )
    assert state(ledger, 1) == EFFECT_SETTLED_APPLIED

    # No receipt, no `committed`: the head stays unknown and stays an obligation.
    unanswered = action.reconcile(iid(2), EFFECT_SETTLED_APPLIED)
    assert unanswered.stop_reason == STOP_EFFECT_NOT_RECONCILABLE
    assert state(ledger, 2) == EFFECT_ISSUED_UNKNOWN
    assert l2a.obligations(owned.connection) == (StopObligation(iid(2), "issue-0002"),)
    assert world.issued == []
    assert journal.fake.calls == []


def test_proved_not_applied_is_not_an_actions_and_frees_no_attempt(
    owned: m1.Owned,
) -> None:
    """T-0688's `proved_not_applied` re-dispatch case, not applicable to actions (N1).

    Under the fake, an absence proof frees a new Attempt to dispatch the same identity.
    An action is never re-issued under one intent, so the store refuses the transition
    outright, and no Attempt -- the uncertain one or a successor -- dispatches it again.
    """
    ledger = seeded(owned, 1)
    world = FakeWorld(raises=True)
    uncertain = coordinator(owned, ledger, world=world)
    assert uncertain.dispatch_material(iid(1)).stop_reason == STOP_DISPATCH_UNCERTAIN
    add_successor_attempt(owned)
    before = l2a.settlements(owned.connection)

    with pytest.raises(StorageError, match="never proved_not_applied"):
        uncertain.reconcile(iid(1), EFFECT_PROVED_NOT_APPLIED)
    assert l2a.settlements(owned.connection) == before
    assert state(ledger) == EFFECT_ISSUED_UNKNOWN

    successor_world = FakeWorld()
    successor = coordinator(owned, store(owned, OTHER_ATTEMPT), world=successor_world)
    assert successor.read_latch() is None
    assert successor.dispatch_material(iid(1)).stop_reason == STOP_EFFECT_NOT_DISPATCHABLE
    assert successor_world.issued == []
    assert world.issued == [iid(1)]


def test_reconciliation_never_rewrites_an_answer_or_skips_the_question(
    owned: m1.Owned,
) -> None:
    ledger = seeded(owned, 1, 2, 3)
    l2a.issue(owned, 1)
    l2a.retain(owned, 1)
    l2a.link(owned, 1)
    l2a.decline(owned, 3)
    action = coordinator(owned, ledger)

    for n, current in (
        (1, EFFECT_SETTLED_APPLIED),
        (2, EFFECT_PREDECLARED),
        (3, EFFECT_SETTLED_NOT_APPLIED),
    ):
        for resolved in (EFFECT_SETTLED_APPLIED, EFFECT_PROVED_NOT_APPLIED):
            outcome = action.reconcile(iid(n), resolved)
            assert outcome.stop_reason == STOP_EFFECT_NOT_RECONCILABLE, (n, resolved)
            assert state(ledger, n) == current


# --- 8. fencing ------------------------------------------------------------------------


def test_a_stale_fence_writes_nothing_and_recalls_nothing(owned: m1.Owned) -> None:
    seeded(owned, 1, 2)
    stale_fence = owned.generation
    restarted = c05g._restart(owned)
    try:
        current = store(restarted)

        # Dispatch at the stale fence: nothing issued.
        world = FakeWorld()
        newly = coordinator(
            restarted, current, world=world, fence=stale_fence
        ).dispatch_material(iid(2))
        assert (newly.dispatched, newly.stop_reason) == (False, STOP_STALE_FENCE)
        assert state(current, 2) == EFFECT_PREDECLARED

        # A stale fence refusing the latch keeps the refusal it carried.
        unrecorded = coordinator(
            restarted,
            current,
            LedgerJournal(restarted, intent=COMMIT_UNCERTAIN),
            fence=stale_fence,
        ).dispatch_material(iid(2))
        assert (unrecorded.stop_reason, unrecorded.latched) == (
            STOP_COMMIT_UNCERTAIN,
            False,
        )
        assert latch_rows(restarted) == []

        # Issued at the current fence, then reconciled at the stale one: refused, and
        # the issued effect stays issued.
        issued = coordinator(
            restarted, current, LedgerJournal(restarted, receipt=COMMIT_UNCERTAIN), world
        ).dispatch_material(iid(1))
        assert issued.dispatched is True
        stale = coordinator(restarted, current, world=world, fence=stale_fence)
        assert stale.reconcile(iid(1), EFFECT_SETTLED_APPLIED).stop_reason == (
            STOP_STALE_FENCE
        )
        assert state(current, 1) == EFFECT_ISSUED_UNKNOWN
        assert world.issued == [iid(1)], "fencing cannot recall an issued effect"
    finally:
        restarted.connection.close()


# --- two contenders on one generation --------------------------------------------------


def test_two_same_generation_contenders_issue_one_effect_once(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    world = FakeWorld()
    winner = coordinator(owned, ledger, world=world)

    def interleaved(effect_id: str, phase: str) -> str:
        # The winner claims the identity between the loser's read and its claim.
        if phase == JOURNAL_PHASE_INTENT and not world.issued:
            winner.dispatch_material(effect_id)
        return COMMIT_COMMITTED

    outcome = coordinator(owned, ledger, interleaved, world).dispatch_material(iid(1))

    assert outcome == DispatchOutcome(iid(1), False, 1, False, STOP_EFFECT_STATE_RACED)
    assert world.issued == [iid(1)]
    assert state(ledger) == EFFECT_SETTLED_APPLIED
    assert latch_rows(owned) == []


def test_an_answer_landing_under_a_live_dispatch_latches_not_overwrites(
    owned: m1.Owned,
) -> None:
    ledger = seeded(owned, 1)
    world = FakeWorld()

    def dispatch_then_answered_elsewhere(effect_id: str) -> None:
        world(effect_id)
        l2a.retain(owned, 1)
        l2a.link(owned, 1)

    outcome = coordinator(
        owned, ledger, FakeJournal(), dispatch_then_answered_elsewhere
    ).dispatch_material(iid(1))

    assert outcome == DispatchOutcome(
        iid(1), True, 2, True, STOP_EFFECT_STATE_RACED, latched=True
    )
    assert world.issued == [iid(1)]
    assert l2a.head(owned.connection).effect_settlement_id == "commit-0001"


# --- the stop gate ---------------------------------------------------------------------


def test_the_action_coordinator_always_carries_the_stop_gate(owned: m1.Owned) -> None:
    assert "stop_intent" not in inspect.signature(action_dispatch_coordinator).parameters
    ledger = seeded(owned, 1)
    journal, world = LedgerJournal(owned), FakeWorld()
    action = coordinator(owned, ledger, journal, world)
    assert action.stop_requested() is False

    l2a.request_stop(owned)

    assert action.stop_requested() is True
    outcome = action.dispatch_material(iid(1))
    assert outcome == DispatchOutcome(iid(1), False, 0, False, STOP_RUN_STOP_REQUESTED)
    assert journal.fake.calls == []
    assert world.issued == []
    assert state(ledger) == EFFECT_PREDECLARED
    assert action.read_latch() is None
    # A stop inhibits dispatch, not the reading that establishes what it waits on.
    assert action.authorize(COMPUTATION_PURE).allowed is True


def test_the_stop_gate_reads_a_stop_recorded_before_a_restart(owned: m1.Owned) -> None:
    seeded(owned, 1)
    l2a.request_stop(owned)

    restarted = c05g._restart(owned)
    try:
        world = FakeWorld()
        outcome = coordinator(restarted, store(restarted), world=world).dispatch_material(
            iid(1)
        )
        assert outcome.stop_reason == STOP_RUN_STOP_REQUESTED
        assert world.issued == []
    finally:
        restarted.connection.close()


def test_without_the_gate_the_ledger_still_issues_nothing_under_a_stop(
    owned: m1.Owned,
) -> None:
    """A coordinator built by hand, with no stop intent, still cannot issue an action."""
    ledger = seeded(owned, 1)
    l2a.request_stop(owned)
    world = FakeWorld()
    bare = MaterialDispatchCoordinator(
        ATTEMPT,
        ledger,
        LedgerJournal(owned),
        world,
        fence=owned.generation,
        commit_retry_limit=2,
    )

    outcome = bare.dispatch_material(iid(1))

    assert (outcome.dispatched, outcome.stop_reason) == (False, STOP_EFFECT_STATE_RACED)
    assert world.issued == []
    assert l2a.settlements(owned.connection) == []


def test_an_action_coordinator_is_built_only_for_a_real_attempt(owned: m1.Owned) -> None:
    ledger = seeded(owned)
    with pytest.raises(StorageError, match="not a runtime attempt"):
        coordinator(owned, store(owned, "attempt-not-there"))
    with l2a.guarded(owned):
        m18.insert_attempt_outcome(owned, status="cancelled", finished_at_us=BASE_US + MS)
    with pytest.raises(StorageError, match="is closed"):
        coordinator(owned, ledger)


def test_an_attempt_acts_only_on_the_intents_it_declared(owned: m1.Owned) -> None:
    """The refuter's case: attempt-0001's coordinator, built while it was open, is
    handed an intent attempt-0002 declared after 0001 closed. It issues nothing and
    latches neither Attempt; 0002's own coordinator is the one that dispatches it."""
    l2a.seed(owned)
    world = FakeWorld()
    first = coordinator(owned, store(owned, ATTEMPT, from_ms=6), world=world)
    add_successor_attempt(owned)
    l2a.declare(owned, 2, attempt_id=OTHER_ATTEMPT, declared_at=l2a.r203.at(5))

    with pytest.raises(StorageError, match="declared by attempt"):
        first.dispatch_material(iid(2))
    assert world.issued == []
    assert l2a.settlements(owned.connection, 2) == []
    assert latch_rows(owned) == []

    own = coordinator(
        owned,
        store(owned, OTHER_ATTEMPT, from_ms=6),
        LedgerJournal(owned, receipt=COMMIT_UNCERTAIN),
        world,
    )
    assert own.dispatch_material(iid(2)).dispatched is True
    assert world.issued == [iid(2)]
    assert [row[0] for row in latch_rows(owned)] == [OTHER_ATTEMPT]

    # Nor does it answer for an intent it did not declare.
    l2a.retain(owned, 2, observed_at=l2a.r203.at(7))
    with pytest.raises(StorageError, match="declared by attempt"):
        first.reconcile(iid(2), EFFECT_SETTLED_APPLIED)
    assert state(first_store := store(owned), 2) == EFFECT_ISSUED_UNKNOWN
    assert own.reconcile(iid(2), EFFECT_SETTLED_APPLIED).stop_reason is None
    assert state(first_store, 2) == EFFECT_SETTLED_APPLIED


def test_a_branched_effect_is_refused_and_stays_owed(owned: m1.Owned) -> None:
    ledger = seeded(owned, 1)
    l2a.issue(owned)
    m90.raw_settlement(owned, 1, "stray-0001", "unknown")
    world, journal = FakeWorld(), LedgerJournal(owned)
    action = coordinator(owned, ledger, journal, world)

    assert action.dispatch_material(iid(1)) == DispatchOutcome(
        iid(1), False, 0, True, STOP_EFFECT_NOT_DISPATCHABLE
    )
    # No arm is chosen: refused, and still owed.
    assert action.reconcile(iid(1), EFFECT_SETTLED_APPLIED) == DispatchOutcome(
        iid(1), False, 0, True, STOP_EFFECT_NOT_RECONCILABLE
    )
    assert state(ledger) == EFFECT_BRANCHED
    assert world.issued == [] and journal.fake.calls == []
    assert action.read_latch() is None
    assert l2a.obligations(owned.connection) != ()


# --- the store's own contract ----------------------------------------------------------


def test_the_store_refuses_blind_writes_and_every_non_action_transition(
    owned: m1.Owned,
) -> None:
    ledger = seeded(owned, 1)
    fence = owned.generation
    with pytest.raises(StorageError, match="never written"):
        ledger.write_effect_state(iid(1), EFFECT_SETTLED_APPLIED, fence=fence)
    for expected, desired in (
        (EFFECT_PREDECLARED, EFFECT_SETTLED_APPLIED),
        (EFFECT_ISSUED_UNKNOWN, EFFECT_PROVED_NOT_APPLIED),
        (EFFECT_PROVED_NOT_APPLIED, EFFECT_ISSUED_UNKNOWN),
        (EFFECT_ISSUED_UNKNOWN, EFFECT_SETTLED_NOT_APPLIED),
    ):
        with pytest.raises(StorageError, match="not an action transition"):
            ledger.compare_and_set_effect_state(
                iid(1), expected=expected, desired=desired, fence=fence
            )
    with l2a.guarded(owned), pytest.raises(StorageError, match="own transaction"):
        ledger.compare_and_set_effect_state(
            iid(1), expected=EFFECT_PREDECLARED, desired=EFFECT_ISSUED_UNKNOWN, fence=fence
        )
    assert l2a.settlements(owned.connection) == []
    assert state(ledger) == EFFECT_PREDECLARED


def test_the_first_latch_of_an_attempt_stands(owned: m1.Owned) -> None:
    ledger = seeded(owned)
    first = AttemptLatch(ATTEMPT, STOP_COMMIT_UNCERTAIN, True, None)
    ledger.write_latch(first, fence=owned.generation)
    ledger.write_latch(
        AttemptLatch(ATTEMPT, STOP_DISPATCH_UNCERTAIN, False, None),
        fence=owned.generation,
    )
    assert ledger.read_latch(ATTEMPT) == first


def test_a_coordinator_for_another_attempt_is_refused_by_the_store(
    owned: m1.Owned,
) -> None:
    """The refuter's case: a coordinator built by hand for the closed attempt-0001
    over attempt-0002's store. The store refuses its first latch read, so it neither
    dispatches 0002's intent nor latches 0001, and refuses a latch written for 0001."""
    l2a.seed(owned)
    add_successor_attempt(owned)
    l2a.declare(owned, 2, attempt_id=OTHER_ATTEMPT, declared_at=l2a.r203.at(5))
    theirs = store(owned, OTHER_ATTEMPT, from_ms=6)
    world = FakeWorld()
    mismatched = MaterialDispatchCoordinator(
        ATTEMPT,
        theirs,
        LedgerJournal(owned),
        world,
        fence=owned.generation,
        commit_retry_limit=2,
    )

    with pytest.raises(StorageError, match="neither reads nor writes"):
        mismatched.dispatch_material(iid(2))
    with pytest.raises(StorageError, match="neither reads nor writes"):
        theirs.write_latch(
            AttemptLatch(ATTEMPT, STOP_DISPATCH_UNCERTAIN, True, iid(2)),
            fence=owned.generation,
        )
    assert world.issued == []
    assert l2a.settlements(owned.connection, 2) == []
    assert latch_rows(owned) == []
