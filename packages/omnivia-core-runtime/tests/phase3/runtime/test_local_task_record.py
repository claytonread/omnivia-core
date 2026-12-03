"""The Core-local task record, its validator and its one atomic create (PM ADR-056).

PM ADR-056 slice 1, resumed under the owner's 10 November 2026 acceptance of candidate A
of `2026-11-10-HANDOFF-r151-local-effect-settlement-0101.md`. What is proved here: the
insert-only record and its closed due/assignment unions; the exact title, date, instant,
zone and rendering bounds; the approval decision's `decided_by` as the only
`approving_owner` binding; one fenced transaction covering the rechecks, the issue fact,
the task, the receipt naming the task and the APPLIED link, with rollback after every
write; one task per intent with idempotent replay and digest conflict; and the settlement
path successor control -- a local intent is admitted with no dispatch-audit row and an
external intent keeps migration 0101's rule unchanged.

The disabled-by-default path has no route, command, producer or registry entry; these
tests are its only callers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_action_dispatch_authority as d
import test_application_audit_idempotency_migration as m1
import test_governed_action_approval as a
import test_rt102_agent_runtime_migration as m18
import test_rt203_approval_capability_grant_repository as r203
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.ownership.fencing import StaleGeneration, close_guard
from omnivia_core_runtime.service.local_task_record import (
    ASSIGNEE_APPROVING_OWNER,
    ASSIGNEE_UNASSIGNED,
    DUE_DATE,
    DUE_DATE_TIME,
    DUE_NONE,
    RECONCILED_BY,
    TASK_CREATE_EFFECT_KIND,
    WORKSPACE_TASK_DESTINATION,
    TaskAssignee,
    TaskRecordRefused,
    create_local_task,
    decode_reviewed_envelope,
    decode_task_content,
    payload_digest,
    read_local_task,
    request_digest,
    resolve_task_assignee,
)
from omnivia_core_runtime.storage.agent_runtime import (
    EXTERNALLY_DISPATCHED,
    LOCAL_EFFECT_KINDS,
    LOCAL_SAME_DATABASE,
    RuntimeWriter,
    declare_local_effect_intent,
    issue_effect,
    read_effect_intent,
    read_effect_intent_settlement_path,
    record_local_effect,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    authorised,
    open_database,
)
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
)
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_head
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    runtime_stop_writer,
)

from omnivia_core.contracts.v1 import ContractSemanticError, to_canonical_json

WORKSPACE_ID = a.WORKSPACE_ID
RUN_ID = a.RUN_ID
BASE_US = a.BASE_US
OTHER_TARGET = "workspace-task-store:other"
AUDIT_REF = m18.audit_ref_for(m18.JOB_ID)
NOW_US = BASE_US + 10_000
MS = 1000

TASKS = "omnivia_core_local_tasks"
AUDIT = "omnivia_runtime_action_dispatch_audit"
SETTLEMENTS = "omnivia_runtime_effect_settlements"
RECEIPTS = "omnivia_runtime_effect_receipts"
RECONCILIATIONS = "omnivia_runtime_effect_reconciliations"
LIFECYCLE = "omnivia_runtime_action_lifecycle"
INTENTS = "omnivia_runtime_effect_intents"

ISSUE_RULE = "issued only after its allowed dispatch audit"
RAW_DIGEST = "sha256:" + "a" * 64

PAYLOAD: dict[str, Any] = {
    "title": "Plan the launch",
    "due": {"kind": DUE_DATE, "date": "2026-11-20", "timeZone": "Australia/Sydney"},
    "assignee": {"kind": ASSIGNEE_APPROVING_OWNER},
}
OTHER_PAYLOAD: dict[str, Any] = {
    "title": "Plan the launch, edited",
    "due": {"kind": DUE_NONE},
    "assignee": {"kind": ASSIGNEE_UNASSIGNED},
}

#: The packet section 5.2.2 worked synthetic example (fixture only; no task exists).
PACKET_PAYLOAD: dict[str, Any] = {
    "title": "Draft synthetic fixture",
    "due": {
        "kind": "date",
        "date": "2026-11-20",
        "timeZone": "Australia/Sydney",
    },
    "assignee": {"kind": ASSIGNEE_APPROVING_OWNER},
}
PACKET_PAYLOAD_CANONICAL = (
    '{"assignee":{"kind":"approving_owner"},'
    '"due":{"date":"2026-11-20","kind":"date","timeZone":"Australia/Sydney"},'
    '"title":"Draft synthetic fixture"}'
)
PACKET_PAYLOAD_DIGEST = (
    "7bad2e3b80108f0353283a64624febdeb31c8b8d60b62693c8ef6529df184b30"
)
PACKET_ENVELOPE: dict[str, Any] = {
    "conversationId": "conv:fixture-1",
    "effectKind": "task.create",
    "payloadDigest": PACKET_PAYLOAD_DIGEST,
    "proposalId": "prop:fixture-1",
    "revision": 1,
    "targetRef": "workspace-task-store",
    "targetRevision": None,
    "workspaceId": "ws:fixture-1",
}
PACKET_ENVELOPE_CANONICAL = (
    '{"conversationId":"conv:fixture-1","effectKind":"task.create",'
    '"payloadDigest":"7bad2e3b80108f0353283a64624febdeb31c8b8d60b62693c8ef6529df184b30",'
    '"proposalId":"prop:fixture-1","revision":1,"targetRef":"workspace-task-store",'
    '"targetRevision":null,"workspaceId":"ws:fixture-1"}'
)
PACKET_REQUEST_DIGEST = (
    "c977638c50a977785b544f57ea34c117c0e3c84fc1d9172934043d1e2dc83484"
)

owned_fixture = m1.Owned


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    a.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: m1.Owned) -> m1.Owned:
    """A running run, an open attempt and its capability grant."""
    l2a.seed(owned)
    return owned


def task_envelope(payload: object = PAYLOAD, **overrides: Any) -> dict[str, Any]:
    """The reviewed revision identity, exactly the packet 5.2.2 eight members."""
    reviewed: dict[str, Any] = {
        "conversationId": "conv:fixture-1",
        "effectKind": TASK_CREATE_EFFECT_KIND,
        "payloadDigest": payload_digest(payload),
        "proposalId": "prop:fixture-1",
        "revision": 1,
        "targetRef": WORKSPACE_TASK_DESTINATION,
        "targetRevision": None,
        "workspaceId": WORKSPACE_ID,
    }
    reviewed.update(overrides)
    return reviewed


def task_request_digest(payload: object = PAYLOAD, **overrides: Any) -> str:
    return request_digest(task_envelope(payload, **overrides), payload)


def declare_task(
    holder: m1.Owned,
    n: int = 1,
    payload: object = PAYLOAD,
    envelope: dict[str, Any] | None = None,
    **overrides: Any,
) -> str:
    """Declare task intent `n` on the local path and return its envelope request digest."""
    reviewed = task_envelope(payload) if envelope is None else envelope
    reviewed_digest = request_digest(reviewed, payload)
    values: dict[str, Any] = {
        "effect_kind": TASK_CREATE_EFFECT_KIND,
        "request_digest": reviewed_digest,
        "target_key": WORKSPACE_TASK_DESTINATION,
    }
    values.update(overrides)
    declare_local_effect_intent(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        intent=l2a.intent(n, **values),
    )
    return reviewed_digest


def declare_external_task(
    holder: m1.Owned, n: int = 1, payload: object = PAYLOAD
) -> str:
    """Declare task intent `n` through the generic (external) declaration path."""
    reviewed_digest = task_request_digest(payload)
    with l2a.writer(holder) as writer:
        writer.declare_effect_intent(
            l2a.intent(
                n,
                effect_kind=TASK_CREATE_EFFECT_KIND,
                request_digest=reviewed_digest,
                target_key=WORKSPACE_TASK_DESTINATION,
            )
        )
    return reviewed_digest


def ask_and_approve(
    holder: m1.Owned,
    reviewed_digest: str,
    n: int = 1,
    target_key: str = WORKSPACE_TASK_DESTINATION,
    **decision_overrides: Any,
) -> None:
    """Request approval `n` for this exact digest and let the broker decide it."""
    a.ask(holder, n, request_digest=reviewed_digest, target_key=target_key)
    a.broker_decides(
        holder,
        a.broker_decision(
            n, request_digest=reviewed_digest, target_key=target_key, **decision_overrides
        ),
    )


def create(
    holder: m1.Owned,
    n: int = 1,
    payload: object = PAYLOAD,
    envelope: dict[str, Any] | None = None,
    **overrides: Any,
) -> Any:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "fencing_generation": holder.generation,
        "approval_id": f"apr-{n:04d}",
        "effect_intent_id": l2a.iid(n),
        "envelope": task_envelope(payload) if envelope is None else envelope,
        "payload": payload,
        "core_now_us": NOW_US,
        "audit_ref": AUDIT_REF,
    }
    values.update(overrides)
    return create_local_task(holder.connection, holder.identity, **values)


def create_ready(
    holder: m1.Owned, n: int = 1, payload: object = PAYLOAD
) -> tuple[dict[str, Any], Any]:
    """Declare, approve and create one task; return its envelope and result."""
    envelope = task_envelope(payload)
    reviewed_digest = declare_task(holder, n, payload, envelope)
    ask_and_approve(holder, reviewed_digest, n)
    return envelope, create(holder, n, payload, envelope)


def count(holder: m1.Owned, table: str) -> int:
    return connection_count(holder.connection, table)


def connection_count(connection: sqlite3.Connection, table: str) -> int:
    return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def settlements(holder: m1.Owned, n: int = 1) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in holder.connection.execute(
            f"SELECT effect_settlement_id, outcome FROM {SETTLEMENTS} "
            "WHERE workspace_id = ? AND effect_intent_id = ? "
            "ORDER BY settled_at_us, effect_settlement_id",
            (WORKSPACE_ID, l2a.iid(n)),
        )
    ]


def task_rows(holder: m1.Owned) -> list[tuple[Any, ...]]:
    return holder.connection.execute(
        "SELECT workspace_id, task_id, effect_intent_id, title, due_kind, due_date, "
        "due_instant, due_time_zone, assignee_kind, assignee_principal, created_at_us "
        f"FROM {TASKS} ORDER BY task_id"
    ).fetchall()


def head(holder: m1.Owned, n: int = 1) -> Any:
    return read_effect_head(
        holder.connection, workspace_id=WORKSPACE_ID, effect_intent_id=l2a.iid(n)
    )


def assert_nothing_visible(holder: m1.Owned, n: int = 1) -> None:
    """A refusal wrote no task, receipt or APPLIED fact, and left the intent predeclared."""
    assert count(holder, TASKS) == 0
    assert count(holder, RECEIPTS) == 0
    assert count(holder, RECONCILIATIONS) == 0
    assert head(holder, n).effect_settlement_id is None
    assert head(holder, n).outcome is None
    assert not holder.connection.in_transaction


def raw_settlement_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "effect_settlement_id": "raw-issue-0001",
        "run_id": RUN_ID,
        "effect_intent_id": l2a.iid(1),
        "outcome": "unknown",
        "effect_receipt_id": None,
        "settled_at_us": NOW_US,
        "reason": "effect.issued",
        "audit_ref": AUDIT_REF,
    }
    values.update(overrides)
    return values


def raw_task_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "task_id": "tsk-" + "a" * 32,
        "effect_intent_id": l2a.iid(1),
        "title": "Plan the launch",
        "due_kind": DUE_NONE,
        "due_date": None,
        "due_instant": None,
        "due_time_zone": None,
        "assignee_kind": ASSIGNEE_UNASSIGNED,
        "assignee_principal": None,
        "created_at_us": NOW_US,
    }
    values.update(overrides)
    return values


def raw_receipt_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "effect_receipt_id": "raw-receipt-0001",
        "run_id": RUN_ID,
        "effect_intent_id": l2a.iid(1),
        "observed_at_us": NOW_US,
        "response_digest": "sha256:" + "c" * 64,
        "external_reference_json": None,
        "external_reference_digest": None,
        "external_reference_byte_length": None,
    }
    values.update(overrides)
    return values


def raw_committed_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "effect_settlement_id": "raw-commit-0001",
        "run_id": RUN_ID,
        "effect_intent_id": l2a.iid(1),
        "outcome": "committed",
        "effect_receipt_id": "raw-receipt-0001",
        "settled_at_us": NOW_US,
        "reason": "effect.receipt_observed",
        "audit_ref": AUDIT_REF,
    }
    values.update(overrides)
    return values


def raw_local_intent(
    holder: m1.Owned, n: int = 1, effect_kind: str = "memory.write"
) -> None:
    """A local-path intent written by raw guarded SQL, bypassing the dedicated declarer.

    Used only to prove the issue trigger's allowlist refuses the local path outside
    `task.create`; no production path can create this state. Its target is the fixed
    destination token so it can also be approval-bound when a test needs to pass the
    0103 approval guard and reach the allowlist refusal.
    """
    with a.guarded(holder):
        a.l2a.insert(
            holder,
            INTENTS,
            {
                "workspace_id": WORKSPACE_ID,
                "effect_intent_id": l2a.iid(n),
                "run_id": RUN_ID,
                "run_step_id": m18.STEP_ID,
                "attempt_id": m18.ATTEMPT_ID,
                "capability_id": "memory.read",
                "capability_grant_id": r203.GRANT_ID,
                "effect_kind": effect_kind,
                "idempotency_key": f"effect-key-{n:04d}",
                "request_digest": RAW_DIGEST,
                "declared_at_us": BASE_US + 1000,
                "settlement_path": LOCAL_SAME_DATABASE,
            },
        )
        a.l2a.insert(
            holder,
            "omnivia_runtime_effect_intent_targets",
            {
                "workspace_id": WORKSPACE_ID,
                "effect_intent_id": l2a.iid(n),
                "target_key": WORKSPACE_TASK_DESTINATION,
            },
        )


def raw_lifecycle(holder: m1.Owned, content_digest: str, n: int = 1) -> None:
    """A durable revocation fact, without the paired not-issued settlement."""
    with a.guarded(holder):
        a.l2a.insert(
            holder,
            LIFECYCLE,
            {
                "workspace_id": WORKSPACE_ID,
                "approval_id": f"apr-{n:04d}",
                "effect_intent_id": l2a.iid(n),
                "request_digest": content_digest,
                "target_key": WORKSPACE_TASK_DESTINATION,
                "lifecycle_event_id": f"lifecycle-{n:04d}",
                "lifecycle_kind": "revoked",
                "disposition": "prevented_before_issue",
                "actor_reference": "owner",
                "recorded_at_us": BASE_US + 5_000,
                "audit_reference": AUDIT_REF,
            },
        )


def record_stop(holder: m1.Owned) -> None:
    with runtime_stop_writer(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ) as writer:
        writer.record_stop_intent(
            RunStopRequest(
                stop_request_id="stop-0001",
                run_id=RUN_ID,
                requested_at_us=BASE_US + 500,
                requested_by="core-operator",
                reason="operator.cancelled",
                audit_ref=AUDIT_REF,
            )
        )


class Injected(Exception):
    """An injected failure inside the one local transaction."""


# --- the migration and the record ------------------------------------------------------


def test_0102_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 102]
    assert [m.name for m in found] == ["0102_runtime_local_effect_and_task_record.sql"]
    assert applied_migrations(owned.connection)[102] == found[0].checksum


def test_the_settlement_path_is_closed_immutable_and_declared_by_core(
    seeded: m1.Owned,
) -> None:
    declare_external_task(seeded, 1)
    declare_task(seeded, 2)
    assert (
        read_effect_intent_settlement_path(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            effect_intent_id=l2a.iid(1),
        )
        == EXTERNALLY_DISPATCHED
    )
    assert (
        read_effect_intent_settlement_path(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            effect_intent_id=l2a.iid(2),
        )
        == LOCAL_SAME_DATABASE
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only|declared once"),
        a.guarded(seeded),
    ):
        seeded.connection.execute(
            f"UPDATE {INTENTS} SET settlement_path = 'local_same_database' "
            "WHERE workspace_id = ? AND effect_intent_id = ?",
            (WORKSPACE_ID, l2a.iid(1)),
        )
    assert (
        read_effect_intent_settlement_path(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            effect_intent_id=l2a.iid(1),
        )
        == EXTERNALLY_DISPATCHED
    )


def test_the_generic_declaration_cannot_choose_the_local_path(seeded: m1.Owned) -> None:
    """The generic seam takes no path argument and always declares the external one."""
    import inspect

    signature = inspect.signature(RuntimeWriter.declare_effect_intent)
    assert "settlement_path" not in signature.parameters
    declare_external_task(seeded, 1)
    assert (
        read_effect_intent_settlement_path(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            effect_intent_id=l2a.iid(1),
        )
        == EXTERNALLY_DISPATCHED
    )


def test_a_pre_0102_workspace_cannot_declare_or_store_a_local_task(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pre-0102.sqlite"
    a.materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(101):
        m1.bootstrap_and_migrate(path)
        holder = m1.take_ownership(path)
        try:
            l2a.seed(holder)
            declare_external_task(holder, 1)
            assert (
                read_effect_intent_settlement_path(
                    holder.connection,
                    workspace_id=WORKSPACE_ID,
                    effect_intent_id=l2a.iid(1),
                )
                == EXTERNALLY_DISPATCHED
            )
            with pytest.raises(StorageError, match="predates 0102"):
                declare_local_effect_intent(
                    holder.connection,
                    holder.identity,
                    workspace_id=WORKSPACE_ID,
                    fencing_generation=holder.generation,
                    intent=l2a.intent(
                        2,
                        effect_kind=TASK_CREATE_EFFECT_KIND,
                        request_digest=task_request_digest(),
                        target_key=WORKSPACE_TASK_DESTINATION,
                    ),
                )
            with pytest.raises(TaskRecordRefused, match="predates 0102"):
                create(holder, n=1)
            assert (
                holder.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (TASKS,),
                ).fetchone()
                is None
            )
        finally:
            holder.connection.close()


def test_a_created_task_holds_exactly_the_reviewed_record(seeded: m1.Owned) -> None:
    _envelope, result = create_ready(seeded)
    task = result.task
    assert result.replayed is False
    assert task.title == "Plan the launch"
    assert task.due.kind == DUE_DATE
    assert (task.due.date, task.due.time_zone, task.due.instant) == (
        "2026-11-20",
        "Australia/Sydney",
        None,
    )
    assert task.assignee.kind == ASSIGNEE_APPROVING_OWNER
    assert task.assignee_principal == "owner-attested-by-broker"
    assert task.created_at_us == NOW_US
    assert task.payload_digest == payload_digest(PAYLOAD)
    assert task.task_id.startswith("tsk-") and len(task.task_id) == 36
    assert all(character in "0123456789abcdef" for character in task.task_id[4:])
    assert task_rows(seeded) == [
        (
            WORKSPACE_ID,
            task.task_id,
            l2a.iid(1),
            "Plan the launch",
            DUE_DATE,
            "2026-11-20",
            None,
            "Australia/Sydney",
            ASSIGNEE_APPROVING_OWNER,
            "owner-attested-by-broker",
            NOW_US,
        )
    ]
    assert task.effect_intent_id == l2a.iid(1)
    assert (
        read_local_task(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            effect_intent_id=l2a.iid(1),
        )
        == task
    )
    assert count(seeded, TASKS) == 1
    assert count(seeded, AUDIT) == 0


def test_the_success_path_appends_the_issue_fact_receipt_and_applied_link(
    seeded: m1.Owned,
) -> None:
    envelope, result = create_ready(seeded)
    reviewed_digest = request_digest(envelope, PAYLOAD)
    issue_id = f"local-issue-{result.task.task_id[4:]}"
    applied_id = f"local-applied-{result.task.task_id[4:]}"
    assert settlements(seeded) == [(applied_id, "committed"), (issue_id, "unknown")]
    head_row = head(seeded)
    assert (head_row.outcome, head_row.effect_settlement_id) == ("committed", applied_id)
    receipt = seeded.connection.execute(
        f"SELECT effect_receipt_id, run_id, effect_intent_id, observed_at_us, "
        f"response_digest FROM {RECEIPTS} WHERE workspace_id = ? "
        "AND effect_intent_id = ?",
        (WORKSPACE_ID, l2a.iid(1)),
    ).fetchone()
    assert receipt is not None
    assert receipt[0] == f"receipt-{result.task.task_id}"
    assert receipt[1] == RUN_ID
    assert receipt[2] == l2a.iid(1)
    assert receipt[3] == NOW_US
    assert receipt[4] == reviewed_digest
    link = seeded.connection.execute(
        f"SELECT effect_reconciliation_id, source_effect_settlement_id, outcome, "
        f"effect_receipt_id, resulting_effect_settlement_id, reconciled_at_us, "
        f"reconciled_by FROM {RECONCILIATIONS} "
        "WHERE workspace_id = ? AND effect_intent_id = ?",
        (WORKSPACE_ID, l2a.iid(1)),
    ).fetchone()
    assert link == (
        f"local-link-{result.task.task_id[4:]}",
        issue_id,
        "APPLIED",
        f"receipt-{result.task.task_id}",
        applied_id,
        NOW_US,
        RECONCILED_BY,
    )
    # No dispatch audit row is written for a local effect, and no unknown is exposed.
    assert count(seeded, AUDIT) == 0
    assert [outcome for _, outcome in settlements(seeded)] == ["committed", "unknown"]
    assert head(seeded).outcome == "committed"


def test_the_local_transaction_makes_nothing_visible_before_its_one_commit(
    seeded: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    images: list[Path] = []
    l2a.hook_before_commit(
        monkeypatch, lambda: images.append(l2a.crash_image(seeded, tmp_path))
    )
    create(seeded)
    monkeypatch.undo()
    with closing(open_database(images[0], OpenMode.EPHEMERAL)) as disk:
        for table in (TASKS, SETTLEMENTS, RECEIPTS, RECONCILIATIONS):
            assert connection_count(disk, table) == 0
        assert (
            read_effect_head(
                disk, workspace_id=WORKSPACE_ID, effect_intent_id=l2a.iid(1)
            ).outcome
            is None
        )
    assert head(seeded).outcome == "committed"


@pytest.mark.parametrize(
    "stage",
    ["issue", "task", "receipt", "applied", "before_commit"],
)
def test_a_failure_after_every_write_rolls_everything_back(
    seeded: m1.Owned,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)

    def fail_after(real: Any) -> Any:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            real(*args, **kwargs)
            raise Injected(stage)

        return wrapper

    if stage == "issue":
        monkeypatch.setattr(
            RuntimeWriter, "_issue_effect", fail_after(RuntimeWriter._issue_effect)
        )
    elif stage == "task":
        import omnivia_core_runtime.service.local_task_record as module

        monkeypatch.setattr(module, "_insert_task", fail_after(module._insert_task))
    elif stage == "receipt":
        monkeypatch.setattr(
            RuntimeWriter,
            "retain_effect_receipt",
            fail_after(RuntimeWriter.retain_effect_receipt),
        )
    elif stage == "applied":
        monkeypatch.setattr(
            RuntimeWriter,
            "link_effect_applied",
            fail_after(RuntimeWriter.link_effect_applied),
        )
    else:
        l2a.hook_before_commit(monkeypatch, lambda: (_ for _ in ()).throw(Injected(stage)))

    with pytest.raises(Injected):
        create(seeded)
    monkeypatch.undo()
    assert_nothing_visible(seeded)
    assert settlements(seeded) == []
    # Nothing was consumed by the failure: the same action still creates exactly once.
    result = create(seeded)
    assert result.replayed is False
    assert count(seeded, TASKS) == 1


def test_the_same_intent_and_digest_replay_returns_the_existing_task(
    seeded: m1.Owned,
) -> None:
    envelope, first = create_ready(seeded)
    counts = (
        count(seeded, TASKS),
        count(seeded, SETTLEMENTS),
        count(seeded, RECEIPTS),
        count(seeded, RECONCILIATIONS),
    )
    replay = create(seeded, envelope=envelope, core_now_us=NOW_US + 1_000)
    assert replay.replayed is True
    assert replay.task == first.task
    assert count(seeded, TASKS) == counts[0]
    assert count(seeded, SETTLEMENTS) == counts[1]
    assert count(seeded, RECEIPTS) == counts[2]
    assert count(seeded, RECONCILIATIONS) == counts[3]


def test_a_different_digest_for_the_same_intent_is_a_conflict(
    seeded: m1.Owned,
) -> None:
    reviewed_digest = declare_task(seeded)
    ask_and_approve(seeded, reviewed_digest)
    with pytest.raises(TaskRecordRefused, match="conflict"):
        create(seeded, payload=OTHER_PAYLOAD)
    assert_nothing_visible(seeded)


def test_a_committed_task_cannot_be_created_twice(seeded: m1.Owned) -> None:
    _, first = create_ready(seeded)
    with (
        pytest.raises(sqlite3.IntegrityError, match="at most one Core-local task"),
        a.guarded(seeded),
    ):
        a.l2a.insert(
            seeded,
            TASKS,
            raw_task_row(
                task_id="tsk-" + "b" * 32,
                title=first.task.title,
            ),
        )
    assert count(seeded, TASKS) == 1


@pytest.mark.parametrize("statement", ["UPDATE {} SET title = title", "DELETE FROM {}"])
def test_the_task_record_is_append_only(seeded: m1.Owned, statement: str) -> None:
    create_ready(seeded)
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
        a.guarded(seeded),
    ):
        seeded.connection.execute(statement.format(TASKS))
    assert count(seeded, TASKS) == 1


def test_an_unguarded_insert_is_refused(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    close_guard(seeded.connection)
    with (
        authorised(seeded.connection, mutations=True),
        pytest.raises(sqlite3.DatabaseError, match=f"unguarded INSERT on {TASKS}"),
    ):
        a.l2a.insert(seeded, TASKS, raw_task_row())
    assert count(seeded, TASKS) == 0


# --- the migration-level record guards ------------------------------------------------


def test_a_task_insert_before_its_issue_fact_is_refused(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with (
        pytest.raises(sqlite3.IntegrityError, match="one unknown issue fact"),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, TASKS, raw_task_row())
    assert count(seeded, TASKS) == 0


def test_a_local_task_create_cannot_be_issued_without_its_approval_binding(
    seeded: m1.Owned,
) -> None:
    """0103: the first local `unknown` settlement needs the 0092 approval binding."""
    declare_task(seeded)  # declared, never requested or approved
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="local_same_database issue requires its approval binding",
        ),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
    assert settlements(seeded) == []
    assert count(seeded, TASKS) == 0


def test_the_local_composite_refuses_an_unbound_allowlisted_intent(
    seeded: m1.Owned,
) -> None:
    """The Python seam refuses before the transaction, not only at the schema."""
    declare_task(seeded)
    with pytest.raises(StorageError, match="requires its approval binding"):
        record_local_effect(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            receipt=l2a.receipt(1),
            issue_settlement_id="issue-0001",
            effect_settlement_id="commit-0001",
            effect_reconciliation_id="reconcile-0001",
            applied_at_us=NOW_US,
            reconciled_by="test",
            audit_ref=AUDIT_REF,
            before_issue=lambda candidate: None,
            local_write=lambda candidate: None,
        )
    assert settlements(seeded) == []


def test_the_local_composite_requires_its_recheck_and_local_write(
    seeded: m1.Owned,
) -> None:
    """An allowlisted local kind cannot be committed through the bare composite."""
    reviewed_digest = declare_task(seeded)
    ask_and_approve(seeded, reviewed_digest)
    with pytest.raises(StorageError, match="requires its issue recheck and local write"):
        record_local_effect(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            receipt=l2a.receipt(1),
            issue_settlement_id="issue-0001",
            effect_settlement_id="commit-0001",
            effect_reconciliation_id="reconcile-0001",
            applied_at_us=NOW_US,
            reconciled_by="test",
            audit_ref=AUDIT_REF,
        )
    assert settlements(seeded) == []


def test_a_local_task_create_cannot_be_committed_without_its_task_and_receipt(
    seeded: m1.Owned,
) -> None:
    """0103: `committed` needs the task row and the receipt, in the writer's order."""
    reviewed_digest = declare_task(seeded)
    ask_and_approve(seeded, reviewed_digest)
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="task.create effect commits only with its task and receipt",
        ),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
        a.l2a.insert(seeded, RECEIPTS, raw_receipt_row())
        a.l2a.insert(seeded, SETTLEMENTS, raw_committed_row())
    assert settlements(seeded) == []
    assert count(seeded, RECEIPTS) == 0
    assert count(seeded, TASKS) == 0


def test_a_task_for_an_external_intent_is_refused(seeded: m1.Owned) -> None:
    content_digest = declare_external_task(seeded)
    ask_and_approve(seeded, content_digest)
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="task.create intent on the local settlement path"
        ),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, TASKS, raw_task_row())
    assert count(seeded, TASKS) == 0


def test_an_approving_owner_task_binds_the_decision_principal(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with (
        pytest.raises(sqlite3.IntegrityError, match="binds the principal"),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
        a.l2a.insert(
            seeded,
            TASKS,
            raw_task_row(
                assignee_kind=ASSIGNEE_APPROVING_OWNER,
                assignee_principal="someone-else",
            ),
        )
    assert count(seeded, TASKS) == 0


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"title": "line\nbreak"}, id="title_newline"),
        pytest.param({"title": "x" * 257}, id="title_257_bytes"),
        pytest.param(
            {"due_kind": DUE_DATE, "due_date": "2026-11-20", "due_time_zone": None},
            id="date_without_zone",
        ),
        pytest.param(
            {"due_kind": DUE_NONE, "due_date": "2026-11-20"}, id="none_with_date"
        ),
        pytest.param(
            {
                "assignee_kind": ASSIGNEE_UNASSIGNED,
                "assignee_principal": "owner-attested-by-broker",
            },
            id="unassigned_with_principal",
        ),
        pytest.param(
            {"due_kind": DUE_DATE_TIME, "due_instant": "2026-11-20T00:00:00Z"},
            id="date_time_without_zone",
        ),
    ],
)
def test_the_stored_record_shape_is_refused_by_the_database(
    seeded: m1.Owned, overrides: dict[str, Any]
) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with pytest.raises(sqlite3.IntegrityError), a.guarded(seeded):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
        a.l2a.insert(seeded, TASKS, raw_task_row(**overrides))
    assert count(seeded, TASKS) == 0


# --- the validator --------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE},
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            },
            id="none_unassigned",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {
                    "kind": DUE_DATE,
                    "date": "2026-02-28",
                    "timeZone": "Etc/GMT+5",
                },
                "assignee": {"kind": ASSIGNEE_APPROVING_OWNER},
            },
            id="date_approving_owner",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {
                    "kind": DUE_DATE_TIME,
                    "instant": "2026-03-08T07:30:00Z",
                    "timeZone": "America/New_York",
                },
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            },
            id="date_time_zone",
        ),
    ],
)
def test_the_closed_payload_shapes_decode(payload: dict[str, Any]) -> None:
    assert decode_task_content(payload).title == "Plan"


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param({}, "exactly", id="missing_all"),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE},
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
                "description": "extra",
            },
            "exactly",
            id="extra_payload_field",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE, "date": "2026-02-28"},
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            },
            "exactly",
            id="mixed_due_shape",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {
                    "kind": DUE_DATE,
                    "date": "2026-02-28",
                    "timeZone": "UTC",
                    "instant": "2026-02-28T00:00:00Z",
                },
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            },
            "exactly",
            id="date_plus_instant",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE},
                "assignee": {
                    "kind": ASSIGNEE_APPROVING_OWNER,
                    "displayName": "Alice",
                },
            },
            "exactly",
            id="display_name_assignee",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE},
                "assignee": {"kind": ASSIGNEE_APPROVING_OWNER, "principal": "alice"},
            },
            "exactly",
            id="principal_assignee",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": "sometime"},
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            },
            "due kind",
            id="free_text_due",
        ),
        pytest.param(
            {
                "title": "Plan",
                "due": {"kind": DUE_NONE},
                "assignee": {"kind": "whoever"},
            },
            "assignee kind",
            id="free_text_assignee",
        ),
    ],
)
def test_extra_missing_and_mixed_shapes_are_refused(
    payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(TaskRecordRefused, match=message):
        decode_task_content(payload)


@pytest.mark.parametrize(
    "title",
    [
        pytest.param("  Plan  ", id="trims"),
        pytest.param("é" * 128, id="256_multibyte_bytes"),
        pytest.param("x" * 256, id="256_bytes"),
        pytest.param("e\u0301", id="nfc_normalised"),
    ],
)
def test_title_bounds_accept_the_reviewed_forms(title: str) -> None:
    content = decode_task_content(
        {
            "title": title,
            "due": {"kind": DUE_NONE},
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )
    assert content.title == unicodedata_normalize(content.title)


def unicodedata_normalize(value: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFC", value.strip())


def test_a_nfc_and_trim_equivalent_title_has_one_digest() -> None:
    base = {
        "title": "Café",
        "due": {"kind": DUE_NONE},
        "assignee": {"kind": ASSIGNEE_UNASSIGNED},
    }
    decomposed = {
        "title": "  Cafe\u0301  ",
        "due": {"kind": DUE_NONE},
        "assignee": {"kind": ASSIGNEE_UNASSIGNED},
    }
    assert payload_digest(base) == payload_digest(decomposed)


@pytest.mark.parametrize(
    "title, message",
    [
        pytest.param("", "1-256", id="empty"),
        pytest.param("   ", "1-256", id="whitespace_only"),
        pytest.param("x" * 257, "1-256", id="257_bytes"),
        pytest.param("é" * 129, "1-256", id="258_multibyte_bytes"),
        pytest.param("\x00hidden", "control character", id="nul"),
        pytest.param("bell\x07", "control character", id="bell"),
        pytest.param("unit\x1fseparator", "control character", id="unit_separator"),
        pytest.param("del\x7f", "control character", id="del"),
        pytest.param("next\x85line", "control character", id="c1"),
        pytest.param("two\nlines", "control character", id="newline"),
        pytest.param("carriage\rreturn", "control character", id="carriage_return"),
        pytest.param("\ud800", "not valid UTF-8", id="lone_surrogate"),
    ],
)
def test_title_bounds_refuse_everything_else(title: str, message: str) -> None:
    with pytest.raises(TaskRecordRefused, match=message):
        decode_task_content(
            {
                "title": title,
                "due": {"kind": DUE_NONE},
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            }
        )


@pytest.mark.parametrize(
    "due, message",
    [
        pytest.param(
            {"kind": DUE_DATE, "date": "2026-02-30", "timeZone": "UTC"},
            "real calendar date",
            id="nonexistent_february_30",
        ),
        pytest.param(
            {"kind": DUE_DATE, "date": "2026-13-01", "timeZone": "UTC"},
            "real calendar date",
            id="month_13",
        ),
        pytest.param(
            {"kind": DUE_DATE, "date": "2026-11-2", "timeZone": "UTC"},
            "YYYY-MM-DD",
            id="short_date",
        ),
        pytest.param(
            {"kind": DUE_DATE, "date": "2026-11-20", "timeZone": "Mars/Olympus"},
            "IANA zone",
            id="unknown_zone",
        ),
        pytest.param(
            {"kind": DUE_DATE, "date": "2026-11-20", "timeZone": "+11:00"},
            "IANA zone",
            id="fixed_offset_is_not_a_zone",
        ),
        pytest.param(
            {
                "kind": DUE_DATE_TIME,
                "instant": "2026-02-30T00:00:00Z",
                "timeZone": "UTC",
            },
            "real RFC3339 instant",
            id="nonexistent_instant_date",
        ),
        pytest.param(
            {
                "kind": DUE_DATE_TIME,
                "instant": "2026-03-08T07:30:00",
                "timeZone": "UTC",
            },
            "RFC3339 instant with an offset",
            id="no_offset",
        ),
        pytest.param(
            {
                "kind": DUE_DATE_TIME,
                "instant": "not-an-instant",
                "timeZone": "UTC",
            },
            "RFC3339 instant with an offset",
            id="free_text_instant",
        ),
        pytest.param(
            {
                "kind": DUE_DATE_TIME,
                "instant": "2026-03-08T07:30:00Z",
                "timeZone": "America/New_York",
                "date": "2026-03-08",
            },
            "exactly",
            id="date_time_plus_date",
        ),
        pytest.param(
            {"kind": DUE_NONE, "timeZone": "UTC"},
            "exactly",
            id="none_with_zone",
        ),
    ],
)
def test_due_refuses_invalid_dates_zones_and_instants(
    due: dict[str, Any], message: str
) -> None:
    with pytest.raises(TaskRecordRefused, match=message):
        decode_task_content(
            {
                "title": "Plan",
                "due": due,
                "assignee": {"kind": ASSIGNEE_UNASSIGNED},
            }
        )


def test_a_date_preserves_calendar_meaning_and_its_zone() -> None:
    """A date-only task is never coerced to midnight UTC, including across DST."""
    content = decode_task_content(
        {
            "title": "Plan",
            "due": {
                "kind": DUE_DATE,
                "date": "2026-03-08",
                "timeZone": "America/New_York",
            },
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )
    assert content.due.to_wire() == {
        "kind": DUE_DATE,
        "date": "2026-03-08",
        "timeZone": "America/New_York",
    }
    assert content.due.instant is None


def test_a_date_time_instant_is_canonical_and_keeps_its_reviewed_zone() -> None:
    """The instant is absolute; the zone is reviewed presentation and DST context."""
    spring_forward_gap_expression = decode_task_content(
        {
            "title": "Plan",
            "due": {
                "kind": DUE_DATE_TIME,
                "instant": "2026-03-08T07:30:00Z",
                "timeZone": "America/New_York",
            },
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )
    assert spring_forward_gap_expression.due.instant == "2026-03-08T07:30:00Z"
    repeated_hour = decode_task_content(
        {
            "title": "Plan",
            "due": {
                "kind": DUE_DATE_TIME,
                "instant": "2026-11-01T05:30:00+00:00",
                "timeZone": "America/New_York",
            },
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )
    assert repeated_hour.due.instant == "2026-11-01T05:30:00Z"
    assert repeated_hour.due.time_zone == "America/New_York"
    # The same instant reviewed with a different zone is different reviewed content.
    sydney = decode_task_content(
        {
            "title": "Plan",
            "due": {
                "kind": DUE_DATE_TIME,
                "instant": "2026-03-08T07:30:00Z",
                "timeZone": "Australia/Sydney",
            },
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )
    assert payload_digest(
        {
            "title": "Plan",
            "due": spring_forward_gap_expression.due.to_wire(),
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    ) != payload_digest(
        {
            "title": "Plan",
            "due": sydney.due.to_wire(),
            "assignee": {"kind": ASSIGNEE_UNASSIGNED},
        }
    )


def test_the_assignment_kind_is_covered_by_the_digest() -> None:
    unassigned = {
        "title": "Plan",
        "due": {"kind": DUE_NONE},
        "assignee": {"kind": ASSIGNEE_UNASSIGNED},
    }
    approving = {
        "title": "Plan",
        "due": {"kind": DUE_NONE},
        "assignee": {"kind": ASSIGNEE_APPROVING_OWNER},
    }
    assert payload_digest(unassigned) != payload_digest(approving)


# --- the packet 5.2.2 envelope digest (refute F6) -------------------------------------


def test_the_packet_worked_example_digests_are_reproduced() -> None:
    """The lane's digests are the packet's, over the packet's canonical bytes."""
    content = decode_task_content(PACKET_PAYLOAD)
    assert (
        to_canonical_json(
            {
                "assignee": content.assignee.to_wire(),
                "due": content.due.to_wire(),
                "title": content.title,
            }
        )
        == PACKET_PAYLOAD_CANONICAL
    )
    assert payload_digest(PACKET_PAYLOAD) == PACKET_PAYLOAD_DIGEST
    reviewed = decode_reviewed_envelope(PACKET_ENVELOPE)
    assert (
        to_canonical_json(
            {
                "conversationId": reviewed.conversation_id,
                "effectKind": reviewed.effect_kind,
                "payloadDigest": reviewed.payload_digest,
                "proposalId": reviewed.proposal_id,
                "revision": reviewed.revision,
                "targetRef": reviewed.target_ref,
                "targetRevision": reviewed.target_revision,
                "workspaceId": reviewed.workspace_id,
            }
        )
        == PACKET_ENVELOPE_CANONICAL
    )
    stored = request_digest(PACKET_ENVELOPE, PACKET_PAYLOAD)
    assert stored == "sha256:" + PACKET_REQUEST_DIGEST
    assert len(stored) == 71


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"proposalId": "prop:fixture-2"}, id="proposal_identity"),
        pytest.param({"revision": 2}, id="revision"),
        pytest.param({"conversationId": "conv:fixture-2"}, id="conversation"),
        pytest.param({"payloadDigest": "b" * 64}, id="payload_digest"),
        pytest.param(
            {
                "targetRef": "workspace-task-store-other",
            },
            id="target_ref_outside_the_destination_token",
        ),
    ],
)
def test_an_envelope_identity_change_changes_the_request_digest(
    overrides: dict[str, Any],
) -> None:
    envelope = dict(PACKET_ENVELOPE)
    envelope.update(overrides)
    if overrides.get("payloadDigest") is not None:
        # A digest names different content; the reviewed revision is refused, not re-hashed.
        with pytest.raises(TaskRecordRefused, match="does not match the reviewed payload"):
            request_digest(envelope, PACKET_PAYLOAD)
        return
    if "targetRef" in overrides:
        with pytest.raises(TaskRecordRefused, match="fixed Workspace-local destination"):
            request_digest(envelope, PACKET_PAYLOAD)
        return
    assert request_digest(envelope, PACKET_PAYLOAD) != (
        "sha256:" + PACKET_REQUEST_DIGEST
    )


def test_a_changed_payload_changes_the_request_digest() -> None:
    edited = dict(PACKET_PAYLOAD)
    edited["title"] = "Draft synthetic fixture, edited"
    assert payload_digest(edited) != PACKET_PAYLOAD_DIGEST
    envelope = dict(PACKET_ENVELOPE)
    envelope["payloadDigest"] = payload_digest(edited)
    assert request_digest(envelope, edited) != "sha256:" + PACKET_REQUEST_DIGEST


def test_a_request_digest_is_never_a_task_content_digest() -> None:
    """The 71-character stored form is the envelope digest, not the 64-hex payload one."""
    stored = request_digest(PACKET_ENVELOPE, PACKET_PAYLOAD)
    assert stored.startswith("sha256:")
    assert len(stored) == 71
    assert stored != "sha256:" + PACKET_PAYLOAD_DIGEST


@pytest.mark.parametrize(
    "envelope, message",
    [
        pytest.param(
            {k: v for k, v in PACKET_ENVELOPE.items() if k != "revision"},
            "exactly",
            id="missing_member",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "approvalId": "apr-0001"}, "exactly", id="extra_member"
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "effectKind": "memory.write"},
            "not a task.create revision",
            id="other_effect_kind",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "payloadDigest": "A" * 64},
            "closed form",
            id="uppercase_payload_digest",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "payloadDigest": "a" * 63},
            "closed form",
            id="short_payload_digest",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "proposalId": "fixture-1"},
            "prop: identity",
            id="proposal_without_prefix",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "revision": 0}, "1..2147483647", id="revision_zero"
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "revision": True}, "1..2147483647", id="revision_bool"
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "targetRevision": "rev-1"},
            "no external target revision",
            id="non_null_target_revision",
        ),
        pytest.param(
            {**PACKET_ENVELOPE, "targetRef": "https://provider.example"},
            "fixed Workspace-local destination",
            id="external_target",
        ),
    ],
)
def test_the_reviewed_envelope_has_an_exact_closed_shape(
    envelope: dict[str, Any], message: str
) -> None:
    with pytest.raises(TaskRecordRefused, match=message):
        decode_reviewed_envelope(envelope)


def test_the_row_target_is_the_destination_token_and_content_is_digest_bound(
    seeded: m1.Owned,
) -> None:
    """Refute F8: the target key is the destination, not the reviewed content."""
    envelope, result = create_ready(seeded)
    intent = read_effect_intent(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=l2a.iid(1)
    )
    assert intent is not None
    assert intent.target_key == WORKSPACE_TASK_DESTINATION
    assert envelope["targetRef"] == WORKSPACE_TASK_DESTINATION
    before = task_rows(seeded)
    with pytest.raises(TaskRecordRefused, match="conflict"):
        create(seeded, payload=OTHER_PAYLOAD)
    assert task_rows(seeded) == before
    intent = read_effect_intent(
        seeded.connection, workspace_id=WORKSPACE_ID, effect_intent_id=l2a.iid(1)
    )
    assert intent is not None and intent.target_key == WORKSPACE_TASK_DESTINATION
    assert result.task.payload_digest == payload_digest(PAYLOAD)


def test_a_reviewed_envelope_from_another_workspace_is_refused(
    seeded: m1.Owned,
) -> None:
    reviewed_digest = declare_task(seeded)
    ask_and_approve(seeded, reviewed_digest)
    other = dict(task_envelope())
    other["workspaceId"] = "ws:another-workspace"
    with pytest.raises(TaskRecordRefused, match="another workspace"):
        create(seeded, envelope=other)
    assert_nothing_visible(seeded)


def test_a_governed_action_approval_with_a_null_expiry_is_refused(
    seeded: m1.Owned,
) -> None:
    """Refute F7: a null expiry is non-issuable and refused at the approval seam."""
    reviewed_digest = declare_task(seeded)
    with pytest.raises(ContractSemanticError, match="states expires_at"):
        a.ask(seeded, 1, request_digest=reviewed_digest, expires_at=None)
    assert (
        seeded.connection.execute(
            "SELECT COUNT(*) FROM omnivia_runtime_approvals"
        ).fetchone()[0]
        == 0
    )
    assert settlements(seeded) == []


# --- the assignment binding -----------------------------------------------------------


def test_unassigned_is_valid_even_with_no_approval_decision(seeded: m1.Owned) -> None:
    assert (
        resolve_task_assignee(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            approval_id="apr-0001",
            assignee=TaskAssignee(ASSIGNEE_UNASSIGNED),
        )
        is None
    )


def test_approving_owner_refuses_when_the_principal_cannot_be_bound(
    seeded: m1.Owned,
) -> None:
    """A pending approval has no `decided_by` fact, so the option is refused."""
    reviewed_digest = declare_task(seeded)
    a.ask(seeded, 1, request_digest=reviewed_digest, target_key=WORKSPACE_TASK_DESTINATION)
    with pytest.raises(TaskRecordRefused, match="cannot be bound"):
        resolve_task_assignee(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            approval_id="apr-0001",
            assignee=TaskAssignee(ASSIGNEE_APPROVING_OWNER),
        )


def test_approving_owner_binds_the_decision_principal(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest, decided_by="owner-principal-2")
    assert (
        resolve_task_assignee(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            approval_id="apr-0001",
            assignee=TaskAssignee(ASSIGNEE_APPROVING_OWNER),
        )
        == "owner-principal-2"
    )
    result = create(seeded)
    assert result.task.assignee_principal == "owner-principal-2"


# --- the refusal set ------------------------------------------------------------------


def test_a_pending_approval_creates_nothing(seeded: m1.Owned) -> None:
    reviewed_digest = declare_task(seeded)
    a.ask(seeded, 1, request_digest=reviewed_digest, target_key=WORKSPACE_TASK_DESTINATION)
    with pytest.raises(TaskRecordRefused, match="not been approved"):
        create(seeded)
    assert_nothing_visible(seeded)
    assert settlements(seeded) == []


def test_a_missing_approval_creates_nothing(seeded: m1.Owned) -> None:
    """No binding exists at all: the composite refuses before it opens a transaction."""
    declare_task(seeded)
    with pytest.raises(StorageError, match="requires its approval binding"):
        create(seeded)
    assert_nothing_visible(seeded)


def test_a_declined_approval_creates_nothing(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest, decision="rejected")
    with pytest.raises(TaskRecordRefused, match="not been approved"):
        create(seeded)
    # The decline itself is the durable not-committed answer; the create adds nothing.
    assert [outcome for _, outcome in settlements(seeded)] == ["not_committed"]
    assert count(seeded, TASKS) == 0
    assert count(seeded, RECEIPTS) == 0
    assert count(seeded, RECONCILIATIONS) == 0
    assert head(seeded).outcome == "not_committed"
    assert not seeded.connection.in_transaction


def test_an_approval_expired_at_issue_time_creates_nothing(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with pytest.raises(TaskRecordRefused, match="expired at issue time"):
        create(seeded, core_now_us=BASE_US + 600_000_000)
    assert_nothing_visible(seeded)


def test_a_revoked_approval_creates_nothing(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    raw_lifecycle(seeded, content_digest)
    with pytest.raises(TaskRecordRefused, match="lifecycle fact"):
        create(seeded)
    assert_nothing_visible(seeded)
    assert settlements(seeded) == []


def test_an_unsettled_stop_creates_nothing(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    record_stop(seeded)
    with pytest.raises(TaskRecordRefused, match="unsettled stop"):
        create(seeded)
    assert_nothing_visible(seeded)
    assert settlements(seeded) == []


def test_an_approval_bound_to_another_action_creates_nothing(seeded: m1.Owned) -> None:
    first_digest = declare_task(seeded, 1)
    # Intent 1 needs its own (still pending) binding so the composite opens its
    # transaction; the approval handed to the create is the one bound to intent 2.
    a.ask(seeded, 1, request_digest=first_digest, target_key=WORKSPACE_TASK_DESTINATION)
    other_target = "task-store:other"
    other_digest = declare_task(seeded, 2, target_key=other_target)
    a.ask(seeded, 2, request_digest=other_digest, target_key=other_target)
    a.broker_decides(
        seeded,
        a.broker_decision(2, request_digest=other_digest, target_key=other_target),
    )
    with pytest.raises(TaskRecordRefused, match="not bound to this exact reviewed action"):
        create(seeded, n=1, approval_id="apr-0002")
    assert_nothing_visible(seeded)


def test_the_local_allowlist_is_task_create_only(seeded: m1.Owned) -> None:
    assert LOCAL_EFFECT_KINDS == frozenset({TASK_CREATE_EFFECT_KIND})
    with pytest.raises(StorageError, match="confined to the allowlisted effect kinds"):
        declare_local_effect_intent(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            intent=l2a.intent(
                1,
                effect_kind="memory.write",
                request_digest=task_request_digest(),
                target_key=WORKSPACE_TASK_DESTINATION,
            ),
        )
    assert count(seeded, INTENTS) == 0


def test_an_external_effect_kind_cannot_be_declared_local(seeded: m1.Owned) -> None:
    """The decisive F5 case: another kind never acquires the local path."""
    for kind in ("memory.write", "calendar.event.create", "task.other"):
        with pytest.raises(StorageError, match="confined to the allowlisted effect kinds"):
            declare_local_effect_intent(
                seeded.connection,
                seeded.identity,
                workspace_id=WORKSPACE_ID,
                fencing_generation=seeded.generation,
                intent=l2a.intent(
                    1,
                    effect_kind=kind,
                    request_digest=task_request_digest(),
                    target_key=WORKSPACE_TASK_DESTINATION,
                ),
            )
    assert count(seeded, INTENTS) == 0


def test_the_local_writer_refuses_an_intent_of_another_effect_kind(
    seeded: m1.Owned,
) -> None:
    raw_local_intent(seeded, 1, effect_kind="memory.write")
    with pytest.raises(TaskRecordRefused, match="not a task.create effect"):
        create(seeded)
    assert_nothing_visible(seeded)


def test_the_issue_trigger_refuses_a_local_intent_outside_the_allowlist(
    seeded: m1.Owned,
) -> None:
    raw_local_intent(seeded, 1, effect_kind="memory.write")
    # Bind and approve it so the 0103 approval guard passes and the 0102 allowlist
    # refusal is the one under test.
    a.ask(seeded, 1, request_digest=RAW_DIGEST, target_key=WORKSPACE_TASK_DESTINATION)
    a.broker_decides(
        seeded,
        a.broker_decision(
            1, request_digest=RAW_DIGEST, target_key=WORKSPACE_TASK_DESTINATION
        ),
    )
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="only task.create is issued on the local_same_database path",
        ),
        a.guarded(seeded),
    ):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
    assert settlements(seeded) == []


def test_a_caller_transaction_is_refused(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    seeded.connection.execute("BEGIN")
    try:
        with pytest.raises(TaskRecordRefused, match="own fenced transaction"):
            create(seeded)
    finally:
        seeded.connection.execute("ROLLBACK")
    assert_nothing_visible(seeded)


def test_a_stale_fencing_generation_writes_nothing(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with pytest.raises(StaleGeneration):
        create(seeded, fencing_generation=seeded.generation + 1)
    assert_nothing_visible(seeded)


# --- the settlement-path successor control --------------------------------------------


def test_a_local_intent_cannot_be_issued_outside_the_local_path(
    seeded: m1.Owned,
) -> None:
    declare_task(seeded)
    with pytest.raises(StorageError, match="local-effect writer"):
        issue_effect(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            effect_intent_id=l2a.iid(1),
            effect_settlement_id="issue-0001",
            issued_at_us=NOW_US,
            audit_ref=AUDIT_REF,
        )
    assert settlements(seeded) == []


def test_an_external_intent_cannot_claim_the_local_path(seeded: m1.Owned) -> None:
    declare_external_task(seeded)
    with pytest.raises(StorageError, match="externally_dispatched"):
        record_local_effect(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            receipt=l2a.receipt(1),
            issue_settlement_id="issue-0001",
            effect_settlement_id="commit-0001",
            effect_reconciliation_id="link-0001",
            applied_at_us=NOW_US,
            reconciled_by="test",
            audit_ref=AUDIT_REF,
        )
    assert settlements(seeded) == []
    assert count(seeded, RECEIPTS) == 0


def test_an_external_approved_action_still_requires_its_allowed_audit(
    seeded: m1.Owned,
) -> None:
    """Migration 0101's rule binds externally dispatched intents unchanged."""
    content_digest = declare_external_task(seeded)
    ask_and_approve(seeded, content_digest)
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE):
        issue_effect(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            effect_intent_id=l2a.iid(1),
            effect_settlement_id="issue-0001",
            issued_at_us=NOW_US,
            audit_ref=AUDIT_REF,
        )
    assert settlements(seeded) == []
    with pytest.raises(sqlite3.IntegrityError, match=ISSUE_RULE), a.guarded(seeded):
        a.l2a.insert(seeded, SETTLEMENTS, raw_settlement_row())
    assert settlements(seeded) == []
    assert count(seeded, TASKS) == 0


def test_an_external_approved_action_issues_with_its_allowed_audit(
    seeded: m1.Owned,
) -> None:
    """The successor control did not weaken the external path: it still works with its row."""
    content_digest = declare_external_task(seeded)
    ask_and_approve(seeded, content_digest)
    d.raw_insert(
        seeded,
        effect_intent_id=l2a.iid(1),
        request_digest=content_digest,
        target_key=WORKSPACE_TASK_DESTINATION,
        effect_kind=TASK_CREATE_EFFECT_KIND,
        capability_id="memory.read",
    )
    issue_effect(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        effect_intent_id=l2a.iid(1),
        effect_settlement_id="issue-0001",
        issued_at_us=NOW_US,
        audit_ref=AUDIT_REF,
    )
    assert settlements(seeded) == [("issue-0001", "unknown")]
    assert count(seeded, AUDIT) == 1


def test_a_local_intent_cannot_carry_a_dispatch_audit(seeded: m1.Owned) -> None:
    content_digest = declare_task(seeded)
    ask_and_approve(seeded, content_digest)
    with pytest.raises(
        sqlite3.IntegrityError, match="local_same_database intent has no dispatch audit"
    ):
        d.raw_insert(
            seeded,
            effect_intent_id=l2a.iid(1),
            request_digest=content_digest,
            target_key=WORKSPACE_TASK_DESTINATION,
            effect_kind=TASK_CREATE_EFFECT_KIND,
            capability_id="memory.read",
        )
    assert count(seeded, AUDIT) == 0
    assert count(seeded, TASKS) == 0
