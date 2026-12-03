"""Durable budget/deadline enforcement for Runs bound to the candidate summary policy.

Real governed scratch databases: the candidate release is admitted through `workflow.start`,
claimed through the production scheduler, dispatched through the disabled producer driver
and written by the Core custody writer. Clocks are injected so the window, its boundary,
wall-clock shifts and lost continuity can be stated exactly. Nothing here activates the
worker, approves a profile or names a provider.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_summary_producer_b2_harness as h
import test_summary_release_publication as app_release
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.ownership.fencing import StaleGeneration, fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service import chat_summary_artifact as summary_writer
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import summary_release as release
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.handlers.workflow import WorkflowRelease
from omnivia_core_runtime.service.runtime_scheduler import (
    RuntimeClaim,
    RuntimeScheduler,
)
from omnivia_core_runtime.service.summary_runtime_worker import (
    SummaryImplementationRegistry,
    SummaryRuntimeWorker,
    summary_runtime_scheduler,
)
from omnivia_core_runtime.storage import summary_execution_budget as rows
from omnivia_core_runtime.storage import workspace_execution_slots as slots
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request

WS = h.WS
VIEWER = h.VIEWER
REFERENCE = h.REFERENCE
TITLE = "Weekly activity summary"
WINDOW_MS = 300_000
LIMIT = 262_144
CANDIDATE = plan.workspace_summary_candidate_policy_digest()
#: The candidate policy's address as a literal, and the one row 0108 seeds.
CANDIDATE_DIGEST = "sha256:e080843ae8e6266657a2cdbe8613dd94548c25d5d0b89f82d6f7a293d2aaebec"
CHAT_LEDGERS = (
    "omnivia_b2_run_dispatch_windows",
    "omnivia_b2_run_dispatch_attempts",
    "omnivia_b2_generated_content_observations",
)
DB_REFUSED = (sqlite3.DatabaseError, StorageError)


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


class Clocks:
    """One process's monotonic and wall clocks, moved independently."""

    def __init__(self, wall_us: int, continuity: str = "clock-test-process") -> None:
        self.mono = 10**12
        self.wall = wall_us
        self.continuity = continuity

    @property
    def clock(self) -> budget.ExecutionClock:
        return budget.ExecutionClock(
            self.continuity, monotonic_ns=lambda: self.mono, wall_us=lambda: self.wall
        )

    def advance(self, *, ms: int = 0, ns: int = 0) -> None:
        self.mono += ms * 1_000_000 + ns
        self.wall += ms * 1000 + ns // 1000


def candidate_release() -> WorkflowRelease:
    return WorkflowRelease(
        plan=plan.workspace_summary_plan(),
        material={
            "releaseRef": {
                "releaseId": "release-c11-candidate",
                "manifestIdentity": app_release.identity_of(
                    app_release.publish(**release.summary_release_claim(candidate=True))
                ),
            },
            **plan.workspace_summary_candidate_release_material(),
        },
    )


def claimed(
    owned: m1.Owned,
) -> tuple[app.ApplicationDispatcher, str, RuntimeScheduler, RuntimeClaim, Clocks]:
    served = app.dispatcher(owned, releases=(app.release(), candidate_release()))
    source = h.start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-budget-source")
    h.complete_both(owned, source)
    run_id = h.summary_run(owned, served, "idem-budget-summary")
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    return served, run_id, scheduler, claim, Clocks(claim.claimed_at_us + 20_000)


def text(window: Any, rows_: Any, initiating_user_id: str) -> str:
    return "# weekly summary\n"


def dispatch(
    owned: m1.Owned, claim: RuntimeClaim, tmp_path: Path, clocks: Clocks, **overrides: Any
) -> driver.SummaryProducerOutcome:
    named: dict[str, Any] = {
        "blobs_root": tmp_path / "blobs",
        "summariser": text,
        "initiating_user_id": VIEWER,
        "reference_id": REFERENCE,
        "title": TITLE,
        "declared_at_us": claim.claimed_at_us + 10_000,
        "clock": clocks.clock,
        **overrides,
    }
    return driver.dispatch_summary_claim(owned.connection, owned.identity, claim=claim, **named)


def count(owned: m1.Owned, table: str) -> int:
    return int(owned.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def ordinals(owned: m1.Owned, run_id: str) -> list[int]:
    return [
        int(row[0])
        for row in owned.connection.execute(
            "SELECT ordinal FROM omnivia_summary_execution_attempts "
            "WHERE workspace_id = ? AND run_id = ? ORDER BY ordinal",
            (WS, run_id),
        )
    ]


def stop_reason(owned: m1.Owned, run_id: str) -> str | None:
    stop = read_unsettled_stop_request(owned.connection, workspace_id=WS, run_id=run_id)
    return None if stop is None else stop.reason


def held(owned: m1.Owned) -> str | None:
    slot = slots.read_active_slot(owned.connection, workspace_id=WS)
    return None if slot is None else slot.run_id


def unexited(owned: m1.Owned, run_id: str) -> int | None:
    return slots.unexited_entries(owned.connection, workspace_id=WS, run_id=run_id)


def nothing_published(owned: m1.Owned) -> bool:
    return (
        count(owned, "omnivia_runtime_artifacts") == 0
        and owned.connection.execute(
            "SELECT COUNT(*) FROM chat_artifact_references WHERE lifecycle = 'ready'"
        ).fetchone()[0]
        == 0
    )


def fenced(owned: m1.Owned) -> Any:
    return fenced_transaction(
        owned.connection, owned.identity, workspace_id=WS, fencing_generation=owned.generation
    )


# --- the candidate: a new versioned address beside v1 ---------------------------------


def test_the_candidate_is_a_new_draft_address_and_v1_is_unchanged(owned: m1.Owned) -> None:
    assert CANDIDATE == CANDIDATE_DIGEST
    assert plan.workspace_summary_policy_digest() == (
        "sha256:2d46207c4ec2de12ad9d4a8111457384c1f1682b7d2478b632cbc4d50d2f6e19"
    )
    assert plan.WORKSPACE_SUMMARY_POLICY["enforcedCeilings"] == []
    profile = plan.workspace_summary_candidate_profile()
    profile.verify_content_hash()
    assert (profile.version, profile.trust_state, profile.policy_defaults_ref) == (
        "2.0.0", plan.workspace_summary_profile().trust_state, CANDIDATE,
    )
    assert plan.WORKSPACE_SUMMARY_CANDIDATE_POLICY["providerTokens"] == "not_applicable"
    # App Release can publish either exact claim; each is adopted as its own material.
    publication = app_release.publish(**release.summary_release_claim(candidate=True))
    adopted = release.verify_summary_release(
        publication, trust_anchors=(app_release.anchor(),), verification_time=app.WALL
    )
    assert adopted.material["effectivePolicyDigest"] == CANDIDATE
    assert release.is_adopted_summary_release(
        plan_hash=plan.workspace_summary_plan().content_hash, binding=adopted.material
    )
    # 0108 seeds exactly the candidate's limits, under exactly its address.
    assert owned.connection.execute(
        "SELECT policy_digest, execution_window_ms, attempt_limit, content_limit_bytes "
        "FROM omnivia_summary_budget_policies"
    ).fetchall() == [(CANDIDATE_DIGEST, WINDOW_MS, 8, LIMIT)]


def test_a_v1_run_records_no_budget(owned: m1.Owned, tmp_path: Path) -> None:
    _, claim = h.claimed_under(owned, h.bound())
    assert h.dispatch(owned.connection, owned, claim, tmp_path).status == driver.OUTCOME_SUCCEEDED
    assert count(owned, "omnivia_summary_execution_budgets") == 0


# --- one budget per Run, frozen at first dispatch -------------------------------------


def test_a_candidate_run_reserves_observes_and_publishes_within_its_budget(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, scheduler, claim, clocks = claimed(owned)
    first_wall = clocks.wall
    outcome = dispatch(owned, claim, tmp_path, clocks)
    assert outcome.status == driver.OUTCOME_SUCCEEDED and outcome.card is not None
    frozen = rows.read_budget(owned.connection, workspace_id=WS, run_id=run_id)
    assert frozen is not None
    assert (
        frozen.policy_digest,
        frozen.first_dispatch_at_us,
        frozen.deadline_at_us,
        frozen.clock_continuity_id,
        frozen.monotonic_anchor_ns,
        frozen.attempt_limit,
        frozen.content_limit_bytes,
    ) == (CANDIDATE, first_wall, first_wall + WINDOW_MS * 1000, clocks.continuity, 10**12, 8, LIMIT)
    assert ordinals(owned, run_id) == [1]
    observation = rows.read_observation(
        owned.connection,
        workspace_id=WS,
        attempt_id=claim.runtime_attempt_id,
        source_id=rows.SOURCE_SUMMARY_TEXT,
    )
    assert observation is not None
    assert (observation.decision, observation.admitted_length_bytes) == (
        rows.DECISION_ADMITTED, len(b"# weekly summary\n"),
    )
    # The deterministic route names no provider: Chat's ledgers stay empty, and no token,
    # usage or provider identity exists anywhere for this Run.
    assert all(count(owned, table) == 0 for table in CHAT_LEDGERS)
    assert scheduler.complete(claim, result_kind="runtime_completion", result={}) is None
    assert unexited(owned, run_id) == 0


@pytest.mark.parametrize(
    ("advance_ns", "succeeds"),
    [(WINDOW_MS * 1_000_000 - 1, True), (WINDOW_MS * 1_000_000, False)],
    ids=["one_ns_before", "exact_deadline"],
)
def test_the_deadline_instant_itself_is_expired(
    owned: m1.Owned, tmp_path: Path, advance_ns: int, succeeds: bool
) -> None:
    _, _, _, claim, clocks = claimed(owned)

    def late(window: Any, rows_: Any, initiating_user_id: str) -> str:
        clocks.mono += advance_ns  # monotonic only: the wall clock says nothing new
        return "# weekly summary\n"

    if succeeds:
        assert dispatch(owned, claim, tmp_path, clocks, summariser=late).status == (
            driver.OUTCOME_SUCCEEDED
        )
        return
    with pytest.raises(driver.SummaryProducerRefused, match="^execution_window_expired$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=late)
    assert nothing_published(owned) and not (tmp_path / "blobs").exists()


@pytest.mark.parametrize(
    ("wall_shift_ms", "succeeds"),
    [(-3_600_000, True), (WINDOW_MS + 1, False)],
    ids=["wall_backward_cannot_extend", "wall_forward_can_only_shorten"],
)
def test_wall_clock_shifts_never_enlarge_the_window(
    owned: m1.Owned, tmp_path: Path, wall_shift_ms: int, succeeds: bool
) -> None:
    _, _, _, claim, clocks = claimed(owned)

    def shifted(window: Any, rows_: Any, initiating_user_id: str) -> str:
        clocks.wall += wall_shift_ms * 1000
        clocks.mono += 1_000_000  # 1 ms of real elapsed time
        return "# weekly summary\n"

    if succeeds:
        assert dispatch(owned, claim, tmp_path, clocks, summariser=shifted).status == (
            driver.OUTCOME_SUCCEEDED
        )
    else:
        with pytest.raises(driver.SummaryProducerRefused, match="^execution_window_expired$"):
            dispatch(owned, claim, tmp_path, clocks, summariser=shifted)
        assert nothing_published(owned)


def _advancing(function: Any, clocks: Clocks) -> Any:
    def crossing(*args: Any, **kwargs: Any) -> Any:
        result = function(*args, **kwargs)
        clocks.advance(ms=WINDOW_MS)
        return result

    return crossing


@pytest.mark.parametrize("boundary", ["source", "formatter", "observation", "blob"])
def test_a_deadline_crossing_blocks_every_later_effect_and_requests_a_stop(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    overrides: dict[str, Any] = {}
    if boundary == "source":
        # Crossed after the window is read, before the rows are: no source read follows.
        monkeypatch.setattr(
            driver.windows,
            "scheduled_window_for_run",
            _advancing(driver.windows.scheduled_window_for_run, clocks),
        )
        monkeypatch.setattr(driver.windows, "read_window_rows", h.forbidden)
        overrides["summariser"] = h.forbidden
    elif boundary == "formatter":
        overrides["summariser"] = _advancing(text, clocks)
    elif boundary == "observation":
        monkeypatch.setattr(budget, "observe_output", _advancing(budget.observe_output, clocks))
    else:
        monkeypatch.setattr(
            summary_writer, "publish_blob", _advancing(summary_writer.publish_blob, clocks)
        )
    with pytest.raises(
        (driver.SummaryProducerRefused, summary_writer.SummaryArtifactRefused),
        match="^execution_window_expired$",
    ):
        dispatch(owned, claim, tmp_path, clocks, **overrides)
    # No 0019 row, no ready reference; bytes exist only when the blob was the last effect.
    assert nothing_published(owned)
    assert (tmp_path / "blobs").exists() is (boundary == "blob")
    if boundary == "formatter":
        observed = rows.read_observation(
            owned.connection,
            workspace_id=WS,
            attempt_id=claim.runtime_attempt_id,
            source_id=rows.SOURCE_SUMMARY_TEXT,
        )
        assert observed is not None
        assert (observed.decision, observed.admitted_length_bytes) == (
            rows.DECISION_REFUSED_WINDOW, 0,
        )
    # A stop intent, not a settlement: the Run is live, the exit proved, the slot held.
    assert stop_reason(owned, run_id) == "summary.execution_window_expired"
    assert live.run_status(owned, run_id) == "running"
    assert unexited(owned, run_id) == 0 and held(owned) == run_id


class SteppingClock:
    """A monotonic clock that reads `anchor`, then `anchor + step` on every later read."""

    def __init__(self, wall_us: int, step_ns: int) -> None:
        self.reads = 0
        self.wall = wall_us
        self.step_ns = step_ns

    def monotonic_ns(self) -> int:
        self.reads += 1
        return 10**12 + (0 if self.reads == 1 else self.step_ns)

    @property
    def clock(self) -> budget.ExecutionClock:
        return budget.ExecutionClock(
            "clock-test-process", monotonic_ns=self.monotonic_ns, wall_us=lambda: self.wall
        )


@pytest.mark.parametrize(
    ("step_ns", "reserved"),
    [(WINDOW_MS * 1_000_000 - 1, True), (WINDOW_MS * 1_000_000, False)],
    ids=["one_ns_before", "exact_deadline"],
)
def test_a_newly_frozen_window_is_reproved_before_its_first_reservation(
    owned: m1.Owned, step_ns: int, reserved: bool
) -> None:
    """Time read after the anchor counts: the first reservation is not exempt."""
    _, run_id, _, claim, clocks = claimed(owned)
    stepping = SteppingClock(clocks.wall, step_ns)

    def reserve() -> Any:
        with fenced(owned):
            _hold(owned, claim)
            return budget.reserve_attempt(
                owned.connection, workspace_id=WS, run_id=run_id,
                run_step_id=claim.run_step_id, attempt_id=claim.runtime_attempt_id,
                service_instance_id=owned.identity.service_instance_id,
                fencing_generation=owned.generation, clock=stepping.clock,
            )

    if reserved:
        assert reserve().ordinal == 1
        return
    with pytest.raises(budget.BudgetRefused, match="^execution_window_expired$"):
        reserve()
    # The refusal rolled the whole transaction back: no slot, budget or attempt exists.
    assert count(owned, "omnivia_summary_execution_budgets") == 0
    assert ordinals(owned, run_id) == [] and held(owned) is None


# --- attempts -------------------------------------------------------------------------


def _retry(scheduler: RuntimeScheduler, claim: RuntimeClaim) -> RuntimeClaim:
    retried = scheduler.fail(claim, failure=live.RETRYABLE)
    assert retried is not None
    return retried


def broken(*args: Any, **kwargs: Any) -> str:
    raise RuntimeError("summariser failed")


def test_eight_attempts_are_reserved_and_the_ninth_is_refused(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A test-only retry allowance so the scheduler can open nine real runtime attempts;
    # the budget, not the job, is what refuses the ninth.
    monkeypatch.setattr(RuntimeScheduler, "_attempt_budget", lambda self, job_id: 20)
    _, run_id, scheduler, claim, clocks = claimed(owned)
    for number in range(1, 9):
        with pytest.raises(RuntimeError, match="summariser failed"):
            dispatch(owned, claim, tmp_path, clocks, summariser=broken)
        assert ordinals(owned, run_id) == list(range(1, number + 1))
        claim = _retry(scheduler, claim)
    with pytest.raises(driver.SummaryProducerRefused, match="^attempts_exhausted$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=h.forbidden)
    assert ordinals(owned, run_id) == list(range(1, 9))
    assert count(owned, "omnivia_workspace_execution_entries") == 8
    assert stop_reason(owned, run_id) == "summary.attempts_exhausted"


def test_a_replay_of_one_attempt_consumes_nothing_and_a_live_one_is_not_reentered(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    with pytest.raises(RuntimeError):
        dispatch(owned, claim, tmp_path, clocks, summariser=broken)
    assert dispatch(owned, claim, tmp_path, clocks).status == driver.OUTCOME_SUCCEEDED
    assert ordinals(owned, run_id) == [1]
    # Another Run/step for the same runtime attempt is a conflict, never a fresh ordinal.
    with fenced(owned), pytest.raises(budget.BudgetRefused, match="^budget_conflict$"):
        budget.reserve_attempt(
            owned.connection,
            workspace_id=WS,
            run_id=run_id,
            run_step_id="another-step",
            attempt_id=claim.runtime_attempt_id,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation,
            clock=clocks.clock,
        )


class Crash(BaseException):
    """A process dying mid-step: no exit is proved."""


@pytest.mark.parametrize("boundary", ["reservation", "observation", "publication"])
def test_a_crash_never_restores_spent_capacity_or_releases_the_slot(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    with monkeypatch.context() as patch:
        if boundary == "reservation":
            patch.setattr(driver.windows, "read_window_rows", _raising(Crash))
        elif boundary == "observation":
            patch.setattr(budget, "observe_output", _after(budget.observe_output, Crash))
        else:
            patch.setattr(summary_writer, "publish_blob", _after(summary_writer.publish_blob, Crash))
        with pytest.raises(Crash):
            dispatch(owned, claim, tmp_path, clocks)
    spent = (ordinals(owned, run_id), rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id))
    assert spent == ([1], 0 if boundary == "reservation" else len(b"# weekly summary\n"))
    # The same attempt cannot enter a second execution while its first never exited.
    with pytest.raises(driver.SummaryProducerRefused, match="^execution_in_progress$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=h.forbidden)
    assert (ordinals(owned, run_id), rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id)) == spent
    assert nothing_published(owned) and unexited(owned, run_id) == 1 and held(owned) == run_id
    scheduler = live.scheduler(owned)
    assert not shared.release_settled_summary_slot(
        owned.connection, owned.identity, workspace_id=WS,
        fencing_generation=owned.generation, released_at_us=scheduler._now_us(),
    )


def _raising(error: type[BaseException]) -> Any:
    def raising(*args: Any, **kwargs: Any) -> Any:
        raise error("crashed")

    return raising


def _after(function: Any, error: type[BaseException]) -> Any:
    def after(*args: Any, **kwargs: Any) -> Any:
        function(*args, **kwargs)
        raise error("crashed after the effect committed")

    return after


def test_a_restart_cannot_measure_or_reset_the_window(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, scheduler, claim, clocks = claimed(owned)
    with pytest.raises(RuntimeError):
        dispatch(owned, claim, tmp_path, clocks, summariser=broken)
    retried = _retry(scheduler, claim)
    # A new process: its continuity cannot measure elapsed time, even with a fresh wall
    # clock that reads well inside the original window.
    restarted = Clocks(clocks.wall, continuity="clock-another-process")
    with pytest.raises(driver.SummaryProducerRefused, match="^clock_continuity_lost$"):
        dispatch(owned, retried, tmp_path, restarted, summariser=h.forbidden)
    assert ordinals(owned, run_id) == [1]
    assert stop_reason(owned, run_id) == "summary.clock_continuity_lost"
    frozen = rows.read_budget(owned.connection, workspace_id=WS, run_id=run_id)
    assert frozen is not None and frozen.clock_continuity_id == clocks.continuity


def test_a_retry_in_the_same_process_consumes_the_same_window(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, scheduler, claim, clocks = claimed(owned)
    with pytest.raises(RuntimeError):
        dispatch(owned, claim, tmp_path, clocks, summariser=broken)
    first = rows.read_budget(owned.connection, workspace_id=WS, run_id=run_id)
    clocks.advance(ms=WINDOW_MS - 1)
    retried = _retry(scheduler, claim)
    assert dispatch(owned, retried, tmp_path, clocks).status == driver.OUTCOME_SUCCEEDED
    assert ordinals(owned, run_id) == [1, 2]
    assert rows.read_budget(owned.connection, workspace_id=WS, run_id=run_id) == first


# --- content --------------------------------------------------------------------------


FIRST_BYTES = 200_000
#: 100,000 two-byte characters: 200,000 encoded bytes, not 100,000.
FIRST_TEXT = "é" * (FIRST_BYTES // 2)


def _admitted_then_retried(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_text: str
) -> tuple[str, RuntimeClaim, RuntimeScheduler, Clocks]:
    """Attempt 1 genuinely admits `first_text` while open, then fails before publishing;
    the retry opens attempt 2, not yet reserved."""
    _, run_id, scheduler, claim, clocks = claimed(owned)
    with monkeypatch.context() as patch:
        patch.setattr(budget, "observe_output", _after(budget.observe_output, RuntimeError))
        with pytest.raises(RuntimeError, match="crashed after the effect committed"):
            dispatch(
                owned, claim, tmp_path, clocks,
                summariser=lambda window, rows_, initiating_user_id: first_text,
            )
    assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == len(
        first_text.encode()
    )
    assert unexited(owned, run_id) == 0 and nothing_published(owned)
    return run_id, _retry(scheduler, claim), scheduler, clocks


def observe(owned: m1.Owned, claim: RuntimeClaim, content: bytes, clocks: Clocks) -> Any:
    return budget.observe_output(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
        attempt_id=claim.runtime_attempt_id,
        content=content,
        clock=clocks.clock,
    )


@pytest.mark.parametrize(
    ("second_bytes", "admitted"),
    [(LIMIT - FIRST_BYTES - 1, True), (LIMIT - FIRST_BYTES, True), (LIMIT - FIRST_BYTES + 1, False)],
    ids=["below", "at", "above"],
)
def test_all_attempts_share_one_utf8_allowance(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_bytes: int,
    admitted: bool,
) -> None:
    run_id, second, _, clocks = _admitted_then_retried(owned, tmp_path, monkeypatch, FIRST_TEXT)
    produced = "x" * second_bytes

    def formatter(window: Any, rows_: Any, initiating_user_id: str) -> str:
        return produced

    if admitted:
        outcome = dispatch(owned, second, tmp_path, clocks, summariser=formatter)
        assert outcome.status == driver.OUTCOME_SUCCEEDED
        assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == (
            FIRST_BYTES + second_bytes
        )
        assert ordinals(owned, run_id) == [1, 2]
        return
    with pytest.raises(driver.SummaryProducerRefused, match="^content_budget_exceeded$"):
        dispatch(owned, second, tmp_path, clocks, summariser=formatter)
    assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == FIRST_BYTES
    assert nothing_published(owned) and not (tmp_path / "blobs").exists()
    assert stop_reason(owned, run_id) == "summary.content_budget_exceeded"
    # The exact replay of the refused observation returns its decision; other bytes for
    # the same attempt and source conflict.
    with pytest.raises(budget.BudgetRefused, match="^content_budget_exceeded$"):
        observe(owned, second, produced.encode(), clocks)
    with pytest.raises(budget.BudgetRefused, match="^observation_conflict$"):
        observe(owned, second, b"x", clocks)


@pytest.mark.parametrize(
    ("size", "admitted"), [(LIMIT - 1, True), (LIMIT, True), (LIMIT + 1, False)],
    ids=["below", "at", "above"],
)
def test_the_byte_boundary_is_encoded_utf8_and_an_overrun_stores_metadata_only(
    owned: m1.Owned, tmp_path: Path, size: int, admitted: bool
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    produced = "é" * (size // 2) + "x" * (size % 2)  # far fewer characters than bytes
    assert len(produced.encode()) == size

    def formatter(window: Any, rows_: Any, initiating_user_id: str) -> str:
        return produced

    if admitted:
        assert dispatch(owned, claim, tmp_path, clocks, summariser=formatter).status == (
            driver.OUTCOME_SUCCEEDED
        )
        assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == size
        return
    with pytest.raises(driver.SummaryProducerRefused, match="^content_budget_exceeded$"):
        dispatch(owned, claim, tmp_path, clocks, summariser=formatter)
    observed = rows.read_observation(
        owned.connection, workspace_id=WS, attempt_id=claim.runtime_attempt_id,
        source_id=rows.SOURCE_SUMMARY_TEXT,
    )
    assert observed is not None
    assert (observed.decision, observed.observed_length_bytes, observed.admitted_length_bytes) == (
        rows.DECISION_REFUSED_CONTENT, LIMIT + 1, 0,
    )
    assert observed.content_digest == budget.digest_of(produced.encode())
    assert nothing_published(owned) and not (tmp_path / "blobs").exists()
    # The local byte boundary requests the Run's stop too, after the refusal was recorded.
    assert stop_reason(owned, run_id) == "summary.content_budget_exceeded"


def test_the_aggregate_is_reproved_in_the_writer_lock_across_attempts(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that read the total before attempt 1's admission cannot oversubscribe:
    the 0108 guard re-sums every attempt inside the writer lock."""
    run_id, second, _, clocks = _admitted_then_retried(owned, tmp_path, monkeypatch, FIRST_TEXT)
    with fenced(owned):
        _reserve(owned, second, clocks)
    with fenced(owned), pytest.raises(DB_REFUSED, match="aggregate allowance"):
        rows.append_observation(
            owned.connection, _row(second, b"", LIMIT - FIRST_BYTES + 1, owned=owned)
        )
    with fenced(owned):
        rows.append_observation(
            owned.connection, _row(second, b"", LIMIT - FIRST_BYTES, owned=owned)
        )
    assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == LIMIT


def _row(
    claim: RuntimeClaim, content: bytes, length: int, *, owned: m1.Owned,
    decision: str = rows.DECISION_ADMITTED, observed_at_us: int | None = None,
) -> rows.OutputObservation:
    return rows.OutputObservation(
        workspace_id=WS,
        attempt_id=claim.runtime_attempt_id,
        source_id=rows.SOURCE_SUMMARY_TEXT,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
        content_digest=budget.digest_of(content or b"\0" * length),
        observed_length_bytes=length,
        admitted_length_bytes=length if decision == rows.DECISION_ADMITTED else 0,
        decision=decision,
        observed_at_us=observed_at_us or claim.claimed_at_us + 30_000,
        observed_by_service_instance_id=owned.identity.service_instance_id,
        observed_under_generation=owned.generation,
    )


def _reserve(owned: m1.Owned, claim: RuntimeClaim, clocks: Clocks) -> rows.AttemptReservation:
    """The driver's reservation for this claim, in the caller's fenced transaction."""
    _hold(owned, claim)
    return budget.reserve_attempt(
        owned.connection, workspace_id=WS, run_id=claim.run_id,
        run_step_id=claim.run_step_id, attempt_id=claim.runtime_attempt_id,
        service_instance_id=owned.identity.service_instance_id,
        fencing_generation=owned.generation, clock=clocks.clock,
    )


# --- publication: every writer path proves the exact attempt's admission --------------


def test_a_direct_candidate_write_cannot_bypass_admission(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = b"# weekly summary\n"
    # Attempt 1 genuinely admitted exactly these bytes while it was open...
    run_id, second, _, clocks = _admitted_then_retried(
        owned, tmp_path, monkeypatch, content.decode()
    )
    with fenced(owned):
        _reserve(owned, second, clocks)
    # ...which does not authorise attempt 2's new write of the same bytes.

    def write(clock: budget.ExecutionClock) -> Any:
        return summary_writer.write_summary_artifact(
            owned.connection, owned.identity, workspace_id=WS,
            fencing_generation=owned.generation, blobs_root=tmp_path / "blobs",
            reference_id=REFERENCE, run_id=run_id, run_step_id=second.run_step_id,
            title=TITLE, content=content, declared_at_us=second.claimed_at_us + 10_000,
            clock=clock,
        )

    with pytest.raises(summary_writer.SummaryArtifactRefused, match="^content_not_admitted$"):
        write(clocks.clock)
    assert nothing_published(owned) and not (tmp_path / "blobs").exists()
    # Once the open attempt itself admitted them, only an open window still blocks it.
    observe(owned, second, content, clocks)
    restarted = Clocks(clocks.wall, continuity="clock-another-process")
    with pytest.raises(summary_writer.SummaryArtifactRefused, match="^clock_continuity_lost$"):
        write(restarted.clock)
    assert not (tmp_path / "blobs").exists()
    assert write(clocks.clock) is not None


def test_a_committed_ready_receipt_replays_after_the_window_without_spending(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    first = dispatch(owned, claim, tmp_path, clocks)
    clocks.advance(ms=10 * WINDOW_MS)
    restarted = Clocks(clocks.wall, continuity="clock-another-process")
    h.no_sources(monkeypatch)
    before = owned.connection.total_changes
    again = dispatch(owned, claim, tmp_path, restarted, summariser=h.forbidden)
    assert (again.status, again.revision, again.artifact_id) == (
        first.status, first.revision, first.artifact_id,
    )
    assert owned.connection.total_changes == before
    assert ordinals(owned, run_id) == [1] and stop_reason(owned, run_id) is None


# --- direct SQL guards ----------------------------------------------------------------


def _hold(owned: m1.Owned, claim: RuntimeClaim) -> None:
    shared.hold_in_transaction(
        owned.connection, workspace_id=WS, run_id=claim.run_id,
        workload_kind=slots.WORKLOAD_SUMMARY, policy_digest=CANDIDATE,
        acquired_at_us=claim.claimed_at_us + 10_000,
        service_instance_id=owned.identity.service_instance_id,
        fencing_generation=owned.generation, run_step_id=claim.run_step_id,
        attempt_id=claim.runtime_attempt_id,
    )


@pytest.mark.parametrize(
    "enlarged", ["execution_window_ms", "attempt_limit", "content_limit_bytes"]
)
def test_a_direct_budget_cannot_seed_an_enlarged_allowance(
    owned: m1.Owned, enlarged: str
) -> None:
    _, _, _, claim, clocks = claimed(owned)
    limits = {"execution_window_ms": WINDOW_MS, "attempt_limit": 8, "content_limit_bytes": LIMIT}
    limits[enlarged] *= 4
    with fenced(owned), pytest.raises(DB_REFUSED, match="exactly its budgeted policy"):
        _hold(owned, claim)
        rows.append_budget(
            owned.connection,
            rows.ExecutionBudget(
                workspace_id=WS, run_id=claim.run_id, policy_digest=CANDIDATE,
                first_dispatch_at_us=clocks.wall,
                deadline_at_us=clocks.wall + limits["execution_window_ms"] * 1000,
                clock_continuity_id=clocks.continuity, monotonic_anchor_ns=clocks.mono,
                established_by_service_instance_id=owned.identity.service_instance_id,
                established_under_generation=owned.generation, **limits,
            ),
        )
    assert count(owned, "omnivia_summary_execution_budgets") == 0


def test_a_direct_candidate_entry_without_a_budget_is_refused(owned: m1.Owned) -> None:
    _, _, _, claim, _ = claimed(owned)
    with fenced(owned), pytest.raises(DB_REFUSED, match="enters only under its budget"):
        _hold(owned, claim)
        slots.append_entry(
            owned.connection, workspace_id=WS, exit_token_digest="a" * 64,
            run_id=claim.run_id, attempt_id=claim.runtime_attempt_id,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation, entered_at_us=claim.claimed_at_us + 10_000,
        )
    assert count(owned, "omnivia_workspace_execution_entries") == 0


def _reserved(owned: m1.Owned) -> tuple[str, RuntimeClaim, Clocks]:
    _, run_id, _, claim, clocks = claimed(owned)
    with fenced(owned):
        _hold(owned, claim)
        budget.reserve_attempt(
            owned.connection, workspace_id=WS, run_id=run_id, run_step_id=claim.run_step_id,
            attempt_id=claim.runtime_attempt_id,
            service_instance_id=owned.identity.service_instance_id,
            fencing_generation=owned.generation, clock=clocks.clock,
        )
    return run_id, claim, clocks


def test_a_direct_admission_needs_a_live_attempt_before_the_deadline(
    owned: m1.Owned
) -> None:
    run_id, claim, clocks = _reserved(owned)
    deadline = clocks.wall + WINDOW_MS * 1000
    with fenced(owned), pytest.raises(DB_REFUSED, match="before the deadline"):
        rows.append_observation(
            owned.connection, _row(claim, b"late", 4, owned=owned, observed_at_us=deadline)
        )
    h.record_unsettled_stop(owned, run_id)
    with fenced(owned), pytest.raises(DB_REFUSED, match="no pending stop"):
        rows.append_observation(owned.connection, _row(claim, b"stopped", 7, owned=owned))
    # A refusal is metadata, writable after the limits and under the stop.
    with fenced(owned):
        rows.append_observation(
            owned.connection,
            _row(claim, b"late", 4, owned=owned, decision=rows.DECISION_REFUSED_WINDOW,
                 observed_at_us=deadline),
        )
    with fenced(owned), pytest.raises(DB_REFUSED, match="append-only"):
        owned.connection.execute(
            "UPDATE omnivia_summary_execution_observations SET admitted_length_bytes = 4"
        )
    with fenced(owned), pytest.raises(DB_REFUSED, match="never permitted"):
        owned.connection.execute(
            "INSERT INTO omnivia_summary_budget_policies VALUES (?, 1, 1, 1, 1)",
            ("sha256:" + "f" * 64,),
        )


def test_a_direct_ninth_ordinal_is_refused(owned: m1.Owned) -> None:
    """A real open, unreserved attempt still cannot skip to an ordinal of its choosing."""
    tmp_path = Path(str(owned.path)).parent
    _, run_id, scheduler, claim, clocks = claimed(owned)
    with pytest.raises(RuntimeError):
        dispatch(owned, claim, tmp_path, clocks, summariser=broken)
    second = _retry(scheduler, claim)
    with fenced(owned), pytest.raises(DB_REFUSED, match="contiguous"):
        rows.append_attempt(
            owned.connection,
            rows.AttemptReservation(
                workspace_id=WS, attempt_id=second.runtime_attempt_id, run_id=run_id,
                run_step_id=second.run_step_id, ordinal=9,
                reserved_at_us=clocks.wall,
                reserved_by_service_instance_id=owned.identity.service_instance_id,
                reserved_under_generation=owned.generation,
            ),
        )
    assert ordinals(owned, run_id) == [1]


def test_a_stale_owner_can_neither_account_nor_publish(
    owned: m1.Owned, tmp_path: Path
) -> None:
    run_id, claim, clocks = _reserved(owned)
    content = b"# weekly summary\n"
    observe(owned, claim, content, clocks)
    h.takeover(owned)
    with pytest.raises(StaleGeneration):
        observe(owned, claim, b"another", clocks)
    # Even with admitted bytes, the superseded owner's writer is refused by the fence
    # before its first filesystem effect.
    with pytest.raises(StaleGeneration):
        summary_writer.write_summary_artifact(
            owned.connection, owned.identity, workspace_id=WS,
            fencing_generation=owned.generation, blobs_root=tmp_path / "blobs",
            reference_id=REFERENCE, run_id=run_id, run_step_id=claim.run_step_id,
            title=TITLE, content=content, declared_at_us=claim.claimed_at_us + 10_000,
            clock=clocks.clock,
        )
    assert not (tmp_path / "blobs").exists() and nothing_published(owned)
    assert rows.admitted_bytes(owned.connection, workspace_id=WS, run_id=run_id) == len(content)


# --- the stop intent: proved, idempotent, not a settlement ----------------------------


def test_a_stop_reason_is_reproved_and_a_fabricated_one_records_nothing(
    owned: m1.Owned,
) -> None:
    run_id, claim, clocks = _reserved(owned)

    def request(reason: str, clock: budget.ExecutionClock) -> Any:
        return budget.request_budget_stop(
            owned.connection, owned.identity, workspace_id=WS,
            fencing_generation=owned.generation, run_id=run_id,
            run_step_id=claim.run_step_id, attempt_id=claim.runtime_attempt_id,
            reason=reason, clock=clock,
        )

    audits = count(owned, "omnivia_application_audit_events")
    for premature in sorted(budget.STOP_REASONS):
        with pytest.raises(budget.BudgetRefused, match="^stop_reason_unproven$"):
            request(premature, clocks.clock)
    assert stop_reason(owned, run_id) is None
    assert count(owned, "omnivia_application_audit_events") == audits
    clocks.advance(ms=WINDOW_MS)
    with pytest.raises(budget.BudgetRefused, match="^stop_reason_unproven$"):
        request(budget.REASON_CONTENT_EXCEEDED, clocks.clock)  # true limit is the window
    stop = request(budget.REASON_WINDOW_EXPIRED, clocks.clock)
    assert stop is not None and stop.requested_by == "core-service"
    assert owned.connection.execute(
        "SELECT principal_id, operation, granted_authority_json "
        "FROM omnivia_application_audit_events WHERE audit_ref = ?",
        (stop.audit_ref,),
    ).fetchone() == ("core-service", "summary.execution.budget", "{}")
    assert request(budget.REASON_WINDOW_EXPIRED, clocks.clock) is None  # idempotent
    assert count(owned, "omnivia_runtime_stop_requests") == 1


def test_an_expired_worker_settles_its_own_stop_after_the_exit_and_releases_the_slot(
    owned: m1.Owned, tmp_path: Path
) -> None:
    _, run_id, _, claim, clocks = claimed(owned)
    # The worker's scheduler reads the same wall instant the injected clocks do.
    scheduler_clock = FakeClock(wall=live.WALL)
    scheduler_clock.set_wall_time(datetime.fromtimestamp(clocks.wall / 1_000_000, UTC))
    worker = SummaryRuntimeWorker(
        scheduler=live.scheduler(owned, clock=scheduler_clock),
        registry=SummaryImplementationRegistry(),
        blobs_root=tmp_path / "blobs",
        initiating_user_id=VIEWER,
        reference_id=None,
        title=TITLE,
        enabled=True,
        summariser=_advancing(text, clocks),
        clock=clocks.clock,
    )
    resumed = worker.scheduler.resume_claim(run_id)
    assert resumed == claim
    with pytest.raises(driver.SummaryProducerRefused, match="^execution_window_expired$"):
        driver.dispatch_summary_claim(
            owned.connection, owned.identity, claim=claim, blobs_root=tmp_path / "blobs",
            summariser=_advancing(text, clocks), initiating_user_id=VIEWER,
            reference_id=None, title=TITLE, declared_at_us=claim.claimed_at_us + 10_000,
            clock=clocks.clock, exit_clock_us=lambda: clocks.wall,
        )
    # The exit is proved, so the worker's own settlement settles that exact stop: the Run,
    # its attempt and its durable job are cancelled, and the next pass releases the slot.
    assert worker._fail(claim) == "cancelled"
    assert live.run_status(owned, run_id) == "cancelled"
    assert stop_reason(owned, run_id) is None
    assert held(owned) == run_id
    assert worker.run_once(owned.connection, owned.identity) == "idle"
    assert held(owned) is None and unexited(owned, run_id) == 0
    # `workflow.control` cancel, through the real handler with a clock after the stop: an
    # ordinary cancel of a terminal Run, which rewrites nothing.
    later = FakeClock(wall=live.WALL)
    later.set_wall_time(
        datetime.fromtimestamp((clocks.wall + 3_600_000_000) / 1_000_000, UTC)
    )
    served = app.dispatcher(
        owned, clock=later, tag="budget-cancel", releases=(app.release(), candidate_release())
    )
    answer = app.result(app.cancel(served, run_id))
    assert answer["disposition"] == "cancellation_ignored_already_terminal"
    assert live.run_status(owned, run_id) == "cancelled" and held(owned) is None
    release = slots.read_release(owned.connection, workspace_id=WS, run_id=run_id)
    assert release is not None and release.release_reason == "local_execution_settled"
    assert count(owned, "omnivia_workspace_execution_slot_releases") == 1
