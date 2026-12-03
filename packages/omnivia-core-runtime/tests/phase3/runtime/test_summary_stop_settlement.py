"""Settlement of the deterministic summary's own budget stop (R151; migration 0109).

Real governed scratch databases: the candidate release is admitted through `workflow.start`,
claimed by the production scheduler, dispatched by the disabled driver and worker, and
settled by :mod:`summary_stop_settlement`. Clocks are injected (the exit clock included, so
exit and settlement instants share one timeline). Effect chains are planted with their
guards removed only where no governed writer exists in this lane; those tests say so.
Nothing here activates the worker, approves a profile or names a provider.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_summary_execution_budget as b
import test_summary_producer_b2_harness as h
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.ownership.fencing import StaleGeneration
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import summary_release
from omnivia_core_runtime.service import summary_stop_settlement as settlement
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.handlers.workflow import _cancel_durable_job
from omnivia_core_runtime.service.runtime_scheduler import (
    RuntimeClaim,
    RuntimeScheduler,
    RuntimeStopRequested,
)
from omnivia_core_runtime.service.summary_runtime_worker import (
    SummaryImplementationRegistry,
    SummaryRuntimeWorker,
)
from omnivia_core_runtime.storage import summary_execution_budget as rows
from omnivia_core_runtime.storage import workspace_execution_slots as slots
from omnivia_core_runtime.storage.agent_runtime import (
    read_run,
    transaction_local_writer,
)
from omnivia_core_runtime.storage.connection import StorageError, authorised
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopOutcome,
    RunStopRequest,
    read_run_stop_outcome,
    read_run_stop_requests,
    read_unsettled_stop_request,
    transaction_local_stop_writer,
)
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    read_runtime_definition_binding,
)

owned = b.owned
WS = b.WS
NO_LINEAGE = "cancelled observation has no accepted cancellation control"
WINDOW = "summary.execution_window_expired"
CONTENT = "summary.content_budget_exceeded"
ATTEMPTS = "summary.attempts_exhausted"
Refused = settlement.SettlementRefused


# --- helpers ----------------------------------------------------------------------------


def admitted(owned: Any) -> tuple[str, b.Clocks]:
    """A completed source Run, then an admitted, unclaimed candidate summary Run."""
    served = app.dispatcher(owned, releases=(app.release(), b.candidate_release()))
    source = h.start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-settle-source")
    h.complete_both(owned, source)
    return h.summary_run(owned, served, "idem-settle-summary"), b.Clocks(live.WALL_US + 20_000)


def worker(owned: Any, tmp_path: Path, clocks: b.Clocks, summariser: Any = b.text) -> Any:
    """The enabled worker, its scheduler clock reading the budget clock's wall instant."""
    scheduler_clock = FakeClock(wall=live.WALL)
    scheduler_clock.set_wall_time(datetime.fromtimestamp(clocks.wall / 1_000_000, UTC))
    return SummaryRuntimeWorker(
        scheduler=live.scheduler(owned, clock=scheduler_clock),
        registry=SummaryImplementationRegistry(),
        blobs_root=tmp_path / "blobs",
        initiating_user_id=b.VIEWER,
        reference_id=None,
        title=b.TITLE,
        enabled=True,
        summariser=summariser,
        clock=clocks.clock,
    )


def dispatch(owned: Any, claim: RuntimeClaim, tmp_path: Path, clocks: b.Clocks, **kw: Any) -> Any:
    kw.setdefault("exit_clock_us", lambda: clocks.wall)
    return b.dispatch(owned, claim, tmp_path, clocks, **kw)


def settle(owned: Any, run_id: str, clocks: b.Clocks, holder: Any = None) -> RunStopOutcome:
    holder = holder or owned
    return settlement.settle_budget_stop(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation, run_id=run_id, clock=clocks.clock,
    )


def oversized(window: Any, rows_: Any, initiating_user_id: str) -> str:
    return "x" * (b.LIMIT + 1)


def expired(owned: Any, tmp_path: Path) -> tuple[str, RuntimeClaim, b.Clocks]:
    """A real deadline stop over an exited execution, its claim still open."""
    _, run_id, _, claim, clocks = b.claimed(owned)
    with pytest.raises(driver.SummaryProducerRefused, match="^execution_window_expired$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=b._advancing(b.text, clocks))
    assert b.stop_reason(owned, run_id) == WINDOW and b.unexited(owned, run_id) == 0
    return run_id, claim, clocks


def exited_without_stop(owned: Any, tmp_path: Path) -> tuple[str, RuntimeClaim, b.Clocks]:
    _, run_id, _, claim, clocks = b.claimed(owned)
    with pytest.raises(RuntimeError, match="summariser failed"):
        dispatch(owned, claim, tmp_path, clocks, summariser=b.broken)
    return run_id, claim, clocks


def one(owned: Any, sql: str, *args: Any) -> Any:
    return owned.connection.execute(sql, args).fetchone()


def audit(owned: Any, ref: str, principal: str, operation: str, at_us: int) -> None:
    owned.connection.execute(
        "INSERT INTO omnivia_application_audit_events (audit_ref, workspace_id, principal_id, "
        "operation, purpose, request_id, correlation_id, trace_id, granted_authority_json, "
        "outcome_class, error_code, recorded_at_us) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 'succeeded', NULL, ?)",
        (ref, WS, principal, operation, operation, ref, ref, ref, at_us),
    )


def forge_stop(
    owned: Any, run_id: str, at_us: int, *, requested_by: str = "core-service",
    reason: str = WINDOW, principal: str = "core-service",
    operation: str = budget.AUDIT_OPERATION, audit_offset: int = 0,
    stop_id: str | None = None,
) -> None:
    """A stop written directly, shaped like the budget stop except where overridden."""
    derived, audit_ref = budget._stop_ids(WS, run_id)
    with b.fenced(owned):
        audit(owned, audit_ref, principal, operation, at_us + audit_offset)
        transaction_local_stop_writer(owned.connection, workspace_id=WS).record_stop_intent(
            RunStopRequest(
                stop_request_id=stop_id or derived, run_id=run_id, requested_at_us=at_us,
                requested_by=requested_by, reason=reason, audit_ref=audit_ref,
            )
        )


def bypass(
    owned: Any, run_id: str, at_us: int, *, settlement_audit: bool = True,
    principal: str = "core-service", operation: str = settlement.SETTLEMENT_OPERATION,
    audit_offset: int = 0, reason: str | None = None,
) -> None:
    """Every settlement write issued directly, skipping every service-level proof."""
    settled_audit, event_id = settlement.settlement_ids(WS, run_id)
    connection = owned.connection
    with b.fenced(owned):
        stop = read_unsettled_stop_request(connection, workspace_id=WS, run_id=run_id)
        run = read_run(connection, workspace_id=WS, run_id=run_id)
        assert stop is not None and run is not None
        audit(owned, settled_audit, principal, operation, at_us + audit_offset)
        writer = transaction_local_writer(connection, workspace_id=WS)
        for step in run.steps:
            for attempt in step.attempts:
                if attempt.status == "running":
                    writer.finish_attempt(
                        attempt_id=attempt.attempt_id, status="cancelled", finished_at_us=at_us
                    )
                    writer.record_step_status(
                        run_step_id=step.run_step_id, status="cancelled", observed_at_us=at_us
                    )
        transaction_local_stop_writer(connection, workspace_id=WS).stop_run(
            stop, runtime_event_id=event_id, occurred_at_us=at_us, completed_at_us=at_us,
            outcome_audit_ref=settled_audit if settlement_audit else None,
        )
        _cancel_durable_job(
            connection, workspace_id=WS, job_id=run.job_id, at_us=at_us,
            reason=reason or stop.reason,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation,
        )


def assert_untouched(owned: Any, run_id: str) -> None:
    """The stop pending, the Run live, its attempt open and the slot held."""
    run = read_run(owned.connection, workspace_id=WS, run_id=run_id)
    assert run is not None and run.status == "running"
    assert [a for s in run.steps for a in s.attempts][-1].status == "running"
    assert read_unsettled_stop_request(owned.connection, workspace_id=WS, run_id=run_id)
    assert one(owned, "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", run.job_id) == (
        "claimed",
    )
    assert b.held(owned) == run_id


def assert_settled(owned: Any, run_id: str, reason: str, at_us: int) -> None:
    """One coherent cancellation over the Run, its attempts, its job and its stop."""
    connection = owned.connection
    run = read_run(connection, workspace_id=WS, run_id=run_id)
    assert run is not None and run.status == "cancelled" and run.waits == ()
    attempts = [a for s in run.steps for a in s.attempts]
    assert attempts[-1].status == "cancelled"
    assert all(a.status == "failed" for a in attempts[:-1])
    for step in run.steps:
        if step.attempts:
            assert one(
                owned,
                "SELECT status FROM omnivia_runtime_run_step_states WHERE workspace_id = ? "
                "AND run_step_id = ? ORDER BY state_sequence DESC LIMIT 1",
                WS, step.run_step_id,
            ) == ("cancelled",)
    job = run.job_id
    assert one(owned, "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", job) == (
        "cancelled",
    )
    assert one(
        owned,
        "SELECT state, finished_at_us FROM omnivia_job_attempts WHERE workspace_id = ? "
        "AND job_id = ? ORDER BY attempt_number DESC LIMIT 1",
        WS, job,
    ) == ("cancelled", at_us)
    assert connection.execute(
        "SELECT terminal_state, cancellation_reason, finished_at_us "
        "FROM omnivia_job_terminal_observations WHERE workspace_id = ? AND job_id = ?",
        (WS, job),
    ).fetchall() == [("cancelled", reason, at_us)]
    stop_id, request_audit = budget._stop_ids(WS, run_id)
    settled_audit, _ = settlement.settlement_ids(WS, run_id)
    outcome = read_run_stop_outcome(connection, workspace_id=WS, stop_request_id=stop_id)
    assert outcome is not None
    assert (outcome.outcome, outcome.completed_at_us, outcome.audit_ref, outcome.reason) == (
        "accepted", at_us, settled_audit, reason,
    )
    # The same stop, its actor, instant and audit unchanged; the settlement audits itself.
    (request,) = [
        stop
        for stop in read_run_stop_requests(connection, workspace_id=WS, run_id=run_id)
        if stop.stop_request_id == stop_id
    ]
    assert (request.stop_request_id, request.requested_by, request.audit_ref, request.reason) == (
        stop_id, "core-service", request_audit, reason,
    )
    assert request.requested_at_us <= at_us
    assert one(
        owned,
        "SELECT principal_id, operation, recorded_at_us FROM omnivia_application_audit_events "
        "WHERE audit_ref = ?",
        request_audit,
    ) == ("core-service", budget.AUDIT_OPERATION, request.requested_at_us)
    assert one(
        owned,
        "SELECT principal_id, operation, recorded_at_us FROM omnivia_application_audit_events "
        "WHERE audit_ref = ?",
        settled_audit,
    ) == ("core-service", settlement.SETTLEMENT_OPERATION, at_us)


def released(owned: Any, run_id: str) -> Any:
    return one(
        owned,
        "SELECT release_reason FROM omnivia_workspace_execution_slot_releases WHERE run_id = ?",
        run_id,
    )


# --- settlement through the worker --------------------------------------------------------


@pytest.mark.parametrize("limit", ["deadline", "content"])
def test_a_limit_settles_through_the_worker_and_then_releases_the_slot(
    owned: Any, tmp_path: Path, limit: str
) -> None:
    run_id, clocks = admitted(owned)
    summariser = b._advancing(b.text, clocks) if limit == "deadline" else oversized
    passes = worker(owned, tmp_path, clocks, summariser)
    assert passes.run_once(owned.connection, owned.identity) == "cancelled"
    assert_settled(owned, run_id, WINDOW if limit == "deadline" else CONTENT, clocks.wall)
    assert b.held(owned) is None and released(owned, run_id) == ("local_execution_settled",)
    assert b.unexited(owned, run_id) == 0 and b.nothing_published(owned)
    # Replay: the stored outcome, and nothing written by it or by another pass.
    before = owned.connection.total_changes
    stop_id = budget._stop_ids(WS, run_id)[0]
    assert settle(owned, run_id, clocks) == read_run_stop_outcome(
        owned.connection, workspace_id=WS, stop_request_id=stop_id
    )
    assert passes.run_once(owned.connection, owned.identity) == "idle"
    assert owned.connection.total_changes == before


@pytest.mark.parametrize("path", ["after_exit", "later_pass"])
def test_attempt_exhaustion_settles_the_refused_ninth_without_inventing_its_execution(
    owned: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(RuntimeScheduler, "_attempt_budget", lambda self, job_id: 20)
    _, run_id, scheduler, claim, clocks = b.claimed(owned)
    for _ in range(8):
        with pytest.raises(RuntimeError, match="summariser failed"):
            dispatch(owned, claim, tmp_path, clocks, summariser=b.broken)
        claim = b._retry(scheduler, claim)
    with pytest.raises(driver.SummaryProducerRefused, match="^attempts_exhausted$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=h.forbidden)
    # The ninth is the real open attempt the budget refused before reservation or entry.
    ninth = claim.runtime_attempt_id
    assert rows.read_attempt(owned.connection, workspace_id=WS, attempt_id=ninth) is None
    assert b.count(owned, "omnivia_workspace_execution_entries") == 8
    assert b.unexited(owned, run_id) == 0 and b.stop_reason(owned, run_id) == ATTEMPTS
    passes = worker(owned, tmp_path, clocks)
    if path == "after_exit":
        assert passes._fail(claim) == "cancelled"  # the claim's own settlement path
    # A later pass reconciles without claiming anything; either way the slot is released.
    assert passes.run_once(owned.connection, owned.identity) == "idle"
    assert_settled(owned, run_id, ATTEMPTS, clocks.wall)
    assert b.held(owned) is None
    # Nothing fabricated for the ninth: no reservation, entry or exit.
    assert rows.count_attempts(owned.connection, workspace_id=WS, run_id=run_id) == 8
    assert b.count(owned, "omnivia_workspace_execution_entries") == 8
    assert b.count(owned, "omnivia_workspace_execution_exits") == 8
    assert one(
        owned,
        "SELECT COUNT(*) FROM omnivia_workspace_execution_entries WHERE attempt_id = ?",
        ninth,
    ) == (0,)


def test_a_restarted_worker_reconciles_a_pending_stop_without_a_new_claim(
    owned: Any, tmp_path: Path
) -> None:
    run_id, _, clocks = expired(owned, tmp_path)
    restarted = b.Clocks(clocks.wall, continuity="clock-another-process")
    assert worker(owned, tmp_path, restarted).run_once(owned.connection, owned.identity) == "idle"
    assert_settled(owned, run_id, WINDOW, restarted.wall)
    assert b.held(owned) is None
    assert b.count(owned, "omnivia_summary_execution_attempts") == 1


def test_an_interrupted_settlement_rolls_back_and_a_later_pass_converges(
    owned: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _, clocks = expired(owned, tmp_path)
    passes = worker(owned, tmp_path, clocks)

    def interrupted(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("interrupted mid-settlement")

    with monkeypatch.context() as patch:
        patch.setattr(settlement, "_cancel_durable_job", interrupted)
        with pytest.raises(RuntimeError, match="interrupted mid-settlement"):
            passes.run_once(owned.connection, owned.identity)
    assert_untouched(owned, run_id)
    assert one(
        owned,
        "SELECT 1 FROM omnivia_application_audit_events WHERE audit_ref = ?",
        settlement.settlement_ids(WS, run_id)[0],
    ) is None
    assert read_run_stop_outcome(
        owned.connection, workspace_id=WS, stop_request_id=budget._stop_ids(WS, run_id)[0]
    ) is None
    assert passes.run_once(owned.connection, owned.identity) == "idle"
    assert_settled(owned, run_id, WINDOW, clocks.wall)


# --- a stop that could not be recorded ----------------------------------------------------


def _failing_stop(*args: Any, **kwargs: Any) -> None:
    raise sqlite3.OperationalError("injected stop-write failure")


def test_a_failed_stop_write_leaves_the_worker_claim_run_and_slot_held(
    owned: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, clocks = admitted(owned)
    monkeypatch.setattr(budget, "request_budget_stop", _failing_stop)
    passes = worker(owned, tmp_path, clocks, b._advancing(b.text, clocks))
    with pytest.raises(driver.BudgetStopUnrecorded, match="^execution_window_expired$") as raised:
        passes.run_once(owned.connection, owned.identity)
    assert isinstance(raised.value.stop_error, sqlite3.OperationalError)
    assert isinstance(raised.value.__cause__, driver.SummaryProducerRefused)
    # Not an ordinary failure and not a cancellation: no stop, no settlement, nothing freed.
    assert read_run_stop_requests(owned.connection, workspace_id=WS, run_id=run_id) == ()
    run = read_run(owned.connection, workspace_id=WS, run_id=run_id)
    assert run is not None and run.status == "running"
    assert [a for s in run.steps for a in s.attempts][-1].status == "running"
    assert b.held(owned) == run_id and b.unexited(owned, run_id) == 0
    assert passes.run_once(owned.connection, owned.identity) == "idle"
    assert b.held(owned) == run_id and live.run_status(owned, run_id) == "running"


def test_a_failed_stop_write_before_entry_keeps_the_ninth_unproved(
    owned: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RuntimeScheduler, "_attempt_budget", lambda self, job_id: 20)
    _, run_id, scheduler, claim, clocks = b.claimed(owned)
    for _ in range(8):
        with pytest.raises(RuntimeError):
            dispatch(owned, claim, tmp_path, clocks, summariser=b.broken)
        claim = b._retry(scheduler, claim)
    monkeypatch.setattr(budget, "request_budget_stop", _failing_stop)
    with pytest.raises(driver.BudgetStopUnrecorded, match="^attempts_exhausted$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=h.forbidden)
    assert read_run_stop_requests(owned.connection, workspace_id=WS, run_id=run_id) == ()
    with pytest.raises(Refused, match="^not_budget_stop$"):
        settle(owned, run_id, clocks)
    assert worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity) == "idle"
    assert b.held(owned) == run_id and live.run_status(owned, run_id) == "running"
    assert b.count(owned, "omnivia_workspace_execution_entries") == 8


# --- refusals: nothing written, the slot held ---------------------------------------------


def test_an_operator_stop_is_not_this_settlement_s_to_settle(owned: Any, tmp_path: Path) -> None:
    run_id, claim, clocks = exited_without_stop(owned, tmp_path)
    h.record_unsettled_stop(owned, run_id)
    before = owned.connection.total_changes
    with pytest.raises(Refused, match="^not_budget_stop$"):
        settle(owned, run_id, clocks)
    passes = worker(owned, tmp_path, clocks)
    assert passes.run_once(owned.connection, owned.identity) == "idle"
    with pytest.raises(RuntimeStopRequested):
        passes._fail(claim)
    assert owned.connection.total_changes == before
    assert_untouched(owned, run_id)


@pytest.mark.parametrize(
    ("forged", "refusal"),
    [
        ({"requested_by": "user-forger"}, "not_budget_stop"),
        ({"principal": "user-forger"}, "not_budget_stop"),
        ({"operation": "workflow.control"}, "not_budget_stop"),
        ({"audit_offset": 1}, "not_budget_stop"),
        ({"reason": "summary.operator_cancelled"}, "not_budget_stop"),
        ({"stop_id": budget._stop_ids(WS, "run-elsewhere")[0]}, "not_budget_stop"),
        ({"reason": CONTENT}, "stop_reason_unproven"),
        ({"reason": ATTEMPTS}, "stop_reason_unproven"),
        ({}, "stop_reason_unproven"),  # the window is still open to this clock
    ],
    ids=[
        "requester", "audit_principal", "audit_operation", "audit_instant", "reason",
        "foreign_identifier", "content_unproven", "attempts_unproven", "window_open",
    ],
)
def test_a_forged_or_unproven_budget_stop_is_refused(
    owned: Any, tmp_path: Path, forged: dict[str, Any], refusal: str
) -> None:
    run_id, _, clocks = exited_without_stop(owned, tmp_path)
    forge_stop(owned, run_id, clocks.wall, **forged)
    before = owned.connection.total_changes
    with pytest.raises(Refused, match=f"^{refusal}$"):
        settle(owned, run_id, clocks)
    passes = worker(owned, tmp_path, clocks)
    if refusal in settlement.EXPECTED_REFUSALS:
        assert passes.run_once(owned.connection, owned.identity) == "idle"
    else:  # the Run's own stop over history that should not exist: surfaced, not hidden
        with pytest.raises(Refused, match=f"^{refusal}$"):
            passes.run_once(owned.connection, owned.identity)
    assert owned.connection.total_changes == before
    assert_untouched(owned, run_id)


def test_a_v1_or_other_workflow_run_gains_no_settlement_authority(
    owned: Any, tmp_path: Path
) -> None:
    _, v1_run, _, _ = h.claimed(owned, tmp_path)
    forge_stop(owned, v1_run, live.WALL_US + 20_000)
    with pytest.raises(Refused, match="^not_candidate$"):
        settle(owned, v1_run, b.Clocks(live.WALL_US + 20_000))
    assert live.run_status(owned, v1_run) == "running"


def test_an_unexited_execution_refuses_settlement(
    owned: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, _, claim, clocks = b.claimed(owned)
    with monkeypatch.context() as patch:
        patch.setattr(driver.windows, "read_window_rows", b._raising(b.Crash))
        with pytest.raises(b.Crash):
            dispatch(owned, claim, tmp_path, clocks)
    clocks.advance(ms=b.WINDOW_MS)
    assert budget.request_budget_stop(
        owned.connection, owned.identity, workspace_id=WS,
        fencing_generation=owned.generation, run_id=run_id, run_step_id=claim.run_step_id,
        attempt_id=claim.runtime_attempt_id, reason=budget.REASON_WINDOW_EXPIRED,
        clock=clocks.clock,
    ) is not None
    with pytest.raises(Refused, match="^execution_exit_unproven$"):
        settle(owned, run_id, clocks)
    assert worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity) == "idle"
    assert_untouched(owned, run_id)
    assert b.unexited(owned, run_id) == 1
    # Storage refuses the same cancellation written directly.
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


def test_a_clock_behind_the_exit_refuses_until_it_is_not(owned: Any, tmp_path: Path) -> None:
    _, run_id, _, claim, clocks = b.claimed(owned)
    with pytest.raises(driver.SummaryProducerRefused):
        b.dispatch(
            owned, claim, tmp_path, clocks, summariser=b._advancing(b.text, clocks),
            exit_clock_us=lambda: clocks.wall + 1,
        )
    with pytest.raises(Refused, match="^clock_regressed$"):
        worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity)
    assert_untouched(owned, run_id)
    clocks.advance(ms=1)
    assert worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity) == "idle"
    assert_settled(owned, run_id, WINDOW, clocks.wall)


def test_a_stale_fence_cannot_settle_and_its_successor_can(owned: Any, tmp_path: Path) -> None:
    run_id, _, clocks = expired(owned, tmp_path)
    successor = h.takeover(owned)
    with pytest.raises(StaleGeneration):
        settle(owned, run_id, clocks)
    assert read_unsettled_stop_request(owned.connection, workspace_id=WS, run_id=run_id)
    settle(owned, run_id, clocks, holder=successor)
    assert_settled(successor, run_id, WINDOW, clocks.wall)


def test_an_already_successful_run_is_not_settled(owned: Any, tmp_path: Path) -> None:
    run_id, clocks = admitted(owned)
    passes = worker(owned, tmp_path, clocks)
    assert passes.run_once(owned.connection, owned.identity) == "succeeded"
    before = owned.connection.total_changes
    with pytest.raises(Refused, match="^run_terminal$"):
        settle(owned, run_id, clocks)
    assert owned.connection.total_changes == before
    assert read_run_stop_requests(owned.connection, workspace_id=WS, run_id=run_id) == ()


def test_a_run_closed_under_a_pending_stop_keeps_its_slot(owned: Any, tmp_path: Path) -> None:
    run_id, claim, clocks = expired(owned, tmp_path)
    # Another terminal writer: a generic scheduler settles over an unsettled stop by design.
    live.scheduler(owned).fail(claim, failure=live.FATAL)
    assert live.run_status(owned, run_id) == "failed" and b.stop_reason(owned, run_id) == WINDOW
    assert not shared.release_settled_summary_slot(
        owned.connection, owned.identity, workspace_id=WS,
        fencing_generation=owned.generation, released_at_us=clocks.wall,
    )
    with b.fenced(owned), pytest.raises(b.DB_REFUSED, match="carries an unsettled stop"):
        slots.append_release(
            owned.connection,
            slots.SlotRelease(
                workspace_id=WS, run_id=run_id, release_reason="local_execution_settled",
                released_at_us=clocks.wall,
                released_by_service_instance_id=owned.identity.service_instance_id,
                released_under_generation=owned.generation,
            ),
        )
    with pytest.raises(Refused, match="^run_terminal$"):
        settle(owned, run_id, clocks)
    assert worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity) == "idle"
    assert b.held(owned) == run_id


# --- user cancel against the internal stop -----------------------------------------------


def test_user_cancel_neither_settles_nor_blocks_the_internal_stop(
    owned: Any, tmp_path: Path
) -> None:
    run_id, _, clocks = expired(owned, tmp_path)
    later = FakeClock(wall=live.WALL)
    later.set_wall_time(datetime.fromtimestamp((clocks.wall + 3_600_000_000) / 1_000_000, UTC))
    served = app.dispatcher(
        owned, clock=later, tag="settle-cancel", releases=(app.release(), b.candidate_release())
    )
    # Before settlement: workflow.control adopts the stop, and storage refuses its lineage.
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        app.cancel(served, run_id)
    assert_untouched(owned, run_id)
    outcome = settle(owned, run_id, clocks)
    # After it: an ordinary cancel of a terminal Run, its own stop, nothing rewritten.
    answer = app.result(
        app.cancel(served, run_id, request_id="req-cancel-late", idempotency_key="idem-late")
    )
    assert answer["disposition"] == "cancellation_ignored_already_terminal"
    assert settle(owned, run_id, clocks) == outcome
    assert_settled(owned, run_id, WINDOW, clocks.wall)


# --- direct SQL: 0109 admits only the exact lineage ---------------------------------------


@pytest.mark.parametrize(
    ("forged", "admitted_"),
    [
        ({}, True),
        ({"settlement_audit": False}, False),
        ({"principal": "user-forger"}, False),
        ({"operation": "workflow.control"}, False),
        ({"audit_offset": 1}, False),
        ({"reason": "operator.cancelled"}, False),
    ],
    ids=["exact", "request_audit", "principal", "operation", "instant", "reason"],
)
def test_a_direct_settlement_needs_the_exact_lineage(
    owned: Any, tmp_path: Path, forged: dict[str, Any], admitted_: bool
) -> None:
    run_id, _, clocks = expired(owned, tmp_path)
    if admitted_:
        bypass(owned, run_id, clocks.wall)
        assert_settled(owned, run_id, WINDOW, clocks.wall)
        return
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall, **forged)
    assert_untouched(owned, run_id)


@pytest.mark.parametrize(
    "forged",
    [{"requested_by": "user-forger"}, {"reason": CONTENT}, {"reason": ATTEMPTS}],
    ids=["requester", "content_unproven", "attempts_unproven"],
)
def test_a_direct_settlement_of_a_forged_stop_is_refused(
    owned: Any, tmp_path: Path, forged: dict[str, Any]
) -> None:
    run_id, _, clocks = exited_without_stop(owned, tmp_path)
    forge_stop(owned, run_id, clocks.wall, **forged)
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


def test_a_direct_settlement_of_a_v1_run_is_refused(owned: Any, tmp_path: Path) -> None:
    _, v1_run, _, _ = h.claimed(owned, tmp_path)
    at_us = live.WALL_US + 20_000
    forge_stop(owned, v1_run, at_us)
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, v1_run, at_us)
    assert live.run_status(owned, v1_run) == "running"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("$.executionProfileDigest", "sha256:" + "a" * 64),
        ("$.componentImplementationDigests", {"workspace.activity.summary.write": "sha256:" + "b" * 64}),
        ("$.resourceBindingSnapshots", ["planted"]),
        ("$.modelPolicySnapshotRef", "planted"),
    ],
    ids=["profile", "implementation", "resources", "model_policy"],
)
def test_a_direct_settlement_needs_the_exact_candidate_binding(
    owned: Any, tmp_path: Path, path: str, value: Any
) -> None:
    """Corruption injection: 0035 keeps bindings append-only; removing that guard in this
    isolated database shows 0109 itself pins the candidate binding."""
    run_id, _, clocks = expired(owned, tmp_path)
    with authorised(owned.connection, mutations=True, ddl=True) as corruptor:
        corruptor.execute("DROP TRIGGER omnivia_guard_workflow_runtime_bindings_update")
        corruptor.execute(
            "UPDATE omnivia_workflow_runtime_bindings SET binding_json = "
            "json_set(binding_json, ?1, json(?2)), binding_byte_length = "
            "length(CAST(json_set(binding_json, ?1, json(?2)) AS BLOB)) "
            "WHERE workspace_id = ?3 AND run_id = ?4",
            (path, json.dumps(value), WS, run_id),
        )
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


def _ref(change: Any) -> Any:
    """The binding with its releaseRef replaced by `change(releaseRef)`."""
    return lambda binding: json.dumps(
        {**binding, "releaseRef": change(binding["releaseRef"])}, separators=(",", ":")
    )


def rebind(owned: Any, run_id: str, document: str) -> None:
    """Corruption injection: store `document` as the binding, its length and digest
    recomputed, with 0035's append-only guard removed in this isolated database."""
    raw = document.encode("utf-8")
    with authorised(owned.connection, mutations=True, ddl=True) as corruptor:
        corruptor.execute("DROP TRIGGER omnivia_guard_workflow_runtime_bindings_update")
        corruptor.execute(
            "UPDATE omnivia_workflow_runtime_bindings SET binding_json = ?, "
            "binding_byte_length = ?, binding_digest = ? "
            "WHERE workspace_id = ? AND run_id = ?",
            (document, len(raw), f"sha256:{hashlib.sha256(raw).hexdigest()}", WS, run_id),
        )


_FOREIGN_ID = "A0.b_c:d-" + "e" * 119  # 128 characters, every permitted class


@pytest.mark.parametrize(
    ("rewrite", "admitted_"),
    [
        (_ref(lambda ref: ref), True),
        (
            _ref(lambda ref: {"releaseId": _FOREIGN_ID, "manifestIdentity": "sha256:" + "d" * 64}),
            True,
        ),
        (
            lambda binding: json.dumps(
                {k: v for k, v in binding.items() if k != "releaseRef"}, separators=(",", ":")
            ),
            False,
        ),
        (_ref(lambda ref: [ref["releaseId"], ref["manifestIdentity"]]), False),
        (_ref(lambda ref: {"releaseId": ref["releaseId"]}), False),
        (_ref(lambda ref: {**ref, "signature": "planted"}), False),
        (_ref(lambda ref: {**ref, "releaseId": "-planted"}), False),
        (_ref(lambda ref: {**ref, "releaseId": "e" * 129}), False),
        (_ref(lambda ref: {**ref, "releaseId": "release\x00planted"}), False),
        (_ref(lambda ref: {**ref, "manifestIdentity": "sha256:" + "D" * 64}), False),
        # `json.loads` keeps the last of two members; 0109 counts both and wants one.
        (
            lambda binding: json.dumps(binding, separators=(",", ":"))[:-1]
            + ',"releaseRef":1}',
            False,
        ),
        # A valid releaseRef never stands in for the candidate guards before it: a
        # precedence slip (`AND 1 OR ...`) there would admit this noncandidate binding.
        (
            lambda binding: json.dumps(
                {**binding, "executionProfileDigest": "sha256:" + "a" * 64},
                separators=(",", ":"),
            ),
            False,
        ),
    ],
    ids=[
        "adopted_shape", "foreign_trust_on_first_binding_limitation", "absent", "non_object",
        "missing_key", "extra_key", "release_id", "release_id_too_long", "release_id_nul",
        "manifest_identity", "duplicate_member", "noncandidate_with_valid_release_ref",
    ],
)
def test_a_direct_settlement_needs_the_adopted_release_ref_shape(
    owned: Any, tmp_path: Path, rewrite: Any, admitted_: bool
) -> None:
    """Corruption injection, as above, on `releaseRef` alone; every other guard holds.

    For these documents, none of which repeats a key inside `releaseRef`, 0109 agrees
    with `is_adopted_summary_release` on shape and nothing more. The predicate takes a
    decoded mapping, so it cannot see a repeated key; the next test covers that. The foreign
    well-formed case is admitted by both: it is the documented trust-on-first-binding
    limitation (no release store, no signature re-verification), an activation gate and
    not an accepted product outcome.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    (stored, plan_hash) = one(
        owned,
        "SELECT wb.binding_json, w.plan_hash FROM omnivia_workflow_runtime_bindings wb "
        "JOIN omnivia_workflow_runs w ON w.workspace_id = wb.workspace_id "
        "AND w.run_id = wb.run_id WHERE wb.workspace_id = ? AND wb.run_id = ?",
        WS, run_id,
    )
    assert summary_release.is_adopted_summary_release(
        plan_hash=plan_hash, binding=json.loads(stored)
    )
    document = rewrite(json.loads(stored))
    assert summary_release.is_adopted_summary_release(
        plan_hash=plan_hash, binding=json.loads(document)
    ) is admitted_
    rebind(owned, run_id, document)
    if admitted_:
        bypass(owned, run_id, clocks.wall)
        assert_settled(owned, run_id, WINDOW, clocks.wall)
        return
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


@pytest.mark.parametrize("key", ["releaseId", "manifestIdentity"])
def test_a_repeated_release_ref_key_is_refused_by_sql_and_by_the_stored_binding_reader(
    owned: Any, tmp_path: Path, key: str
) -> None:
    """The stored text stays canonical but for one identical repeat inside `releaseRef`.

    Decoding collapses the repeat, so the predicate alone adopts it. The service refuses
    it earlier: its verified reader requires the stored text to be the canonical bytes of
    what it decoded. 0109 refuses it separately, by counting `releaseRef`'s members.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    (stored, plan_hash) = one(
        owned,
        "SELECT wb.binding_json, w.plan_hash FROM omnivia_workflow_runtime_bindings wb "
        "JOIN omnivia_workflow_runs w ON w.workspace_id = wb.workspace_id "
        "AND w.run_id = wb.run_id WHERE wb.workspace_id = ? AND wb.run_id = ?",
        WS, run_id,
    )
    binding = json.loads(stored)
    member = f'"{key}":{json.dumps(binding["releaseRef"][key])}'
    assert stored.count(member) == 1
    document = stored.replace(member, f"{member},{member}")
    assert json.loads(document) == binding
    assert summary_release.is_adopted_summary_release(
        plan_hash=plan_hash, binding=json.loads(document)
    )
    rebind(owned, run_id, document)
    with pytest.raises(StorageError, match="runtime binding is not canonical JSON"):
        read_runtime_definition_binding(owned.connection, workspace_id=WS, run_id=run_id)
    with pytest.raises(StorageError, match="runtime binding is not canonical JSON"):
        settle(owned, run_id, clocks)
    assert_untouched(owned, run_id)
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


# --- the candidate material: one occurrence of each member, of its own JSON type ----------


_COMPONENT = "workspace.activity.summary.write"
_NONCANDIDATE = {
    "effectivePolicyDigest": "sha256:" + "a" * 64,
    "executionProfileDigest": "sha256:" + "a" * 64,
    "componentImplementationDigests": {_COMPONENT: "sha256:" + "b" * 64},
    "resourceBindingSnapshots": ["planted"],
}


def stored_binding(owned: Any, run_id: str) -> tuple[str, str]:
    """The stored binding text and the Run's plan address."""
    return one(
        owned,
        "SELECT wb.binding_json, w.plan_hash FROM omnivia_workflow_runtime_bindings wb "
        "JOIN omnivia_workflow_runs w ON w.workspace_id = wb.workspace_id "
        "AND w.run_id = wb.run_id WHERE wb.workspace_id = ? AND wb.run_id = ?",
        WS, run_id,
    )


def extracted(owned: Any, run_id: str, key: str) -> Any:
    """What SQLite's path read, the one 0109 compares, returns from the stored row."""
    return one(
        owned,
        "SELECT json_extract(binding_json, ?) FROM omnivia_workflow_runtime_bindings "
        "WHERE workspace_id = ? AND run_id = ?",
        f"$.{key}", WS, run_id,
    )[0]


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def assert_refused_over_binding(owned: Any, run_id: str, clocks: b.Clocks, reason: str) -> None:
    """The verified reader and the service refuse the stored binding, and so does 0109."""
    with pytest.raises(StorageError, match=reason):
        read_runtime_definition_binding(owned.connection, workspace_id=WS, run_id=run_id)
    with pytest.raises(StorageError, match=reason):
        settle(owned, run_id, clocks)
    assert_untouched(owned, run_id)
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)


@pytest.mark.parametrize("candidate", ["first", "last"])
@pytest.mark.parametrize(
    ("key", "respelled"),
    [
        *((key, key) for key in _NONCANDIDATE),
        # One name to every JSON decoder, spelled two ways: a repeat all the same.
        ("executionProfileDigest", r"executionProfileDigest"),
    ],
    ids=["policy", "profile", "implementations", "resources", "profile_escaped_spelling"],
)
def test_a_repeated_candidate_member_is_refused(
    owned: Any, tmp_path: Path, key: str, respelled: str, candidate: str
) -> None:
    """0035 stores a repeated member (`json(x) = x` keeps both). SQLite's path reads take
    the first occurrence and `json.loads` the last, so with the candidate value first, a
    path read alone sees the candidate while the decoder sees the other. Both orders are
    refused.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    stored, plan_hash = stored_binding(owned, run_id)
    binding = json.loads(stored)
    first, second = binding[key], _NONCANDIDATE[key]
    if candidate == "last":
        first, second = second, first
    member = f'"{key}":{_compact(binding[key])}'
    assert stored.count(member) == 1
    document = (
        stored.replace(member, f'"{key}":{_compact(first)}')[:-1]
        + f',"{respelled}":{_compact(second)}}}'
    )
    assert json.loads(document) == {**binding, key: second}
    assert summary_release.is_adopted_summary_release(
        plan_hash=plan_hash, binding=json.loads(document)
    ) is (candidate == "last")
    rebind(owned, run_id, document)
    read = extracted(owned, run_id, key)
    assert (read if isinstance(first, str) else json.loads(read)) == first
    assert_refused_over_binding(owned, run_id, clocks, "runtime binding is not canonical JSON")


@pytest.mark.parametrize("candidate", ["first", "last"])
@pytest.mark.parametrize(
    "respelled",
    [_COMPONENT, r"workspace.activity.summary.write"],
    ids=["plain", "escaped_spelling"],
)
def test_a_repeated_component_key_fails_the_exact_object_comparison(
    owned: Any, tmp_path: Path, respelled: str, candidate: str
) -> None:
    """A nested repeat needs no count of its own: `json_extract` renders the whole object,
    both occurrences included, which is never the one-member text 0109 compares with.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    stored, _ = stored_binding(owned, run_id)
    pins = json.loads(stored)["componentImplementationDigests"]
    assert list(pins) == [_COMPONENT]
    first, second = pins[_COMPONENT], "sha256:" + "b" * 64
    if candidate == "last":
        first, second = second, first
    member = f'"componentImplementationDigests":{_compact(pins)}'
    assert stored.count(member) == 1
    document = stored.replace(
        member,
        f'"componentImplementationDigests":{{"{_COMPONENT}":"{first}","{respelled}":"{second}"}}',
    )
    assert json.loads(document)["componentImplementationDigests"] == {_COMPONENT: second}
    rebind(owned, run_id, document)
    rendered = extracted(owned, run_id, "componentImplementationDigests")
    assert len(json.loads(rendered, object_pairs_hook=list)) == 2
    assert_refused_over_binding(owned, run_id, clocks, "runtime binding is not canonical JSON")


@pytest.mark.parametrize(
    "values", [(None, "planted"), ("planted", None)], ids=["null_first", "null_last"]
)
def test_a_repeated_model_policy_member_fails_the_absence_check(
    owned: Any, tmp_path: Path, values: tuple[str | None, str | None]
) -> None:
    """The candidate names no model policy, and `json_type` is SQL NULL only for an absent
    member: a first occurrence holding JSON `null` already reads as present.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    stored, _ = stored_binding(owned, run_id)
    document = stored[:-1] + "".join(
        f',"modelPolicySnapshotRef":{_compact(value)}' for value in values
    ) + "}"
    assert json.loads(document)["modelPolicySnapshotRef"] == values[1]
    rebind(owned, run_id, document)
    assert_refused_over_binding(owned, run_id, clocks, "runtime binding is not canonical JSON")


@pytest.mark.parametrize("key", ["componentImplementationDigests", "resourceBindingSnapshots"])
def test_a_candidate_container_stored_as_a_string_is_refused(
    owned: Any, tmp_path: Path, key: str
) -> None:
    """No key repeats here. `json_extract` returns an object or array as the very text a
    string holding it returns, so 0109 pins each container's JSON type too. The stored
    text stays canonical; contract validation is what makes the reader refuse it.
    """
    run_id, _, clocks = expired(owned, tmp_path)
    stored, plan_hash = stored_binding(owned, run_id)
    binding = json.loads(stored)
    text = _compact(binding[key])
    member = f'"{key}":{text}'
    assert stored.count(member) == 1
    document = stored.replace(member, f'"{key}":{json.dumps(text)}')
    assert json.loads(document) == {**binding, key: text}
    assert not summary_release.is_adopted_summary_release(
        plan_hash=plan_hash, binding=json.loads(document)
    )
    rebind(owned, run_id, document)
    assert extracted(owned, run_id, key) == text
    assert_refused_over_binding(
        owned, run_id, clocks, "not a valid RuntimeDefinitionBinding"
    )


# --- effects: read as the effect head reads them -----------------------------------------


_EFFECT_GUARDS = (
    "omnivia_guard_runtime_effect_intents_insert",
    "omnivia_guard_runtime_effect_settlements_insert",
    "omnivia_guard_runtime_effect_settlements_one_chain",
    "omnivia_guard_runtime_effect_reconciliations_insert",
    "omnivia_guard_runtime_effect_reconciliations_one_chain",
)


def plant_effect(
    owned: Any, claim: RuntimeClaim, at_us: int, settlements: dict[str, str],
    links: tuple[tuple[str, str, str], ...],
) -> None:
    """Corruption injection: no governed effect writer exists in this lane (an intent
    needs a capability grant), so one intent and its chain are planted with their guards
    and foreign keys off, in this isolated database only."""
    audit_ref = budget._stop_ids(WS, claim.run_id)[1]
    with authorised(owned.connection, mutations=True, ddl=True) as corruptor:
        corruptor.execute("PRAGMA foreign_keys = OFF")
        for name in _EFFECT_GUARDS:
            corruptor.execute(f"DROP TRIGGER IF EXISTS {name}")
        corruptor.execute(
            "INSERT INTO omnivia_runtime_effect_intents (workspace_id, effect_intent_id, "
            "run_id, run_step_id, attempt_id, capability_id, capability_grant_id, "
            "effect_kind, idempotency_key, request_digest, declared_at_us) "
            "VALUES (?, 'intent-planted', ?, ?, ?, 'cap-planted', 'grant-planted', "
            "'planted.effect', 'idem-planted', ?, ?)",
            (WS, claim.run_id, claim.run_step_id, claim.runtime_attempt_id,
             "sha256:" + "c" * 64, at_us),
        )
        for settlement_id, outcome in settlements.items():
            corruptor.execute(
                "INSERT INTO omnivia_runtime_effect_settlements (workspace_id, "
                "effect_settlement_id, run_id, effect_intent_id, outcome, effect_receipt_id, "
                "settled_at_us, reason, audit_ref) "
                "VALUES (?, ?, ?, 'intent-planted', ?, ?, ?, 'planted', ?)",
                (WS, settlement_id, claim.run_id, outcome,
                 f"receipt-{settlement_id}" if outcome == "committed" else None,
                 at_us, audit_ref),
            )
        for number, (source, outcome, result) in enumerate(links):
            corruptor.execute(
                "INSERT INTO omnivia_runtime_effect_reconciliations (workspace_id, "
                "effect_reconciliation_id, run_id, effect_intent_id, "
                "source_effect_settlement_id, outcome, effect_receipt_id, "
                "resulting_effect_settlement_id, reconciled_at_us, reconciled_by, audit_ref) "
                "VALUES (?, ?, ?, 'intent-planted', ?, ?, ?, ?, ?, 'core-service', ?)",
                (WS, f"recon-planted-{number}", claim.run_id, source, outcome,
                 f"receipt-{result}" if outcome == "APPLIED" else None, result,
                 at_us, audit_ref),
            )
        corruptor.execute("PRAGMA foreign_keys = ON")


@pytest.mark.parametrize(
    ("settlements", "links", "admitted_"),
    [
        ({"set-u": "unknown", "set-c": "committed"}, (("set-u", "APPLIED", "set-c"),), True),
        ({"set-c": "not_committed"}, (), True),
        ({"set-u": "unknown"}, (), False),
        (
            {"set-u": "unknown", "set-c": "committed", "set-n": "not_committed"},
            (("set-u", "APPLIED", "set-c"), ("set-u", "NOT_APPLIED", "set-n")),
            False,
        ),
        (
            {"set-u": "unknown", "set-p": "unknown"},
            (("set-u", "PARTIAL", "set-p"),),
            False,
        ),
    ],
    ids=["reconciled_unknown", "never_unknown", "unresolved", "branched", "partial_head"],
)
def test_effects_block_settlement_exactly_when_their_head_is_unresolved(
    owned: Any, tmp_path: Path, settlements: dict[str, str],
    links: tuple[tuple[str, str, str], ...], admitted_: bool,
) -> None:
    run_id, claim, clocks = expired(owned, tmp_path)
    plant_effect(owned, claim, clocks.wall, settlements, links)
    if admitted_:
        settle(owned, run_id, clocks)
        assert_settled(owned, run_id, WINDOW, clocks.wall)
        return
    with pytest.raises(Refused, match="^effects_unresolved$"):
        worker(owned, tmp_path, clocks).run_once(owned.connection, owned.identity)
    assert_untouched(owned, run_id)
    with pytest.raises(sqlite3.IntegrityError, match=NO_LINEAGE):
        bypass(owned, run_id, clocks.wall)
    assert_untouched(owned, run_id)
