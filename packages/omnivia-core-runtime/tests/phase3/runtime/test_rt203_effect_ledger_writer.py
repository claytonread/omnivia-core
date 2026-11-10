"""Governed actions slice 2a: the effect-ledger writer and the action-state reader.

Every write goes through `RuntimeWriter` over today's 0023 and 0024, seeded the way
those migrations' own tests seed them. What is proved here: each write lands only
where 0023/0024 and the writer's guards allow it; an intent is issued once, in its own
transaction, committed before `issue_effect` returns; a crash after the
compare-and-set and before commit leaves the intent predeclared; the production
readers (`runtime_stop`, `runtime_effect_head`) read what the writer leaves; every
`not_committed` head is terminal and non-dispatchable for actions; and the local
composite makes nothing visible until its one commit.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_c05_runtime_stop_progress_migration as m42
import test_rt102_agent_runtime_migration as m18
import test_rt203_approval_capability_grant_migration as m203
import test_rt203_approval_capability_grant_repository as r203
import test_rt203_effect_reconciliation_migration as m24
import test_rt203_effect_transaction_migration as m23
from omnivia_core_runtime.ownership import fencing
from omnivia_core_runtime.service.effect_reconciliation import (
    ACTION_DISPATCHABLE_EFFECT_STATES,
    ACTION_EFFECT_BRANCHED,
    ACTION_EFFECT_SETTLED_NOT_APPLIED,
    read_action_effect_state,
)
from omnivia_core_runtime.service.material_dispatch_safety import (
    EFFECT_ISSUED_UNKNOWN,
    EFFECT_PREDECLARED,
    EFFECT_PROVED_NOT_APPLIED,
    EFFECT_SETTLED_APPLIED,
)
from omnivia_core_runtime.storage.agent_runtime import (
    RuntimeWriter,
    declare_local_effect_intent,
    issue_effect,
    read_effect_intent,
    record_local_effect,
    runtime_writer,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    open_database,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    EFFECT_HEAD_SETTLED,
    EFFECT_HEAD_UNRESOLVED,
    EffectHead,
    read_effect_head,
    read_effect_heads,
)
from omnivia_core_runtime.storage.runtime_stop import (
    StopObligation,
    read_run_effect_obligations,
)

from omnivia_core.contracts.v1 import (
    ContractSemanticError,
    EffectIntent,
    EffectReceipt,
)

WORKSPACE_ID = m18.WORKSPACE_ID
RUN_ID = m18.RUN_ID
BASE_US = m18.BASE_US
DIGEST = m18.DIGEST
AUDIT_REF = m18.audit_ref_for(m18.JOB_ID)
MS = 1000
TASK_DESTINATION = "workspace-task-store"
TASKS = "omnivia_core_local_tasks"
APPROVAL_BINDINGS = "omnivia_runtime_approval_intents"
APPROVAL_DECISIONS = "omnivia_runtime_approval_decisions"

guarded = m23.guarded
insert = m23._insert


class SimulatedCrash(Exception):
    """The process dying between the compare-and-set and COMMIT."""


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def pre_guard(tmp_path: Path) -> Iterator[m1.Owned]:
    """A workspace from before 0090, which still admits the raw rows its guards refuse.

    The writer's own guards must hold there too, so the tests that reach them through
    such a row run here; 0090's tests prove the schema now refuses the row itself.
    """
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(88):
        m1.bootstrap_and_migrate(path)
        holder = m1.take_ownership(path)
        yield holder
        holder.connection.close()


# --- seeding -------------------------------------------------------------------------


def seed(holder: m1.Owned, *, running: bool = True) -> None:
    """m23's effect parents, with the grant row at the instant its document states."""
    m203.seed_parents(holder)
    with guarded(holder):
        if running:
            m18.insert_step_state(
                holder, state_sequence=1, status="running", observed_at_us=BASE_US + 1
            )
            m18.insert_event(
                holder,
                sequence=1,
                runtime_event_id="evt-0002",
                occurred_at_us=BASE_US + 1,
                event_kind="run_started",
                run_status="running",
                run_step_id=m18.STEP_ID,
            )
            m18.insert_attempt(holder, started_at_us=BASE_US + 2)
        insert(holder, m203.GRANTS, m203.grant_row())


def iid(n: int) -> str:
    return f"effect-intent-{n:04d}"


def intent(n: int = 1, **overrides: Any) -> EffectIntent:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "effect_intent_id": iid(n),
        "run_id": RUN_ID,
        "run_step_id": m18.STEP_ID,
        "attempt_id": m18.ATTEMPT_ID,
        "capability_id": "memory.read",
        "capability_grant_id": r203.GRANT_ID,
        "effect_kind": "memory.write",
        "idempotency_key": f"effect-key-{n:04d}",
        "request_digest": DIGEST,
        "declared_at": r203.at(1),
    }
    values.update(overrides)
    return EffectIntent(**values)


def receipt(n: int = 1, **overrides: Any) -> EffectReceipt:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "effect_receipt_id": f"effect-receipt-{n:04d}",
        "run_id": RUN_ID,
        "effect_intent_id": iid(n),
        "observed_at": r203.at(3),
        "response_digest": DIGEST,
    }
    values.update(overrides)
    return EffectReceipt(**values)


def writer(holder: m1.Owned) -> Any:
    return runtime_writer(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    )


def declare(holder: m1.Owned, n: int = 1, **overrides: Any) -> None:
    with writer(holder) as w:
        w.declare_effect_intent(intent(n, **overrides))


def declare_local(holder: m1.Owned, n: int = 1, **overrides: Any) -> None:
    """Declare intent `n` on the Core-local settlement path the local composite writes.

    `task.create` is the closed local allowlist's first and only entry (PM ADR-056
    amendment 2, refute F5), so these generic ledger tests use that effect kind.
    """
    values: dict[str, Any] = {
        "effect_kind": "task.create",
        "target_key": TASK_DESTINATION,
    }
    values.update(overrides)
    declare_local_effect_intent(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        intent=intent(n, **values),
    )


def approve_local(holder: m1.Owned, n: int = 1) -> None:
    """Bind and approve local intent `n` through the governed action approval path.

    Imported lazily because `test_governed_action_approval` imports this module; a
    module-level import would be circular. The local path is a governed action, so a
    supported local `task.create` needs the approval 0103 now requires.
    """
    import test_governed_action_approval as a

    if n > 1:
        # `a.ask` gives each later approval a step of its own; step ordinals must stay
        # contiguous, so create the intervening steps this run does not already have.
        existing = {
            int(row[0])
            for row in holder.connection.execute(
                "SELECT ordinal FROM omnivia_runtime_run_steps "
                "WHERE workspace_id = ? AND run_id = ?",
                (WORKSPACE_ID, RUN_ID),
            )
        }
        for ordinal in range(2, n):
            if ordinal not in existing:
                with guarded(holder):
                    m18.insert_step(
                        holder, run_step_id=f"step-{ordinal:04d}", ordinal=ordinal
                    )
    a.ask(holder, n, request_digest=DIGEST, target_key=TASK_DESTINATION)
    a.broker_decides(
        holder,
        a.broker_decision(n, request_digest=DIGEST, target_key=TASK_DESTINATION),
    )


def local_task_row(n: int = 1, **overrides: Any) -> dict[str, Any]:
    """The task row the local composite's one-write ordering inserts."""
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "task_id": "tsk-"
        + hashlib.sha256(f"local-task-{n}".encode()).hexdigest()[:32],
        "effect_intent_id": iid(n),
        "title": f"local task {n}",
        "due_kind": "none",
        "due_date": None,
        "due_instant": None,
        "due_time_zone": None,
        "assignee_kind": "unassigned",
        "assignee_principal": None,
        "created_at_us": BASE_US + 3 * MS,
    }
    values.update(overrides)
    return values


def issue(holder: m1.Owned, n: int = 1, settlement_id: str | None = None) -> None:
    issue_effect(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        effect_intent_id=iid(n),
        effect_settlement_id=settlement_id or f"issue-{n:04d}",
        issued_at_us=BASE_US + 2 * MS,
        audit_ref=AUDIT_REF,
    )


def decline(holder: m1.Owned, n: int = 1) -> None:
    with writer(holder) as w:
        w.settle_effect_not_issued(
            effect_intent_id=iid(n),
            effect_settlement_id=f"decline-{n:04d}",
            settled_at_us=BASE_US + 2 * MS,
            reason="approval.declined",
            audit_ref=AUDIT_REF,
        )


def retain(holder: m1.Owned, n: int = 1, **overrides: Any) -> None:
    with writer(holder) as w:
        w.retain_effect_receipt(receipt(n, **overrides))


def link(holder: m1.Owned, n: int = 1, settlement_id: str | None = None) -> None:
    with writer(holder) as w:
        w.link_effect_applied(
            effect_intent_id=iid(n),
            effect_settlement_id=settlement_id or f"commit-{n:04d}",
            effect_reconciliation_id=f"reconcile-{settlement_id or n}",
            reconciled_at_us=BASE_US + 4 * MS,
            reconciled_by="runtime-reconciler",
            audit_ref=AUDIT_REF,
        )


def local(holder: m1.Owned, n: int = 1, **receipt_overrides: Any) -> None:
    """One supported local task.create: approval-bound, task-written, then committed.

    The ordering is the dedicated writer's: issue fact, task row, receipt, then the
    `committed` answer. 0103 refuses the issue without the approval binding and the
    commit without the task row and receipt, so this composite can only exercise the
    supported path.
    """

    def before_issue(connection: sqlite3.Connection) -> None:
        bound = connection.execute(
            f"SELECT 1 FROM {APPROVAL_BINDINGS} b "
            f"JOIN {APPROVAL_DECISIONS} d ON d.workspace_id = b.workspace_id "
            "AND d.approval_id = b.approval_id "
            "WHERE b.workspace_id = ? AND b.effect_intent_id = ? "
            "AND d.decision = 'approved'",
            (WORKSPACE_ID, iid(n)),
        ).fetchone()
        if bound is None:
            raise StorageError(
                f"local intent {iid(n)!r} has no approved action binding"
            )

    def local_write(connection: sqlite3.Connection) -> None:
        insert(holder, TASKS, local_task_row(n))

    record_local_effect(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        receipt=receipt(n, **receipt_overrides),
        issue_settlement_id=f"issue-{n:04d}",
        effect_settlement_id=f"commit-{n:04d}",
        effect_reconciliation_id=f"reconcile-{n:04d}",
        applied_at_us=BASE_US + 3 * MS,
        reconciled_by="runtime-local",
        audit_ref=AUDIT_REF,
        before_issue=before_issue,
        local_write=local_write,
    )


def settlements(connection: sqlite3.Connection, n: int = 1) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in connection.execute(
            f"SELECT effect_settlement_id, outcome FROM {m23.SETTLEMENTS} "
            "WHERE workspace_id = ? AND effect_intent_id = ? "
            "ORDER BY settled_at_us, effect_settlement_id",
            (WORKSPACE_ID, iid(n)),
        )
    ]


def count(connection: sqlite3.Connection, table: str, n: int = 1) -> int:
    row = connection.execute(
        f"SELECT COUNT(*) FROM {table} WHERE workspace_id = ? AND effect_intent_id = ?",
        (WORKSPACE_ID, iid(n)),
    ).fetchone()
    return int(row[0])


def crash_image(holder: m1.Owned, tmp_path: Path) -> Path:
    """What is on disk right now: the database file and its WAL, copied as they are."""
    image = tmp_path / f"crash-{len(list(tmp_path.glob('crash-*.sqlite')))}.sqlite"
    shutil.copyfile(holder.path, image)
    wal = holder.path.with_name(holder.path.name + "-wal")
    if wal.exists():
        shutil.copyfile(wal, image.with_name(image.name + "-wal"))
    return image


def head(connection: sqlite3.Connection, n: int = 1) -> EffectHead:
    return read_effect_head(
        connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(n)
    )


def action_state(connection: sqlite3.Connection, n: int = 1) -> str | None:
    return read_action_effect_state(
        connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(n)
    )


def obligations(connection: sqlite3.Connection) -> tuple[StopObligation, ...]:
    return read_run_effect_obligations(
        connection, workspace_id=WORKSPACE_ID, run_id=RUN_ID
    )


def hook_before_commit(monkeypatch: pytest.MonkeyPatch, then: Any) -> None:
    """Run `then` at the last instant before COMMIT, after every statement ran."""
    real = fencing._validate

    def validate(*args: Any) -> None:
        real(*args)
        if args[-1] == "before commit":
            then()

    monkeypatch.setattr(fencing, "_validate", validate)


# --- declare ---------------------------------------------------------------------------


def test_declare_is_refused_unless_the_run_is_running(owned: m1.Owned) -> None:
    seed(owned, running=False)
    with pytest.raises(sqlite3.IntegrityError, match="running run"):
        declare(owned)
    assert (
        read_effect_intent(
            owned.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
        )
        is None
    )


def test_declare_lands_only_where_0023_and_the_grant_allow(owned: m1.Owned) -> None:
    seed(owned)
    declare(owned)
    assert (
        read_effect_intent(
            owned.connection, workspace_id=WORKSPACE_ID, effect_intent_id=iid(1)
        )
        == intent()
    )

    with pytest.raises(ContractSemanticError, match="grants"):
        declare(owned, 2, capability_id="cap.runtime.invoke")
    with pytest.raises(sqlite3.IntegrityError, match="different request"):
        declare(
            owned,
            3,
            idempotency_key="effect-key-0001",
            request_digest="sha256:" + "1" * 64,
        )

    with guarded(owned):
        m18.insert_attempt_outcome(
            owned, status="cancelled", finished_at_us=BASE_US + 9 * MS
        )
    with pytest.raises(sqlite3.IntegrityError, match="attempt is open"):
        declare(owned, 4)


# --- issue -----------------------------------------------------------------------------


def test_issue_commits_one_unknown_before_it_returns(
    owned: m1.Owned, tmp_path: Path
) -> None:
    seed(owned)
    declare(owned)
    issue(owned)

    with closing(
        open_database(crash_image(owned, tmp_path), OpenMode.EPHEMERAL)
    ) as disk:
        assert settlements(disk) == [("issue-0001", "unknown")]
    assert action_state(owned.connection) == EFFECT_ISSUED_UNKNOWN


def test_an_intent_is_issued_once_and_never_after_not_committed(
    owned: m1.Owned,
) -> None:
    seed(owned)
    declare(owned, 1)
    declare(owned, 2)

    issue(owned, 1)
    with pytest.raises(StorageError, match="at most once"):
        issue(owned, 1, settlement_id="issue-0001-again")

    decline(owned, 2)
    with pytest.raises(StorageError, match="at most once"):
        issue(owned, 2)

    assert settlements(owned.connection, 1) == [("issue-0001", "unknown")]
    assert settlements(owned.connection, 2) == [("decline-0002", "not_committed")]


def test_the_standalone_is_the_only_public_way_to_issue() -> None:
    # A writer is lent into a caller's transaction, and an `unknown` written there is
    # not committed when the caller dispatches, so the writer exposes no issue.
    public = {name for name in dir(RuntimeWriter) if not name.startswith("_")}
    assert {name for name in public if name.startswith("issue")} == {
        "issue_capability_grant"
    }


def test_issue_is_refused_inside_a_caller_transaction(owned: m1.Owned) -> None:
    seed(owned)
    declare(owned)

    with guarded(owned):
        with pytest.raises(StorageError, match="own transaction"):
            issue(owned)
        # Refused, not joined, and the caller's own transaction is left as it was.
        assert owned.connection.in_transaction
    assert settlements(owned.connection) == []


def test_a_crash_after_the_compare_and_set_before_commit_leaves_it_unissued(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(owned)
    declare(owned)
    images: list[Path] = []

    def crash() -> None:
        # The compare-and-set already ran in this transaction ...
        assert settlements(owned.connection) == [("issue-0001", "unknown")]
        images.append(crash_image(owned, tmp_path))
        raise SimulatedCrash

    hook_before_commit(monkeypatch, crash)
    with pytest.raises(SimulatedCrash):
        issue(owned)
    monkeypatch.undo()

    # ... and neither the disk image taken at that instant nor the live database holds
    # an `unknown`: the intent is still predeclared, so nothing was issued.
    with closing(open_database(images[0], OpenMode.EPHEMERAL)) as disk:
        for connection in (disk, owned.connection):
            assert settlements(connection) == []
            assert head(connection) == EffectHead(
                iid(1), EFFECT_HEAD_UNRESOLVED, None, None
            )
            assert obligations(connection) == ()
            assert action_state(connection) == EFFECT_PREDECLARED

    issue(owned)
    assert settlements(owned.connection) == [("issue-0001", "unknown")]


def close_attempt(holder: m1.Owned) -> None:
    with guarded(holder):
        m18.insert_attempt_outcome(
            holder, status="cancelled", finished_at_us=BASE_US + 2 * MS
        )


def cancel_run(holder: m1.Owned) -> None:
    with guarded(holder):
        m18.insert_event(
            holder,
            sequence=2,
            runtime_event_id="evt-cancel-0001",
            occurred_at_us=BASE_US + 2 * MS,
            event_kind="run.cancelled",
            run_status="cancelled",
        )


def request_stop(holder: m1.Owned) -> None:
    with guarded(holder):
        insert(holder, "omnivia_runtime_stop_requests", m42.stop_request_row())


#: Each closes exactly one of the three conditions an issue needs.
STOP_GATE: dict[str, tuple[Callable[[m1.Owned], None], str]] = {
    "attempt_closed": (close_attempt, "attempt .* is closed"),
    "run_not_running": (cancel_run, "is not running"),
    "stop_unsettled": (request_stop, "unsettled stop request"),
}
ISSUE_PATHS: dict[str, Callable[[m1.Owned], None]] = {
    "issue_effect": issue,
    "record_local_effect": local,
}


@pytest.mark.parametrize("path", sorted(ISSUE_PATHS))
@pytest.mark.parametrize("gate", sorted(STOP_GATE))
def test_nothing_is_issued_past_the_stop_gate(
    owned: m1.Owned, gate: str, path: str
) -> None:
    seed(owned)
    if path == "record_local_effect":
        declare_local(owned)
        approve_local(owned)
    else:
        declare(owned)
    close, refusal = STOP_GATE[gate]
    close(owned)

    with pytest.raises(StorageError, match=refusal):
        ISSUE_PATHS[path](owned)
    assert settlements(owned.connection) == []
    assert count(owned.connection, m23.RECEIPTS) == 0
    assert action_state(owned.connection) == EFFECT_PREDECLARED


# --- receipt, not_committed, APPLIED ---------------------------------------------------


def test_a_receipt_needs_an_issued_intent_and_is_retained_once(owned: m1.Owned) -> None:
    seed(owned)
    declare(owned)
    with pytest.raises(StorageError, match="never issued"):
        retain(owned)

    issue(owned)
    retain(owned)
    with pytest.raises(StorageError, match="already has a receipt"):
        retain(owned, effect_receipt_id="effect-receipt-0001-other")
    assert count(owned.connection, m23.RECEIPTS) == 1


def test_not_committed_is_written_only_for_an_intent_never_issued(pre_guard: m1.Owned) -> None:
    owned = pre_guard
    seed(owned)
    for n in (1, 2, 3):
        declare(owned, n)

    decline(owned, 1)
    assert head(owned.connection, 1) == EffectHead(
        iid(1), EFFECT_HEAD_SETTLED, "decline-0001", "not_committed"
    )

    issue(owned, 2)
    with pytest.raises(StorageError, match="at most once"):
        decline(owned, 2)
    assert settlements(owned.connection, 2) == [("issue-0002", "unknown")]

    # A receipt with no issue record can only come from outside this writer; even so,
    # not_committed is never written over a retained receipt.
    with guarded(owned):
        insert(
            owned,
            m23.RECEIPTS,
            m23.receipt_row(
                effect_receipt_id="effect-receipt-0003",
                effect_intent_id=iid(3),
                observed_at_us=BASE_US + 3 * MS,
            ),
        )
    with pytest.raises(StorageError, match="receipt"):
        decline(owned, 3)
    assert settlements(owned.connection, 3) == []


def test_committed_is_reached_only_from_a_retained_receipt_through_0024(
    owned: m1.Owned,
) -> None:
    seed(owned)
    declare(owned)
    with pytest.raises(StorageError, match="only an issued"):
        link(owned)

    issue(owned)
    with pytest.raises(StorageError, match="stays unknown"):
        link(owned)
    assert head(owned.connection) == EffectHead(
        iid(1), EFFECT_HEAD_UNRESOLVED, "issue-0001", "unknown"
    )

    retain(owned)
    link(owned)
    assert head(owned.connection) == EffectHead(
        iid(1), EFFECT_HEAD_SETTLED, "commit-0001", "committed"
    )
    assert owned.connection.execute(
        "SELECT source_effect_settlement_id, outcome, effect_receipt_id, "
        f"resulting_effect_settlement_id FROM {m24.RECONCILIATIONS}"
    ).fetchall() == [("issue-0001", "APPLIED", "effect-receipt-0001", "commit-0001")]

    with pytest.raises(StorageError, match="only an issued"):
        link(owned, settlement_id="commit-0001-again")
    assert count(owned.connection, m24.RECONCILIATIONS) == 1


def test_a_branched_effect_is_never_linked_and_stays_an_obligation(
    owned: m1.Owned,
) -> None:
    seed(owned)
    declare(owned)
    issue(owned)
    retain(owned)
    # A second, unlinked `unknown` can only come from outside this writer.
    with guarded(owned):
        insert(
            owned,
            m23.SETTLEMENTS,
            m23.settlement_row(
                effect_settlement_id="issue-0001-stray",
                outcome="unknown",
                effect_receipt_id=None,
                reason="provider_unreachable",
                settled_at_us=BASE_US + 3 * MS,
            ),
        )
    assert head(owned.connection).resolution == EFFECT_HEAD_BRANCHED

    with pytest.raises(StorageError, match="branched"):
        link(owned)
    assert action_state(owned.connection) == ACTION_EFFECT_BRANCHED
    assert action_state(owned.connection) not in ACTION_DISPATCHABLE_EFFECT_STATES
    assert obligations(owned.connection) == (StopObligation(iid(1), "issue-0001"),)


# --- the production readers ------------------------------------------------------------


def seed_final_states(holder: m1.Owned) -> None:
    """1 declared only; 2 issued, unsettled; 3 committed; 4 declined, never issued."""
    seed(holder)
    for n in (1, 2, 3, 4):
        declare(holder, n)
    issue(holder, 2)
    issue(holder, 3)
    retain(holder, 3)
    link(holder, 3)
    decline(holder, 4)


def test_stop_obligations_count_an_issued_intent_and_not_a_declared_one(
    owned: m1.Owned,
) -> None:
    seed_final_states(owned)
    assert obligations(owned.connection) == (StopObligation(iid(2), "issue-0002"),)


def test_the_effect_head_reads_each_final_state(owned: m1.Owned) -> None:
    seed_final_states(owned)
    assert read_effect_heads(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        effect_intent_ids=[iid(n) for n in (1, 2, 3, 4)],
    ) == {
        iid(1): EffectHead(iid(1), EFFECT_HEAD_UNRESOLVED, None, None),
        iid(2): EffectHead(iid(2), EFFECT_HEAD_UNRESOLVED, "issue-0002", "unknown"),
        iid(3): EffectHead(iid(3), EFFECT_HEAD_SETTLED, "commit-0003", "committed"),
        iid(4): EffectHead(
            iid(4), EFFECT_HEAD_SETTLED, "decline-0004", "not_committed"
        ),
    }


def test_every_not_committed_head_is_terminal_and_never_dispatchable(
    owned: m1.Owned,
) -> None:
    seed_final_states(owned)
    # 5: issued, then proven absent through a NOT_APPLIED link. This slice writes no
    # NOT_APPLIED (that is each provider's), so the rows 0024 admits are seeded.
    declare(owned, 5)
    issue(owned, 5)
    with guarded(owned):
        insert(
            owned,
            m23.SETTLEMENTS,
            m23.settlement_row(
                effect_settlement_id="absent-0005",
                effect_intent_id=iid(5),
                outcome="not_committed",
                effect_receipt_id=None,
                reason="absence_proven",
                settled_at_us=BASE_US + 4 * MS,
            ),
        )
        insert(
            owned,
            m24.RECONCILIATIONS,
            m24.reconciliation_row(
                effect_intent_id=iid(5),
                source_effect_settlement_id="issue-0005",
                resulting_effect_settlement_id="absent-0005",
                reconciled_at_us=BASE_US + 4 * MS,
            ),
        )

    assert {n: action_state(owned.connection, n) for n in (1, 2, 3, 4, 5)} == {
        1: EFFECT_PREDECLARED,
        2: EFFECT_ISSUED_UNKNOWN,
        3: EFFECT_SETTLED_APPLIED,
        4: ACTION_EFFECT_SETTLED_NOT_APPLIED,
        5: ACTION_EFFECT_SETTLED_NOT_APPLIED,
    }
    assert ACTION_DISPATCHABLE_EFFECT_STATES == {EFFECT_PREDECLARED}
    assert EFFECT_PROVED_NOT_APPLIED not in {
        action_state(owned.connection, n) for n in (4, 5)
    }
    for n in (4, 5):
        assert (
            action_state(owned.connection, n) not in ACTION_DISPATCHABLE_EFFECT_STATES
        )
        with pytest.raises(StorageError, match="at most once"):
            issue(owned, n, settlement_id=f"issue-{n:04d}-again")
    assert action_state(owned.connection, 99) is None


def test_a_receipt_with_no_settlement_is_never_dispatchable(pre_guard: m1.Owned) -> None:
    owned = pre_guard
    seed(owned)
    declare(owned)
    # 0023 admits a receipt with no issue record; this writer never writes one.
    with guarded(owned):
        insert(
            owned,
            m23.RECEIPTS,
            m23.receipt_row(effect_intent_id=iid(1), observed_at_us=BASE_US + 3 * MS),
        )

    assert action_state(owned.connection) == EFFECT_ISSUED_UNKNOWN
    assert action_state(owned.connection) not in ACTION_DISPATCHABLE_EFFECT_STATES
    with pytest.raises(StorageError, match="at most once"):
        issue(owned)


# --- the local composite ---------------------------------------------------------------


def test_a_local_effect_makes_nothing_visible_until_its_one_commit(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(owned)
    declare_local(owned)
    approve_local(owned)
    images: list[Path] = []
    hook_before_commit(monkeypatch, lambda: images.append(crash_image(owned, tmp_path)))
    local(owned)
    monkeypatch.undo()

    # Every statement had run; on disk, none of it was there yet.
    with closing(open_database(images[0], OpenMode.EPHEMERAL)) as disk:
        assert settlements(disk) == []
        assert count(disk, m23.RECEIPTS) == 0
        assert count(disk, m24.RECONCILIATIONS) == 0
        assert count(disk, TASKS) == 0
        assert action_state(disk) == EFFECT_PREDECLARED

    # One instant for all of it, so ordered by identifier.
    assert settlements(owned.connection) == [
        ("commit-0001", "committed"),
        ("issue-0001", "unknown"),
    ]
    assert head(owned.connection) == EffectHead(
        iid(1), EFFECT_HEAD_SETTLED, "commit-0001", "committed"
    )
    assert action_state(owned.connection) == EFFECT_SETTLED_APPLIED
    assert obligations(owned.connection) == ()


def test_a_local_effect_that_fails_part_way_leaves_no_unknown(owned: m1.Owned) -> None:
    seed(owned)
    declare_local(owned)
    approve_local(owned)

    # Issued and written first inside the transaction, then the receipt is refused:
    # all of it goes.
    with pytest.raises(ContractSemanticError, match="observed_at"):
        local(owned, observed_at=r203.at(0))
    assert settlements(owned.connection) == []
    assert count(owned.connection, m23.RECEIPTS) == 0
    assert count(owned.connection, TASKS) == 0

    # Inside a caller's transaction it cannot open its own, and writes nothing.
    with guarded(owned):
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
            local(owned)
        assert owned.connection.in_transaction
    assert settlements(owned.connection) == []
    assert count(owned.connection, TASKS) == 0
    assert action_state(owned.connection) == EFFECT_PREDECLARED
