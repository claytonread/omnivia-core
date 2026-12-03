"""Disabled Core runtime worker + exact-version registry entry for the summary step."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Final

from omnivia_core.contracts.v1 import (
    ATTEMPT_STATUS_CANCELLED,
    RUN_STATUS_CANCELLED,
    ApiError,
)
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service import summary_stop_settlement as settlement
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.runtime_scheduler import (
    RuntimeClaim,
    RuntimeScheduler,
    RuntimeSchedulingError,
    RuntimeStopRequested,
)
from omnivia_core_runtime.service.summary_producer_driver import (
    OUTCOME_EMPTY,
    OUTCOME_SUCCEEDED,
    BudgetStopUnrecorded,
    dispatch_summary_claim,
    is_adopted_summary_step,
)
from omnivia_core_runtime.service.summary_text import summarise_rows
from omnivia_core_runtime.service.workflow_runtime import WorkflowStepPlan
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_COMPONENT_ID,
    WORKSPACE_SUMMARY_COMPONENT_VERSION,
)
from omnivia_core_runtime.storage.agent_runtime import read_run
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request
from omnivia_core_runtime.storage.workspace_execution_slots import (
    WORKLOAD_SUMMARY,
    read_active_slot,
)

SUMMARY_IMPLEMENTATION_ID: Final = WORKSPACE_SUMMARY_COMPONENT_ID
SUMMARY_IMPLEMENTATION_VERSION: Final = WORKSPACE_SUMMARY_COMPONENT_VERSION
#: A settled cancellation already closed the claimed attempt; the worker settled nothing.
OUTCOME_CANCELLED: Final = "cancelled"


class SummaryImplementationUnresolved(Exception):
    """The exact implementation/version is not the one this Core registry owns."""

    def __init__(self, component_id: str, version: str) -> None:
        super().__init__(
            f"no exact runtime implementation for {component_id!r} version {version!r}"
        )


class SummaryImplementationRegistry:
    """The Core-owned exact-version registry; only this one summary implementation."""

    def resolve(self, component_id: str, component_version: str) -> str:
        if (
            component_id != SUMMARY_IMPLEMENTATION_ID
            or component_version != SUMMARY_IMPLEMENTATION_VERSION
        ):
            raise SummaryImplementationUnresolved(component_id, component_version)
        return SUMMARY_IMPLEMENTATION_ID


@dataclass(frozen=True, slots=True)
class SummaryStepPlan:
    """`WorkflowStepPlan`, narrowed to the steps this producer would execute.

    The narrowing is asked first, so the dependency gate is never consulted about any
    other run. The scheduler moves past a run with no ready step, so older unrelated
    work stays queued and does not hold the summary behind it.
    """

    workflow: WorkflowStepPlan

    def ready(
        self, connection: sqlite3.Connection, *, run_id: str, run_step_id: str
    ) -> bool:
        return is_adopted_summary_step(
            connection,
            workspace_id=self.workflow.workspace_id,
            run_id=run_id,
            run_step_id=run_step_id,
        ) and self.workflow.ready(connection, run_id=run_id, run_step_id=run_step_id)

    def observe(
        self,
        connection: sqlite3.Connection,
        *,
        run_id: str,
        run_step_id: str,
        observed_at_us: int,
    ) -> None:
        self.workflow.observe(
            connection,
            run_id=run_id,
            run_step_id=run_step_id,
            observed_at_us=observed_at_us,
        )


def summary_runtime_scheduler(scheduler: RuntimeScheduler) -> RuntimeScheduler:
    """The same scheduler, able to claim only the adopted summary step.

    Replaces whatever plan `scheduler` held. A summary Run is a Workflow Run, so a
    completion gate is required before anything is claimed. Its settlements also refuse
    an unsettled stop.
    """
    return replace(
        scheduler,
        plan=SummaryStepPlan(WorkflowStepPlan(scheduler.workspace_id)),
        requires_completion=True,
        refuses_settlement_under_stop=True,
    )


@dataclass
class SummaryRuntimeWorker:
    """Claims one admitted step, invokes the exact implementation, settles the same step.

    Disabled by default: `enabled=False` means `run_once` claims nothing and returns
    `"disabled"`. No route, command or startup pass constructs this worker. The scheduler
    it is handed is narrowed by :func:`summary_runtime_scheduler`, so no other run's step
    is ever claimed; with nothing else claimable, `run_once` returns `"idle"`.

    A claim a settled cancellation has already closed returns `"cancelled"` without a
    settlement. A claim under an unsettled stop is not this worker's to settle, and raises
    :class:`~omnivia_core_runtime.service.runtime_scheduler.RuntimeStopRequested`.

    `reference_id=None` writes each claimed Run's summary under the reference of the
    scheduled occurrence that admitted it, inside that occurrence's frozen reporting
    window; a named reference must be that occurrence's. See the driver's
    **Scheduled binding**.

    The summary is the deterministic Core formatter's output over that window's rows.
    `summariser` is a test-only seam for failure and cancellation timing; no production
    caller replaces it.

    **Workspace slot.** An enabled pass first, and again after its settlement, releases
    the held summary slot when migration 0100 can prove it: a terminal Run whose every
    entered execution proved its exit. Otherwise the slot stays held: a live Run, an
    unsettled stop, or an execution that crashed, was superseded or is still running.
    A disabled worker writes nothing, this release included.

    **Budget.** A Run bound to the candidate policy is enforced by the driver; `clock` is the
    process clock that measures its window (a test seam, like `summariser`). A budget
    refusal records a stop intent, so the claimed attempt is then the stop's to settle.
    Once the driver returned (its exit proved), this pass settles that stop through
    :func:`summary_stop_settlement.settle_budget_stop` and returns `"cancelled"`; the slot
    is then released by the rule above. A pass also first settles the held slot's Run's own
    pending budget stop, so a crash between exit and settlement converges on a later
    enabled pass without claiming anything. A stop that is not this Run's own budget stop,
    or whose settlement is refused (an unproved exit, an unresolved effect or wait), still
    raises `RuntimeStopRequested` and keeps the slot held. A limit whose stop could not be
    recorded raises :class:`BudgetStopUnrecorded` and settles nothing: no stop exists, so
    the claim, the Run and the slot are left exactly as they are.
    """

    scheduler: RuntimeScheduler
    registry: SummaryImplementationRegistry
    blobs_root: Path
    initiating_user_id: str
    reference_id: str | None
    title: str | None
    enabled: bool = False
    summariser: object = summarise_rows  # test-only seam; see the docstring
    clock: budget.ExecutionClock = budget.PROCESS_CLOCK

    def __post_init__(self) -> None:
        self.scheduler = summary_runtime_scheduler(self.scheduler)

    def run_once(self, connection: object, identity: object) -> str:
        if not self.enabled:
            return "disabled"
        held = read_active_slot(self.scheduler.connection, workspace_id=self.scheduler.workspace_id)
        if held is not None and held.workload_kind == WORKLOAD_SUMMARY:
            self._settle_budget_stop(held.run_id)
        self._release_settled_slot()
        status = self._run_once(connection, identity)
        self._release_settled_slot()
        return status

    def _settle_budget_stop(self, run_id: str) -> bool:
        """Settle the Run's own budget stop if every proof holds.

        `False` for an expected refusal (not this Run's budget stop, an exit not yet
        proved, a terminal Run), which leaves everything held. Any other refusal is history
        that should not exist and propagates, so it is never mistaken for "not ours".
        """
        scheduler = self.scheduler
        try:
            settlement.settle_budget_stop(
                scheduler.connection,
                scheduler.identity,
                workspace_id=scheduler.workspace_id,
                fencing_generation=scheduler.fencing_generation,
                run_id=run_id,
                clock=self.clock,
            )
        except settlement.SettlementRefused as refused:
            if refused.reason not in settlement.EXPECTED_REFUSALS:
                raise
            return False
        return True

    def _release_settled_slot(self) -> bool:
        scheduler = self.scheduler
        return shared.release_settled_summary_slot(
            scheduler.connection,
            scheduler.identity,
            workspace_id=scheduler.workspace_id,
            fencing_generation=scheduler.fencing_generation,
            released_at_us=scheduler._now_us(),
        )

    def _run_once(self, connection: object, identity: object) -> str:
        claim = self.scheduler.claim_next()
        if claim is None:
            return "idle"
        self.registry.resolve(
            WORKSPACE_SUMMARY_COMPONENT_ID, WORKSPACE_SUMMARY_COMPONENT_VERSION
        )
        try:
            outcome = dispatch_summary_claim(
                connection,  # type: ignore[arg-type]
                identity,  # type: ignore[arg-type]
                claim=claim,
                blobs_root=self.blobs_root,
                summariser=self.summariser,  # type: ignore[arg-type]
                initiating_user_id=self.initiating_user_id,
                reference_id=self.reference_id,
                title=self.title,
                declared_at_us=self.scheduler._now_us(),
                exit_clock_us=self.scheduler._now_us,
                clock=self.clock,
            )
        except BudgetStopUnrecorded:
            raise  # no stop was recorded: never settled as an ordinary failure
        except Exception:  # noqa: BLE001 - settled failed unless a stop owns the claim
            return self._fail(claim)
        if outcome.status in (OUTCOME_SUCCEEDED, OUTCOME_EMPTY):
            return self._settle(
                claim,
                outcome.status,
                partial(
                    self.scheduler.complete,
                    claim,
                    result_kind="runtime_completion",
                    result={"summary": outcome.status, "reference": outcome.reference_id},
                ),
            )
        return self._fail(claim)

    def _fail(self, claim: RuntimeClaim) -> str:
        return self._settle(
            claim, "failed", partial(self.scheduler.fail, claim, failure=_failure())
        )

    def _settle(
        self, claim: RuntimeClaim, status: str, settle: Callable[[], object]
    ) -> str:
        """Settle the claim and report `status`, unless a cancellation already settled it.

        Asked before settling, so nothing is issued over a settled cancellation, and again
        if the scheduler refuses, for one that landed in between. Every refusal that
        cancellation does not explain propagates. A stop recorded after the first question
        is refused by the scheduler inside its own settlement transaction. A pending stop
        that is this Run's own budget stop is settled here, after the execution returned.
        """
        try:
            if self._closed_by_cancellation(claim):
                return OUTCOME_CANCELLED
            try:
                settle()
            except RuntimeSchedulingError:
                if self._closed_by_cancellation(claim):
                    return OUTCOME_CANCELLED
                raise
        except RuntimeStopRequested:
            if self._settle_budget_stop(claim.run_id):
                return OUTCOME_CANCELLED
            raise
        return status

    def _closed_by_cancellation(self, claim: RuntimeClaim) -> bool:
        """Whether this exact claimed attempt of this cancelled run is itself cancelled.

        Read inside the scheduler's own fence, so a lost fence raises here instead of
        being answered, and a claim that is not this scheduler's is refused.
        """
        scheduler = self.scheduler
        with fenced_transaction(
            scheduler.connection,
            scheduler.identity,
            workspace_id=scheduler.workspace_id,
            fencing_generation=scheduler.fencing_generation,
        ):
            scheduler._require_scheduler_claim(claim)
            if (
                read_unsettled_stop_request(
                    scheduler.connection,
                    workspace_id=claim.workspace_id,
                    run_id=claim.run_id,
                )
                is not None
            ):
                raise RuntimeStopRequested(
                    f"run {claim.run_id!r} carries an unsettled stop request; its "
                    "claimed attempt is left for that stop to settle"
                )
            run = read_run(
                scheduler.connection,
                workspace_id=claim.workspace_id,
                run_id=claim.run_id,
            )
        return (
            run is not None
            and run.status == RUN_STATUS_CANCELLED
            and run.job_id == claim.job_id
            and any(
                step.run_step_id == claim.run_step_id
                and any(
                    attempt.attempt_id == claim.runtime_attempt_id
                    and attempt.attempt_number == claim.runtime_attempt_number
                    and attempt.status == ATTEMPT_STATUS_CANCELLED
                    for attempt in step.attempts
                )
                for step in run.steps
            )
        )


def _failure() -> ApiError:
    return ApiError(
        code="internal_non_recoverable",
        message="the summary artifact write could not be settled",
        retry_class="non_retryable",
    )
