"""Disabled B2 producer driver for the Workspace Activity Summary "Write" step.

This is the Core worker seam the C11 B2 task was missing. It accepts one already-claimed
`RuntimeClaim`, proves the claimed step is the named deterministic Workspace Activity
Summary step of a Run bound to exactly the adopted release
(:mod:`~omnivia_core_runtime.service.summary_release`), reads only the completed Workflow
Runs visible to the initiating user inside the frozen reporting window of the scheduled
occurrence that admitted the Run (:mod:`summary_reporting_window`), formats exactly that
window and those rows with the deterministic Core formatter
(:func:`summary_text.summarise_rows`), invokes the Core custody writer
(`write_activity_summary_artifact`), and returns the durable receipt plus the authorised
`artifact.card` facts. The `summariser` parameter is a test-only seam (failure and
cancellation timing); nothing outside tests passes another one.

**Scheduled binding.** The reference is the occurrence id of the occurrence that admitted
the Run: a caller naming no reference gets it, and a caller naming another one is refused
`reference_mismatch` before anything is read. New work needs that occurrence, admitted,
with its frozen window: otherwise `unscheduled_run` or `window_missing`, never a read of
all visible history. Only the read-only reconciliation below answers a Run with no
occurrence (a caller-named legacy reference), and it never writes or reads a source.

**Budget.** Which ceilings apply is the Run's bound policy, read from storage. A Run bound
to the v1 policy enforces none beyond refusing summary bytes over 262,144 as
`content_budget_exceeded` (never truncated). A Run bound to the candidate policy is
enforced throughout (:mod:`summary_execution_budget`, migration 0101): its attempt is
reserved in the same fenced transaction that holds the slot and enters the execution (the
first reservation freezes the 300,000 ms window), the window is rechecked before custody
recovery, the source read and the formatter, the formatter's bytes are observed against the
Run's aggregate allowance before anything is published, and the writer proves the budget
again before the blob and at every artifact/reference transition. A refusal at any of them
(`execution_window_expired`, `clock_continuity_lost`, `attempts_exhausted`) records an
idempotent stop intent for the Run under Core's internal audit principal, then raises. If
that stop cannot be recorded, :class:`BudgetStopUnrecorded` is raised instead, carrying the
same limit reason and the stop's own failure, so no caller mistakes it for an ordinary
failure or a cancellation. That is a refusal at a checkpoint, not deadline-triggered
cancellation or termination: a formatter that never returns is not preempted, and the slot
is still released only by the terminal-Run-and-proved-exit rule below
(:mod:`summary_stop_settlement` settles the stop once the exit is proved).

There is deliberately **no default registration, no route, no command and no automatic
activation**: nothing in Core outside the disabled summary family imports this module.
Step settlement is the caller/B2 worker's responsibility; this
function's returned outcome is the success/empty evidence that settlement names. A real
B2 plan admission and worker registration remain the activation seam.

**Retry.** Before any source is read, the step's own durable output is consulted. A `ready`
receipt for this run/step/reference/title is re-verified through the initiating user's
authorised read-back and returned, with no liveness asked and no source or summariser call,
so a lost response or a stop after the commit is answered with the committed fact. Only
then is the claim itself re-proved under its fence (exact open attempt, live producer, no
unsettled stop); a refused claim reads no source and calls no summariser. A partial legacy
write is then finished from custody (:func:`recover_summary_artifact`); otherwise the step
runs afresh and the writer resumes any `generating` revision it already declared. A
reconciled outcome's `completed_run_ids` is `None`: no source snapshot is durable, so the
runs the committed summary was made from are unknown, never re-read. A stop that lands
while the summariser runs cannot retract that call; the writer's own fenced checks refuse
its publication.

**Workspace slot.** The same fenced transaction that re-proves the claim acquires (or, for
a retry of the same Run, replays) the shared workspace execution slot and enters this
execution (:mod:`workspace_execution_slot`, migration 0100), before any custody recovery,
source read, summariser call or write; an occupied slot is refused
`workspace_slot_occupied` with no effect. The execution's exit is proved once this call
has returned or raised an `Exception`, at a clock reading taken after it ended
(`exit_clock_us`; custody timing, not deadline enforcement). A `BaseException` (a dying
process) proves none, nor does an exit the fence refuses or a reading earlier than the
entry (a regressed clock), so the slot stays held. A ready replay is not new execution:
it acquires nothing and enters nothing. This function never releases the slot.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from omnivia_core.contracts.v1 import ATTEMPT_STATUS_RUNNING
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service import summary_reporting_window as windows
from omnivia_core_runtime.service import workspace_execution_slot as shared
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.chat_summary_artifact import (
    SummaryArtifactReceipt,
    compose_artifact_card,
    read_step_receipt,
    read_summary_artifact,
    recover_summary_artifact,
    require_live_producer,
    write_activity_summary_artifact,
)
from omnivia_core_runtime.service.chat_workspace_activity_summary import (
    _viewer_authorised,
)
from omnivia_core_runtime.service.runtime_scheduler import RuntimeClaim
from omnivia_core_runtime.service.summary_release import is_adopted_summary_release
from omnivia_core_runtime.service.summary_text import summarise_rows
from omnivia_core_runtime.service.workflow_runtime import workflow_run_step_id
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_COMPONENT_ID,
    WORKSPACE_SUMMARY_COMPONENT_VERSION,
    WORKSPACE_SUMMARY_STEP_ID,
)
from omnivia_core_runtime.storage.agent_runtime import read_run, runtime_writer
from omnivia_core_runtime.storage.workflow_runs import (
    read_workflow_plan,
    read_workflow_run_binding,
)
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    read_runtime_definition_binding,
)
from omnivia_core_runtime.storage.workspace_execution_slots import WORKLOAD_SUMMARY

#: Machine-readable outcomes; never a fabricated success.
OUTCOME_SUCCEEDED: Final = "succeeded"
OUTCOME_EMPTY: Final = "empty"
OUTCOME_NOT_NAMED_STEP: Final = "not_named_step"

_STEP_KIND_SQL: Final = (
    "SELECT step_kind FROM omnivia_runtime_run_steps "
    "WHERE workspace_id = ? AND run_id = ? AND run_step_id = ?"
)
_RUN_DEFINITION_SQL: Final = (
    "SELECT definition_kind FROM omnivia_runtime_runs "
    "WHERE workspace_id = ? AND run_id = ?"
)


class SummaryProducerRefused(Exception):
    """The claim is not a runnable named summary step, or the source is not authorised."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason: str = reason


class BudgetStopUnrecorded(SummaryProducerRefused):
    """A budget limit refused this attempt and its stop intent could not be recorded.

    `reason` is the original limit; `stop_error` is why the stop write failed. No stop and
    no cancellation exist: the claim must be left unsettled, the Run live and the slot held.
    """

    def __init__(self, reason: str, stop_error: Exception) -> None:
        super().__init__(reason)
        self.stop_error = stop_error


class Summariser(Protocol):
    """The formatter shape; :func:`summary_text.summarise_rows` is the only real one."""

    def __call__(
        self,
        window: windows.ReportingWindow,
        rows: tuple[windows.SummaryRow, ...],
        *,
        initiating_user_id: str,
    ) -> str | None: ...


def _wall_clock_us() -> int:
    return time.time_ns() // 1000


@dataclass(frozen=True, slots=True)
class SummaryProducerOutcome:
    """What the B2 worker names when it settles the step.

    `completed_run_ids` is `None` when the outcome reconciles output committed earlier:
    the runs it was made from were not recorded, so they are unknown.
    """

    status: str
    completed_run_ids: tuple[str, ...] | None
    reference_id: str | None
    revision: int | None
    artifact_id: str | None
    card: dict[str, object] | None


def _named_step(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str, run_step_id: str
) -> bool:
    """Whether this is the plan's named deterministic Write step.

    The step's own route is `deterministic`; the owner-selected identity is the sealed
    plan's step id/component. Both are checked, and the canonical runtime step id is
    re-derived from the verified binding rather than trusted from the caller.
    """
    row = connection.execute(
        _STEP_KIND_SQL, (workspace_id, run_id, run_step_id)
    ).fetchone()
    if row is None or str(row[0]) != "workflow.deterministic":
        return False
    definition = connection.execute(
        _RUN_DEFINITION_SQL, (workspace_id, run_id)
    ).fetchone()
    if definition is None or str(definition[0]) != "workflow":
        return False
    binding = read_workflow_run_binding(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    if binding is None:
        return False
    plan = read_workflow_plan(
        connection,
        workspace_id=workspace_id,
        workflow_id=binding.workflow_id,
        workflow_version=binding.workflow_version,
    )
    if plan is None:
        return False
    expected = workflow_run_step_id(
        workspace_id=workspace_id,
        run_id=run_id,
        plan_hash=binding.plan_hash,
        step_id=WORKSPACE_SUMMARY_STEP_ID,
    )
    if expected != run_step_id:
        return False
    for step in plan.steps:
        if step.step_id == WORKSPACE_SUMMARY_STEP_ID:
            return (
                step.component_id == WORKSPACE_SUMMARY_COMPONENT_ID
                and step.component_version == WORKSPACE_SUMMARY_COMPONENT_VERSION
            )
    return False


def _bound_to_adopted_release(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> bool:
    """Whether the Run is bound to exactly the adopted summary release.

    Both records are read through verifying readers, so a binding edited outside the
    database raises there, before this compares anything.
    """
    run = read_workflow_run_binding(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    stored = read_runtime_definition_binding(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    return (
        run is not None
        and stored is not None
        and is_adopted_summary_release(plan_hash=run.plan_hash, binding=stored.binding)
    )


def is_adopted_summary_step(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str, run_step_id: str
) -> bool:
    """Whether this producer would execute the step: the named step, exactly adopted.

    Read-only, so a claim filter can ask it before anything is claimed.
    """
    return _named_step(
        connection, workspace_id=workspace_id, run_id=run_id, run_step_id=run_step_id
    ) and _bound_to_adopted_release(
        connection, workspace_id=workspace_id, run_id=run_id
    )


def _require_open_claim(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    claim: RuntimeClaim,
    *,
    entered_at_us: int,
    clock: budget.ExecutionClock,
) -> shared.ExecutionEntry:
    """Refuse a claim that is no longer this worker's to execute, else enter its execution.

    Inside one fenced transaction: the claimed attempt is still its step's open attempt,
    the producer is live with no unsettled stop, and only then is the Run's shared slot
    held, a budgeted Run's attempt reserved, and this execution entered under that attempt,
    so a refusal writes nothing.
    """
    if claim.service_instance_id != identity.service_instance_id:
        raise SummaryProducerRefused("invalid_claim")
    with runtime_writer(
        connection,
        identity,
        workspace_id=claim.workspace_id,
        fencing_generation=claim.fencing_generation,
    ):
        require_live_producer(
            connection,
            workspace_id=claim.workspace_id,
            run_id=claim.run_id,
            run_step_id=claim.run_step_id,
        )
        run = read_run(connection, workspace_id=claim.workspace_id, run_id=claim.run_id)
        attempts = next(
            (
                step.attempts
                for step in (run.steps if run is not None else ())
                if step.run_step_id == claim.run_step_id
            ),
            (),
        )
        if (
            run is None
            or run.job_id != claim.job_id
            or not attempts
            or (attempts[-1].attempt_id, attempts[-1].attempt_number, attempts[-1].status)
            != (claim.runtime_attempt_id, claim.runtime_attempt_number, ATTEMPT_STATUS_RUNNING)
        ):
            raise SummaryProducerRefused("invalid_claim")
        stored = read_runtime_definition_binding(
            connection, workspace_id=claim.workspace_id, run_id=claim.run_id
        )
        if stored is None:
            raise SummaryProducerRefused("release_mismatch")
        policy_digest = str(stored.binding["effectivePolicyDigest"])
        try:
            if policy_digest == budget.candidate_policy_digest():
                shared.hold_in_transaction(
                    connection,
                    workspace_id=claim.workspace_id,
                    run_id=claim.run_id,
                    workload_kind=WORKLOAD_SUMMARY,
                    policy_digest=policy_digest,
                    acquired_at_us=entered_at_us,
                    service_instance_id=identity.service_instance_id,
                    fencing_generation=claim.fencing_generation,
                    run_step_id=claim.run_step_id,
                    attempt_id=claim.runtime_attempt_id,
                )
                budget.reserve_attempt(
                    connection,
                    workspace_id=claim.workspace_id,
                    run_id=claim.run_id,
                    run_step_id=claim.run_step_id,
                    attempt_id=claim.runtime_attempt_id,
                    service_instance_id=identity.service_instance_id,
                    fencing_generation=claim.fencing_generation,
                    clock=clock,
                )
            return shared.enter_summary_execution(
                connection,
                workspace_id=claim.workspace_id,
                run_id=claim.run_id,
                run_step_id=claim.run_step_id,
                attempt_id=claim.runtime_attempt_id,
                policy_digest=policy_digest,
                entered_at_us=entered_at_us,
                service_instance_id=identity.service_instance_id,
                fencing_generation=claim.fencing_generation,
            )
        except (shared.WorkspaceSlotRefused, budget.BudgetRefused) as refused:
            raise SummaryProducerRefused(refused.reason) from refused


def _reconciled(
    connection: sqlite3.Connection,
    blobs_root: Path,
    *,
    workspace_id: str,
    receipt: SummaryArtifactReceipt,
    initiating_user_id: str,
) -> SummaryProducerOutcome:
    """A committed receipt, re-proved through the initiating user's authorised read-back."""
    read = read_summary_artifact(
        connection,
        blobs_root,
        workspace_id=workspace_id,
        reference_id=receipt.reference_id,
        viewer_id=initiating_user_id,
        revision=receipt.revision,
    )
    if read.receipt != receipt:
        raise SummaryProducerRefused("revision_conflict")
    return SummaryProducerOutcome(
        status=OUTCOME_SUCCEEDED,
        completed_run_ids=None,
        reference_id=receipt.reference_id,
        revision=receipt.revision,
        artifact_id=receipt.artifact_id,
        card=compose_artifact_card(
            connection,
            workspace_id=workspace_id,
            reference_id=receipt.reference_id,
            viewer_id=initiating_user_id,
        ),
    )


def dispatch_summary_claim(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    claim: RuntimeClaim,
    blobs_root: Path,
    initiating_user_id: str,
    reference_id: str | None,
    title: str | None,
    declared_at_us: int,
    summariser: Summariser = summarise_rows,
    exit_clock_us: Callable[[], int] = _wall_clock_us,
    clock: budget.ExecutionClock = budget.PROCESS_CLOCK,
) -> SummaryProducerOutcome:
    """Run the named step for one claimed attempt, or return `not_named_step`.

    The caller only invokes this for a claim it is about to settle. `succeeded` carries the
    receipt/card facts; `empty` means the authorised source found no completed visible Run
    or the summariser returned no text, so no artifact/reference/0019/blob was written.
    The named step of a Run not bound to exactly the adopted release is refused as
    `release_mismatch` before any source is read. A retry is answered from the step's
    durable output first (see the module's **Retry**); a claim that is not still open and
    live is refused before any source read or summariser call. `reference_id=None` means
    the reference of the occurrence that admitted the Run (see **Scheduled binding**).
    `clock` measures a budgeted Run's window (see **Budget**); only a clock of the process
    that froze it can.
    """
    if claim.workspace_id == "" or claim.run_id == "" or claim.run_step_id == "":
        raise SummaryProducerRefused("invalid_claim")
    if not _named_step(
        connection,
        workspace_id=claim.workspace_id,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
    ):
        return SummaryProducerOutcome(
            status=OUTCOME_NOT_NAMED_STEP,
            completed_run_ids=(),
            reference_id=reference_id,
            revision=None,
            artifact_id=None,
            card=None,
        )
    if not _bound_to_adopted_release(
        connection, workspace_id=claim.workspace_id, run_id=claim.run_id
    ):
        raise SummaryProducerRefused("release_mismatch")
    occurrence_id = windows.occurrence_for_run(
        connection, workspace_id=claim.workspace_id, run_id=claim.run_id
    )
    if reference_id is None:
        if occurrence_id is None:
            raise SummaryProducerRefused("unscheduled_run")
        reference_id = occurrence_id
    elif occurrence_id is not None and reference_id != occurrence_id:
        raise SummaryProducerRefused("reference_mismatch")
    receipt = read_step_receipt(
        connection,
        blobs_root,
        workspace_id=claim.workspace_id,
        reference_id=reference_id,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
        title=title,
    )
    if receipt is not None:
        return _reconciled(
            connection,
            blobs_root,
            workspace_id=claim.workspace_id,
            receipt=receipt,
            initiating_user_id=initiating_user_id,
        )
    budgeted = budget.is_budgeted(
        connection, workspace_id=claim.workspace_id, run_id=claim.run_id
    )
    try:
        entry = _require_open_claim(
            connection, identity, claim, entered_at_us=declared_at_us, clock=clock
        )
    except SummaryProducerRefused as refused:
        stop_error = _request_stop(connection, identity, claim, refused, clock) if budgeted else None
        if stop_error is not None:
            raise BudgetStopUnrecorded(refused.reason, stop_error) from refused
        raise
    try:
        outcome = _execute(
            connection,
            identity,
            claim=claim,
            blobs_root=blobs_root,
            initiating_user_id=initiating_user_id,
            reference_id=reference_id,
            title=title,
            declared_at_us=declared_at_us,
            summariser=summariser,
            budgeted=budgeted,
            clock=clock,
        )
    except Exception as error:
        stop_error = _request_stop(connection, identity, claim, error, clock) if budgeted else None
        try:
            _exit(connection, identity, claim, entry, declared_at_us, exit_clock_us)
        # Fail closed on purpose: an exit the fence or guard refuses leaves the slot held,
        # and the execution's own error, not the exit's, is what propagates. Nothing is
        # logged, so the exit token is never written anywhere but its guarded row.
        except Exception:  # noqa: BLE001, S110
            pass
        if stop_error is not None:
            raise BudgetStopUnrecorded(str(getattr(error, "reason", "")), stop_error) from error
        raise
    _exit(connection, identity, claim, entry, declared_at_us, exit_clock_us)
    return outcome


def _request_stop(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    claim: RuntimeClaim,
    error: Exception,
    clock: budget.ExecutionClock,
) -> Exception | None:
    """After a budget limit refused this attempt, durably ask for the Run to stop.

    A control fact, written after the limits. Returns the stop write's own failure (the
    caller raises :class:`BudgetStopUnrecorded`), else `None`: recorded, already recorded,
    or another stop already pending. Nothing here settles one.
    """
    reason = getattr(error, "reason", None)
    if reason not in budget.STOP_REASONS:
        return None
    try:
        budget.request_budget_stop(
            connection,
            identity,
            workspace_id=claim.workspace_id,
            fencing_generation=claim.fencing_generation,
            run_id=claim.run_id,
            run_step_id=claim.run_step_id,
            attempt_id=claim.runtime_attempt_id,
            reason=str(reason),
            clock=clock,
        )
    except Exception as failed:  # noqa: BLE001 - surfaced through BudgetStopUnrecorded
        return failed
    return None


def _exit(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    claim: RuntimeClaim,
    entry: shared.ExecutionEntry,
    entered_at_us: int,
    clock_us: Callable[[], int],
) -> None:
    """Prove the exit at a reading taken now; a reading before the entry proves nothing."""
    exited_at_us = clock_us()
    if exited_at_us < entered_at_us:
        return  # a regressed clock: the slot stays held rather than record a false time
    shared.record_exit(
        connection,
        identity,
        fencing_generation=claim.fencing_generation,
        entry=entry,
        exited_at_us=exited_at_us,
    )


def _execute(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    claim: RuntimeClaim,
    blobs_root: Path,
    initiating_user_id: str,
    reference_id: str,
    title: str | None,
    declared_at_us: int,
    summariser: Summariser,
    budgeted: bool,
    clock: budget.ExecutionClock,
) -> SummaryProducerOutcome:
    """Everything after the slot is held and the execution entered."""

    def checkpoint() -> None:
        """A budgeted Run makes no further effect once its window is not provably open."""
        if not budgeted:
            return
        try:
            budget.require_within_window(
                connection, workspace_id=claim.workspace_id, run_id=claim.run_id, clock=clock
            )
        except budget.BudgetRefused as refused:
            raise SummaryProducerRefused(refused.reason) from refused

    _viewer_authorised(workspace_id=claim.workspace_id, viewer_id=initiating_user_id)
    checkpoint()
    receipt = recover_summary_artifact(
        connection,
        identity,
        workspace_id=claim.workspace_id,
        fencing_generation=claim.fencing_generation,
        blobs_root=blobs_root,
        reference_id=reference_id,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
        title=title,
        declared_at_us=declared_at_us,
        clock=clock,
    )
    if receipt is not None:
        return _reconciled(
            connection,
            blobs_root,
            workspace_id=claim.workspace_id,
            receipt=receipt,
            initiating_user_id=initiating_user_id,
        )
    try:
        checkpoint()
        frozen = windows.scheduled_window_for_run(
            connection, workspace_id=claim.workspace_id, run_id=claim.run_id
        )
        checkpoint()
        rows = windows.read_window_rows(
            connection,
            workspace_id=claim.workspace_id,
            viewer_id=initiating_user_id,
            window=frozen.window,
        )
    except windows.ReportingWindowRefused as error:
        raise SummaryProducerRefused(error.reason) from error
    completed = tuple(row.run_id for row in rows)
    if not rows:
        return SummaryProducerOutcome(
            status=OUTCOME_EMPTY,
            completed_run_ids=(),
            reference_id=reference_id,
            revision=None,
            artifact_id=None,
            card=None,
        )
    checkpoint()
    produced = summariser(frozen.window, rows, initiating_user_id=initiating_user_id)
    summary = produced.encode("utf-8") if isinstance(produced, str) else produced
    if summary and budgeted:
        try:
            budget.observe_output(
                connection,
                identity,
                workspace_id=claim.workspace_id,
                fencing_generation=claim.fencing_generation,
                run_id=claim.run_id,
                run_step_id=claim.run_step_id,
                attempt_id=claim.runtime_attempt_id,
                content=summary,
                clock=clock,
            )
        except budget.BudgetRefused as refused:
            raise SummaryProducerRefused(refused.reason) from refused
    elif summary is not None and len(summary) > B2_PILOT_V1.generated_content_bytes:
        raise SummaryProducerRefused("content_budget_exceeded")
    receipt = write_activity_summary_artifact(
        connection,
        identity,
        workspace_id=claim.workspace_id,
        fencing_generation=claim.fencing_generation,
        blobs_root=blobs_root,
        reference_id=reference_id,
        run_id=claim.run_id,
        run_step_id=claim.run_step_id,
        title=title,
        summary=summary,
        declared_at_us=declared_at_us,
        clock=clock,
    )
    if receipt is None:
        return SummaryProducerOutcome(
            status=OUTCOME_EMPTY,
            completed_run_ids=completed,
            reference_id=reference_id,
            revision=None,
            artifact_id=None,
            card=None,
        )
    card = compose_artifact_card(
        connection,
        workspace_id=claim.workspace_id,
        reference_id=reference_id,
        viewer_id=initiating_user_id,
    )
    return SummaryProducerOutcome(
        status=OUTCOME_SUCCEEDED,
        completed_run_ids=completed,
        reference_id=reference_id,
        revision=receipt.revision,
        artifact_id=receipt.artifact_id,
        card=card,
    )


def read_summary_through_step(
    connection: sqlite3.Connection,
    blobs_root: Path,
    *,
    workspace_id: str,
    reference_id: str,
    initiating_user_id: str,
) -> bytes:
    """Authorised read-back evidence for the settled step."""
    return read_summary_artifact(
        connection,
        blobs_root,
        workspace_id=workspace_id,
        reference_id=reference_id,
        viewer_id=initiating_user_id,
    ).content
