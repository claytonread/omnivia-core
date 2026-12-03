"""The one shared workspace execution slot: Chat B2 and the deterministic summary.

Real governed scratch databases throughout. The slot is an inactive prerequisite: these
tests prove its durable, fenced, append-only enforcement, not production activation.
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_b2_run_dispatch_reservation as d
import test_chat_request_manifest as base
import test_chat_text_transport_migration as t34
import test_summary_producer_b2_harness as h
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.ownership.fencing import StaleGeneration, fenced_transaction
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_run_dispatch import (
    REASON_WORKSPACE_SLOT_OCCUPIED,
    REASON_WORKSPACE_SLOT_RELEASED,
    B2RunDispatchRefused,
)
from omnivia_core_runtime.service.chat_run_lifecycle import record_run_terminal
from omnivia_core_runtime.service.chat_turn_run_admission import (
    link_attempt_to_run_once,
)
from omnivia_core_runtime.service.summary_runtime_worker import SummaryRuntimeWorker
from omnivia_core_runtime.service.workspace_summary_workflow import (
    workspace_summary_policy_digest,
)
from omnivia_core_runtime.storage import b2_run_dispatch as dispatch_rows
from omnivia_core_runtime.storage import workspace_execution_slots as slots
from omnivia_core_runtime.storage.connection import OpenMode, open_database
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = h.WS
B2_POLICY = f"sha256:{B2_PILOT_V1.digest()}"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


# --- helpers ---------------------------------------------------------------------------


def fenced(holder: m1.Owned) -> Any:
    return fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation
    )


def seed_chat(holder: m1.Owned) -> str:
    """One admitted Chat generation with a running attempt linked to its Run."""
    base.seed_conversation_and_queue(holder)
    base.claim_queued_generation(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        queued_submission_id=base.QUEUE_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
        lease_owner=base.LEASE_OWNER,
        now_us=base.BASE_US + 20,
    )
    with base.writer(holder):
        link_attempt_to_run_once(
            holder.connection,
            workspace_id=WS,
            generation_job_id=base.JOB_ID,
            generation_attempt_id=base.ATTEMPT_ID,
            turn_id=None,
            linked_at_us=base.BASE_US + 21,
        )
    return d._run_id(holder)


def summary_claim(holder: m1.Owned, tmp_path: Path) -> tuple[Any, str, Any, Any]:
    return h.claimed(holder, tmp_path)


def held(holder: m1.Owned) -> tuple[str, str] | None:
    slot = slots.read_active_slot(holder.connection, workspace_id=WS)
    return None if slot is None else (slot.run_id, slot.workload_kind)


def released(holder: m1.Owned, run_id: str) -> str | None:
    release = slots.read_release(holder.connection, workspace_id=WS, run_id=run_id)
    return None if release is None else release.release_reason


def entries(holder: m1.Owned, run_id: str) -> tuple[int, int | None]:
    (count,) = holder.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workspace_execution_entries WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    return int(count), slots.unexited_entries(holder.connection, workspace_id=WS, run_id=run_id)


def release_summary(holder: m1.Owned, *, at_us: int | None = None) -> bool:
    return shared.release_settled_summary_slot(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        released_at_us=at_us if at_us is not None else base.BASE_US,
    )


def direct_release(
    holder: m1.Owned, run_id: str, reason: str, *, at_us: int = base.BASE_US + 2000
) -> None:
    """The same owner, fenced, writing a release straight to the table."""
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation
    ):
        slots.append_release(
            holder.connection,
            slots.SlotRelease(
                workspace_id=WS,
                run_id=run_id,
                release_reason=reason,
                released_at_us=at_us,
                released_by_service_instance_id=holder.identity.service_instance_id,
                released_under_generation=holder.generation,
            ),
        )


def reconcile_0095(holder: m1.Owned, run_id: str) -> None:
    """What a future Chat exposure reconciliation would record in 0095."""
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation
    ):
        holder.connection.execute(
            "INSERT INTO omnivia_b2_run_dispatch_slot_releases (workspace_id, "
            "workflow_run_id, release_reason, released_at_us, schema_version) "
            "VALUES (?, ?, 'exposure_reconciled', ?, 1)",
            (WS, run_id, base.BASE_US + 1000),
        )


def release_chat(holder: m1.Owned, run_id: str) -> bool:
    return shared.release_reconciled_chat_slot(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        run_id=run_id,
        released_at_us=base.BASE_US + 2000,
    )


def worker(holder: m1.Owned, tmp_path: Path, **overrides: Any) -> SummaryRuntimeWorker:
    return replace(h.summary_worker(holder, tmp_path), **overrides)


# --- competition -----------------------------------------------------------------------


def test_chat_holding_the_slot_refuses_summary_before_any_effect(
    owned: m1.Owned, tmp_path: Path
) -> None:
    chat_run = seed_chat(owned)
    assert d._prepare(owned).newly_reserved is True
    _, run_id, _, claim = summary_claim(owned, tmp_path)

    with pytest.raises(driver.SummaryProducerRefused, match="^workspace_slot_occupied$"):
        h.redispatch(owned, claim, tmp_path, summariser=h.forbidden)

    assert held(owned) == (chat_run, slots.WORKLOAD_CHAT_B2)
    assert entries(owned, run_id) == (0, None)
    assert h.no_effect(owned.connection, tmp_path)


def test_summary_holding_the_slot_refuses_chat_until_it_is_proved_settled(
    owned: m1.Owned, tmp_path: Path
) -> None:
    seed_chat(owned)
    _, run_id, scheduler, claim = summary_claim(owned, tmp_path)
    refusals: list[str] = []

    def summarise(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        with pytest.raises(B2RunDispatchRefused) as caught:
            d._prepare(owned)
        refusals.append(caught.value.reason)
        return "# weekly summary\n"

    assert h.redispatch(owned, claim, tmp_path, summariser=summarise).status == "succeeded"
    assert refusals == [REASON_WORKSPACE_SLOT_OCCUPIED]
    # Returned but not settled: the Run is still active, so the slot is still held.
    assert release_summary(owned) is False
    with pytest.raises(B2RunDispatchRefused, match=REASON_WORKSPACE_SLOT_OCCUPIED):
        d._prepare(owned)
    assert scheduler.complete(claim, result_kind="runtime_completion", result={}) is None
    assert release_summary(owned) is True
    assert released(owned, run_id) == "local_execution_settled"
    assert d._prepare(owned).newly_reserved is True
    assert dispatch_rows.count_run_dispatch_attempts(
        owned.connection, workspace_id=WS, workflow_run_id=d._run_id(owned)
    ) == 1


def test_a_stale_occupancy_check_still_cannot_insert_a_second_slot(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No check-then-insert path: the insert guard re-proves occupancy itself."""
    chat_run = seed_chat(owned)
    d._prepare(owned)
    _, run_id, _, claim = summary_claim(owned, tmp_path)
    monkeypatch.setattr(shared.slots, "read_active_slot", lambda *a, **k: None)

    with pytest.raises(sqlite3.IntegrityError, match="workspace execution slot is occupied"):
        h.redispatch(owned, claim, tmp_path, summariser=h.forbidden)
    assert entries(owned, run_id) == (0, None)
    monkeypatch.undo()
    assert held(owned) == (chat_run, slots.WORKLOAD_CHAT_B2)


def test_the_summary_side_cannot_be_raced_past_by_a_stale_chat_check(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_chat(owned)
    _, run_id, _, claim = summary_claim(owned, tmp_path)
    assert h.redispatch(owned, claim, tmp_path).status == "succeeded"
    monkeypatch.setattr(shared.slots, "read_active_slot", lambda *a, **k: None)
    monkeypatch.setattr(dispatch_rows, "read_active_dispatch_window", lambda *a, **k: None)

    with pytest.raises(sqlite3.IntegrityError, match="workspace execution slot is occupied"):
        d._prepare(owned)
    monkeypatch.undo()
    assert held(owned) == (run_id, slots.WORKLOAD_SUMMARY)
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_windows"
    ).fetchone() == (0,)


def test_a_second_service_connection_is_excluded_by_the_storage_lock(
    owned: m1.Owned,
) -> None:
    """Boundary record, not slot logic: while the service owns the workspace no second
    service-owned connection opens at all, so no second-connection acquisition race is
    representable within supported ownership. Contention is exercised on the one
    connection below and by the stale-check tests above."""
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        open_database(owned.path, OpenMode.SERVICE_OWNED, busy_timeout_ms=50)


def test_a_same_connection_competitor_inside_an_open_acquisition_writes_nothing(
    owned: m1.Owned, tmp_path: Path
) -> None:
    """Contention on the owner's one connection: a Chat reservation issued while a
    summary acquisition is still uncommitted cannot begin its transaction, and leaves
    the acquisition intact; issued afterwards, it is refused by occupancy."""
    seed_chat(owned)
    _, run_id, _, claim = summary_claim(owned, tmp_path)
    with fenced_transaction(
        owned.connection, owned.identity, workspace_id=WS, fencing_generation=owned.generation
    ):
        shared.enter_summary_execution(
                owned.connection,
                workspace_id=WS,
                run_id=run_id,
                run_step_id=claim.run_step_id,
                attempt_id=claim.runtime_attempt_id,
                policy_digest=workspace_summary_policy_digest(),
                entered_at_us=claim.claimed_at_us,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation,
        )
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
            d._prepare(owned)
        assert owned.connection.in_transaction
    assert held(owned) == (run_id, slots.WORKLOAD_SUMMARY)
    assert entries(owned, run_id) == (1, 1)
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_dispatch_windows"
    ).fetchone() == (0,)
    with pytest.raises(B2RunDispatchRefused, match=REASON_WORKSPACE_SLOT_OCCUPIED):
        d._prepare(owned)


def test_two_summaries_compete_for_the_one_slot(owned: m1.Owned, tmp_path: Path) -> None:
    served = h.dispatcher(owned)
    source = h.start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-two-source")
    h.complete_both(owned, source)
    first_run = h.summary_run(owned, served, "idem-two-first")
    second_run = h.summary_run(owned, served, "idem-two-second", slot_us=h.SECOND_SLOT_US)
    scheduler = h.summary_runtime_scheduler(live.scheduler(owned))
    first = scheduler.claim_next()
    second = scheduler.claim_next()
    assert first is not None and second is not None
    assert {first.run_id, second.run_id} == {first_run, second_run}
    refusals: list[str] = []

    def summarise(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        with pytest.raises(driver.SummaryProducerRefused) as caught:
            h.redispatch(owned, second, tmp_path, reference_id=None, summariser=h.forbidden)
        refusals.append(caught.value.reason)
        return "# weekly summary\n"

    outcome = h.redispatch(owned, first, tmp_path, reference_id=None, summariser=summarise)
    assert outcome.status == "succeeded"
    assert refusals == ["workspace_slot_occupied"]
    assert entries(owned, second.run_id) == (0, None)
    assert scheduler.complete(first, result_kind="runtime_completion", result={}) is None
    assert release_summary(owned, at_us=second.claimed_at_us + 10_000) is True
    again = h.redispatch(owned, second, tmp_path, reference_id=None)
    assert again.status in ("succeeded", "empty")
    assert held(owned) == (second.run_id, slots.WORKLOAD_SUMMARY)


# --- identity ---------------------------------------------------------------------------


def test_a_retry_of_the_same_run_replays_its_slot_and_enters_again(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, scheduler, first = summary_claim(owned, tmp_path)
    with monkeypatch.context() as patch:
        h.crash_after_declaration(patch, RuntimeError)
        with pytest.raises(RuntimeError):
            h.redispatch(owned, first, tmp_path)
    # An ordinary exception returned control: its exit is proved, the slot still held.
    assert entries(owned, run_id) == (1, 0)
    retried = scheduler.fail(first, failure=live.RETRYABLE)
    assert retried is not None
    assert release_summary(owned) is False  # the Run is active again
    assert h.redispatch(owned, retried, tmp_path).status == "succeeded"
    assert entries(owned, run_id) == (2, 0)
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workspace_execution_slots"
    ).fetchone() == (1,)
    slot = slots.read_slot(owned.connection, workspace_id=WS, run_id=run_id)
    assert slot is not None and slot.acquired_by_attempt_id == first.runtime_attempt_id


@pytest.mark.parametrize(
    ("workload", "policy"),
    [(slots.WORKLOAD_CHAT_B2, B2_POLICY), (slots.WORKLOAD_SUMMARY, B2_POLICY)],
    ids=["another_workload", "another_policy"],
)
def test_a_conflicting_identity_for_the_same_run_is_refused(
    owned: m1.Owned, tmp_path: Path, workload: str, policy: str
) -> None:
    _, run_id, _, claim = summary_claim(owned, tmp_path)
    assert h.redispatch(owned, claim, tmp_path).status == "succeeded"
    with (
        pytest.raises(shared.WorkspaceSlotRefused, match="^workspace_slot_conflict$"),
        fenced(owned),
    ):
        shared.hold_in_transaction(
            owned.connection,
            workspace_id=WS,
            run_id=run_id,
            workload_kind=workload,
            policy_digest=policy,
            acquired_at_us=claim.claimed_at_us,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation,
        )


def _insert_slot(holder: m1.Owned, **fields: Any) -> None:
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation
    ):
        slots.append_slot(holder.connection, slots.WorkspaceExecutionSlot(**fields))


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"acquired_by_service_instance_id": "svc-someone-else"}, "unguarded INSERT"),
        ({"acquired_under_generation": 999}, "unguarded INSERT"),
        ({"workspace_id": "ws-foreign"}, "unguarded INSERT"),
        ({"policy_digest": B2_POLICY}, "running deterministic attempt and bound policy"),
        ({"acquired_by_run_step_id": "step-foreign"}, "running deterministic attempt"),
        ({"run_id": "run-foreign"}, "running deterministic attempt"),
    ],
    ids=["service", "generation", "workspace", "policy", "step", "run"],
)
def test_a_direct_summary_slot_insert_must_name_real_lineage(
    owned: m1.Owned, tmp_path: Path, change: dict[str, Any], refusal: str
) -> None:
    _, run_id, _, claim = summary_claim(owned, tmp_path)
    fields: dict[str, Any] = {
        "workspace_id": WS,
        "run_id": run_id,
        "workload_kind": slots.WORKLOAD_SUMMARY,
        "policy_digest": workspace_summary_policy_digest(),
        "acquired_at_us": claim.claimed_at_us,
        "acquired_by_service_instance_id": owned.identity.service_instance_id,
        "acquired_under_generation": owned.generation,
        "acquired_by_run_step_id": claim.run_step_id,
        "acquired_by_attempt_id": claim.runtime_attempt_id,
    }
    with pytest.raises(sqlite3.IntegrityError, match=refusal):
        _insert_slot(owned, **{**fields, **change})
    assert held(owned) is None
    _insert_slot(owned, **fields)  # the control: exact lineage is accepted
    assert held(owned) == (run_id, slots.WORKLOAD_SUMMARY)


def test_a_stale_service_can_neither_hold_nor_release(owned: m1.Owned, tmp_path: Path) -> None:
    _, run_id, scheduler, claim = summary_claim(owned, tmp_path)
    assert h.redispatch(owned, claim, tmp_path).status == "succeeded"
    assert scheduler.complete(claim, result_kind="runtime_completion", result={}) is None
    successor = h.takeover(owned)
    with pytest.raises(StaleGeneration):
        release_summary(owned)
    with pytest.raises(StaleGeneration):
        direct_release(owned, run_id, "local_execution_settled")
    assert held(successor) == (run_id, slots.WORKLOAD_SUMMARY)
    # The successor releases only on the proof the old execution itself committed.
    assert entries(successor, run_id) == (1, 0)
    assert release_summary(successor) is True


# --- direct SQL and the 0095 ledgers ---------------------------------------------------


def _window(holder: m1.Owned, run_id: str, *, at_us: int = base.BASE_US + 30) -> Any:
    return dispatch_rows.RunDispatchWindow(
        workspace_id=WS,
        workflow_run_id=run_id,
        generation_job_id=base.JOB_ID,
        policy_digest=B2_POLICY,
        first_dispatch_at_us=at_us,
        deadline_at_us=at_us + 300_000_000,
    )


def test_the_existing_0095_writer_cannot_bypass_the_shared_slot(owned: m1.Owned) -> None:
    run_id = seed_chat(owned)
    with (
        pytest.raises(sqlite3.IntegrityError, match="unreleased workspace execution slot"),
        fenced(owned),
    ):
        dispatch_rows.transaction_local_writer(
            owned.connection, workspace_id=WS
        ).append_window(_window(owned, run_id))
    assert held(owned) is None


def test_a_released_chat_slot_refuses_every_further_attempt(owned: m1.Owned) -> None:
    run_id = seed_chat(owned)
    d._prepare(owned)
    assert release_chat(owned, run_id) is False  # exposure not reconciled
    with pytest.raises(sqlite3.IntegrityError, match="exposure is reconciled"):
        direct_release(owned, run_id, "exposure_reconciled")
    reconcile_0095(owned, run_id)
    assert release_chat(owned, run_id) is True
    second = d._append_linked_attempt(owned, 2, base.ATTEMPT_ID)
    with pytest.raises(B2RunDispatchRefused, match=REASON_WORKSPACE_SLOT_RELEASED):
        d._prepare(owned, generation_attempt_id=second, dispatch_at_us=base.BASE_US + 300)
    attempt = dispatch_rows.RunDispatchAttempt(
        workspace_id=WS,
        workflow_run_id=run_id,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=second,
        dispatch_ordinal=2,
        reserved_at_us=base.BASE_US + 300,
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="unreleased workspace execution slot"),
        fenced(owned),
    ):
        dispatch_rows.transaction_local_writer(
            owned.connection, workspace_id=WS
        ).append_attempt(attempt)


def test_a_locally_terminal_chat_run_with_unresolved_exposure_still_holds(
    owned: m1.Owned, tmp_path: Path
) -> None:
    chat_run = seed_chat(owned)
    d._prepare(owned)
    with fenced_transaction(
        owned.connection, owned.identity, workspace_id=WS, fencing_generation=owned.generation
    ):
        assert record_run_terminal(
            owned.connection,
            workspace_id=WS,
            run_id=chat_run,
            attempt_id=base.ATTEMPT_ID,
            terminal_state="failed",
            now_us=base.BASE_US + 50,
        )
    assert live.run_status(owned, chat_run) == "failed"
    assert release_chat(owned, chat_run) is False
    assert release_summary(owned) is False
    _, _, _, claim = summary_claim(owned, tmp_path)
    with pytest.raises(driver.SummaryProducerRefused, match="^workspace_slot_occupied$"):
        h.redispatch(owned, claim, tmp_path, summariser=h.forbidden)
    assert held(owned) == (chat_run, slots.WORKLOAD_CHAT_B2)


def test_an_upgrade_keeps_an_unresolved_legacy_chat_window_occupying_the_slot(
    tmp_path: Path,
) -> None:
    path = tmp_path / "workspace-through-0106.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(106):
        m1.bootstrap_and_migrate(path, workspace_id=WS)
        legacy = m1.take_ownership(path, workspace_id=WS)
        try:
            first_run = seed_chat(legacy)
            second_run, second_job, second_attempt = d._append_second_run(legacy)
            with fenced_transaction(
                legacy.connection,
                legacy.identity,
                workspace_id=WS,
                fencing_generation=legacy.generation,
            ):
                writer = dispatch_rows.transaction_local_writer(legacy.connection, workspace_id=WS)
                writer.append_window(_window(legacy, first_run))
            reconcile_0095(legacy, first_run)  # a released legacy window
            with fenced_transaction(
                legacy.connection,
                legacy.identity,
                workspace_id=WS,
                fencing_generation=legacy.generation,
            ):
                writer = dispatch_rows.transaction_local_writer(legacy.connection, workspace_id=WS)
                writer.append_window(
                    replace(_window(legacy, second_run, at_us=base.BASE_US + 400),
                            generation_job_id=second_job)
                )
        finally:
            legacy.connection.close()

    assert [m.version for m in t34.apply_remaining_migrations(path)] == [107, 108, 109]
    upgraded = m1.take_ownership(path, workspace_id=WS)
    try:
        slot = slots.read_active_slot(upgraded.connection, workspace_id=WS)
        assert slot == slots.WorkspaceExecutionSlot(
            workspace_id=WS,
            run_id=second_run,
            workload_kind=slots.WORKLOAD_CHAT_B2,
            policy_digest=B2_POLICY,
            acquired_at_us=base.BASE_US + 400,
            acquired_by_service_instance_id=None,
            acquired_under_generation=None,
        )
        assert slots.read_slot(upgraded.connection, workspace_id=WS, run_id=first_run) is None
        # The unresolved legacy Run keeps dispatching under its own slot.
        assert d._prepare(
            upgraded,
            workflow_run_id=second_run,
            generation_job_id=second_job,
            generation_attempt_id=second_attempt,
            dispatch_at_us=base.BASE_US + 401,
        ).newly_reserved is True
        # The released one does not, and nothing else takes the slot.
        third = d._append_linked_attempt(upgraded, 2, base.ATTEMPT_ID)
        with pytest.raises(B2RunDispatchRefused, match=REASON_WORKSPACE_SLOT_RELEASED):
            d._prepare(upgraded, generation_attempt_id=third, dispatch_at_us=base.BASE_US + 402)
        assert release_chat(upgraded, second_run) is False
        reconcile_0095(upgraded, second_run)
        assert release_chat(upgraded, second_run) is True
        assert held(upgraded) is None
    finally:
        upgraded.connection.close()


# --- summary release proof --------------------------------------------------------------


def test_a_cancelled_run_still_executing_cannot_be_released_by_its_own_owner(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served, run_id, enabled = h.cancellable(owned, tmp_path)
    seen: list[object] = []

    def paused(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        # Another thread settles a cancellation while this execution is still running.
        assert app.result(app.cancel(served, run_id))["disposition"] == "cancellation_accepted"
        assert live.run_status(owned, run_id) == "cancelled"
        seen.append(release_summary(owned))
        with pytest.raises(sqlite3.IntegrityError, match="proved its exit"):
            direct_release(owned, run_id, "local_execution_settled")
        (digest,) = owned.connection.execute(
            "SELECT exit_token_digest FROM omnivia_workspace_execution_entries WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        with pytest.raises(sqlite3.IntegrityError, match="its own exit token"), fenced(owned):
            slots.append_exit(
                owned.connection,
                workspace_id=WS,
                exit_token_digest=digest,
                exit_token=secrets.token_hex(32),
                exited_at_us=base.BASE_US,
            )
        seen.append(held(owned))
        return "# weekly summary\n"

    assert replace(enabled, summariser=paused).run_once(
        owned.connection, owned.identity
    ) == "cancelled"
    assert seen == [False, (run_id, slots.WORKLOAD_SUMMARY)]
    # Once the call returned, its exit was proved and the pass released the slot.
    assert entries(owned, run_id) == (1, 0)
    assert released(owned, run_id) == "local_execution_settled"


class Crash(BaseException):
    """A process dying mid-execution: nothing unwinds into an exit proof."""


def test_a_crashed_execution_keeps_the_slot_across_restart_and_a_reused_identity(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served, run_id, enabled = h.cancellable(owned, tmp_path)

    def dies(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        raise Crash("process killed")

    with pytest.raises(Crash):
        replace(enabled, summariser=dies).run_once(owned.connection, owned.identity)
    assert entries(owned, run_id) == (1, 1)
    app.result(app.cancel(served, run_id))
    assert live.run_status(owned, run_id) == "cancelled"
    # The same identity and generation after the "restart": the token is gone.
    assert release_summary(owned) is False
    with pytest.raises(sqlite3.IntegrityError, match="proved its exit"):
        direct_release(owned, run_id, "local_execution_settled")
    owned.connection.close()

    reopened = m1.take_ownership(owned.path, workspace_id=WS)
    try:
        assert reopened.identity.service_instance_id == owned.identity.service_instance_id
        assert held(reopened) == (run_id, slots.WORKLOAD_SUMMARY)
        assert release_summary(reopened) is False
        assert worker(reopened, tmp_path, scheduler=live.scheduler(reopened)).run_once(
            reopened.connection, reopened.identity
        ) == "idle"
        assert held(reopened) == (run_id, slots.WORKLOAD_SUMMARY)
        seed_chat(reopened)
        with pytest.raises(B2RunDispatchRefused, match=REASON_WORKSPACE_SLOT_OCCUPIED):
            d._prepare(reopened)
    finally:
        reopened.connection.close()


@pytest.mark.parametrize("ending", ["succeeded", "empty", "failed"])
def test_each_settled_local_outcome_releases_through_lifecycle_proof(
    owned: m1.Owned, tmp_path: Path, ending: str
) -> None:
    served = h.dispatcher(owned)
    if ending != "empty":
        source = h.start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-settle-source")
        h.complete_both(owned, source)
    run_id = h.summary_run(owned, served, "idem-settle-summary")

    def broken(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        raise RuntimeError("summariser failed")

    overrides = {"summariser": broken} if ending == "failed" else {}
    assert worker(owned, tmp_path, **overrides).run_once(
        owned.connection, owned.identity
    ) == ending
    assert live.run_status(owned, run_id) == ("failed" if ending == "failed" else "succeeded")
    assert released(owned, run_id) == "local_execution_settled"
    assert held(owned) is None
    seed_chat(owned)
    assert d._prepare(owned).newly_reserved is True


def test_a_ready_receipt_is_replayed_while_another_run_holds_the_slot(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, scheduler, claim = summary_claim(owned, tmp_path)
    first = h.redispatch(owned, claim, tmp_path)
    assert scheduler.complete(claim, result_kind="runtime_completion", result={}) is None
    assert release_summary(owned, at_us=claim.claimed_at_us + 10_000) is True
    chat_run = seed_chat(owned)
    d._prepare(owned)
    assert held(owned) == (chat_run, slots.WORKLOAD_CHAT_B2)
    h.no_sources(monkeypatch)
    before = owned.connection.total_changes
    again = h.redispatch(owned, claim, tmp_path, summariser=h.forbidden)
    assert again == replace(first, completed_run_ids=None)
    assert owned.connection.total_changes == before
    assert entries(owned, run_id) == (1, 0)


def exit_time(holder: m1.Owned, run_id: str) -> tuple[int, int | None]:
    row = holder.connection.execute(
        "SELECT e.entered_at_us, x.exited_at_us FROM omnivia_workspace_execution_entries e "
        "LEFT JOIN omnivia_workspace_execution_exits x "
        "ON x.workspace_id = e.workspace_id AND x.exit_token_digest = e.exit_token_digest "
        "WHERE e.run_id = ?",
        (run_id,),
    ).fetchone()
    return int(row[0]), None if row[1] is None else int(row[1])


@pytest.mark.parametrize("path", ["success", "error"])
def test_the_exit_is_timed_by_a_reading_taken_after_execution(
    owned: m1.Owned, tmp_path: Path, path: str
) -> None:
    _, run_id, scheduler, claim = summary_claim(owned, tmp_path)
    entered = claim.claimed_at_us + 10_000
    readings: list[int] = []

    def summarise(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        assert readings == []  # nothing reads the exit clock before the execution ends
        if path == "error":
            raise RuntimeError("summariser failed")
        return "# weekly summary\n"

    def clock() -> int:
        readings.append(entered + 7_000_000)
        return readings[-1]

    if path == "error":
        with pytest.raises(RuntimeError):
            h.redispatch(owned, claim, tmp_path, summariser=summarise, exit_clock_us=clock)
        scheduler.fail(claim, failure=live.FATAL)
    else:
        h.redispatch(owned, claim, tmp_path, summariser=summarise, exit_clock_us=clock)
        scheduler.complete(claim, result_kind="runtime_completion", result={})
    assert exit_time(owned, run_id) == (entered, entered + 7_000_000)
    assert release_summary(owned, at_us=entered + 8_000_000) is True


@pytest.mark.parametrize("path", ["success", "error"])
def test_a_regressed_exit_clock_proves_no_exit_and_keeps_the_slot_held(
    owned: m1.Owned, tmp_path: Path, path: str
) -> None:
    _, run_id, scheduler, claim = summary_claim(owned, tmp_path)
    entered = claim.claimed_at_us + 10_000

    def summarise(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        if path == "error":
            raise RuntimeError("summariser failed")
        return "# weekly summary\n"

    def regressed() -> int:
        return entered - 1

    if path == "error":
        with pytest.raises(RuntimeError, match="summariser failed"):
            h.redispatch(owned, claim, tmp_path, summariser=summarise, exit_clock_us=regressed)
        scheduler.fail(claim, failure=live.FATAL)
    else:
        outcome = h.redispatch(
            owned, claim, tmp_path, summariser=summarise, exit_clock_us=regressed
        )
        assert outcome.status == "succeeded"  # the committed outcome is still reported
        scheduler.complete(claim, result_kind="runtime_completion", result={})
    assert live.run_status(owned, run_id) in ("succeeded", "failed")
    assert exit_time(owned, run_id) == (entered, None)
    assert release_summary(owned, at_us=entered + 8_000_000) is False
    assert held(owned) == (run_id, slots.WORKLOAD_SUMMARY)


def test_the_default_worker_is_disabled_and_holds_nothing(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, _ = h.cancellable(owned, tmp_path)
    disabled = worker(owned, tmp_path, enabled=False)
    assert SummaryRuntimeWorker.__dataclass_fields__["enabled"].default is False
    assert disabled.run_once(owned.connection, owned.identity) == "disabled"
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workspace_execution_slots"
    ).fetchone() == (0,)
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_attempts WHERE run_id = ?", (run_id,)
    ).fetchone() == (0,)
