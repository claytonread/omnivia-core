"""Disabled B2 producer driver for the Workspace Activity Summary "Write" step.

This is the Core worker seam the C11 B2 task was missing. It accepts one already-claimed
`RuntimeClaim`, proves the claimed step is the named deterministic Workspace Activity
Summary step, reads only the completed Workflow Runs visible to the initiating user,
delegates summary text to an injected summariser port, invokes the Core custody writer
(`write_activity_summary_artifact`), and returns the durable receipt plus the authorised
`artifact.card` facts.

There is deliberately **no default registration, no route, no command and no automatic
activation**: a caller must supply the summariser implementation, and nothing in Core
imports this module. Step settlement is the caller/B2 worker's responsibility; this
function's returned outcome is the success/empty evidence that settlement names. A real
B2 plan admission and worker registration remain the activation seam.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.chat_summary_artifact import (
    compose_artifact_card,
    read_summary_artifact,
    write_activity_summary_artifact,
)
from omnivia_core_runtime.service.chat_workspace_activity_summary import (
    read_visible_completed_runs,
)
from omnivia_core_runtime.service.runtime_scheduler import RuntimeClaim
from omnivia_core_runtime.service.workflow_runtime import workflow_run_step_id
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_COMPONENT_ID,
    WORKSPACE_SUMMARY_COMPONENT_VERSION,
    WORKSPACE_SUMMARY_STEP_ID,
)
from omnivia_core_runtime.storage.workflow_runs import (
    read_workflow_plan,
    read_workflow_run_binding,
)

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


class Summariser(Protocol):
    """One injected summariser implementation; no provider/network lives in Core."""

    def __call__(
        self, completed_run_ids: tuple[str, ...], *, initiating_user_id: str
    ) -> str | None: ...


@dataclass(frozen=True, slots=True)
class SummaryProducerOutcome:
    """What the B2 worker names when it settles the step."""

    status: str
    completed_run_ids: tuple[str, ...]
    reference_id: str
    revision: int | None
    artifact_id: str | None
    card: dict[str, object] | None


def _named_step(connection: sqlite3.Connection, claim: RuntimeClaim) -> bool:
    """Whether the claim is this plan's named deterministic Write step.

    The step's own route is `deterministic`; the owner-selected identity is the sealed
    plan's step id/component. Both are checked, and the canonical runtime step id is
    re-derived from the verified binding rather than trusted from the claim.
    """
    row = connection.execute(
        _STEP_KIND_SQL, (claim.workspace_id, claim.run_id, claim.run_step_id)
    ).fetchone()
    if row is None or str(row[0]) != "workflow.deterministic":
        return False
    definition = connection.execute(
        _RUN_DEFINITION_SQL, (claim.workspace_id, claim.run_id)
    ).fetchone()
    if definition is None or str(definition[0]) != "workflow":
        return False
    binding = read_workflow_run_binding(
        connection, workspace_id=claim.workspace_id, run_id=claim.run_id
    )
    if binding is None:
        return False
    plan = read_workflow_plan(
        connection,
        workspace_id=claim.workspace_id,
        workflow_id=binding.workflow_id,
        workflow_version=binding.workflow_version,
    )
    if plan is None:
        return False
    expected = workflow_run_step_id(
        workspace_id=claim.workspace_id,
        run_id=claim.run_id,
        plan_hash=binding.plan_hash,
        step_id=WORKSPACE_SUMMARY_STEP_ID,
    )
    if expected != claim.run_step_id:
        return False
    for step in plan.steps:
        if step.step_id == WORKSPACE_SUMMARY_STEP_ID:
            return (
                step.component_id == WORKSPACE_SUMMARY_COMPONENT_ID
                and step.component_version == WORKSPACE_SUMMARY_COMPONENT_VERSION
            )
    return False


def dispatch_summary_claim(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    claim: RuntimeClaim,
    blobs_root: Path,
    summariser: Summariser,
    initiating_user_id: str,
    reference_id: str,
    title: str | None,
    declared_at_us: int,
) -> SummaryProducerOutcome:
    """Run the named step for one claimed attempt, or return `not_named_step`.

    The caller only invokes this for a claim it is about to settle. `succeeded` carries the
    receipt/card facts; `empty` means the authorised source found no completed visible Run
    or the summariser returned no text, so no artifact/reference/0019/blob was written.
    """
    if claim.workspace_id == "" or claim.run_id == "" or claim.run_step_id == "":
        raise SummaryProducerRefused("invalid_claim")
    if not _named_step(connection, claim):
        return SummaryProducerOutcome(
            status=OUTCOME_NOT_NAMED_STEP,
            completed_run_ids=(),
            reference_id=reference_id,
            revision=None,
            artifact_id=None,
            card=None,
        )
    completed = read_visible_completed_runs(
        connection, workspace_id=claim.workspace_id, viewer_id=initiating_user_id
    )
    if not completed:
        return SummaryProducerOutcome(
            status=OUTCOME_EMPTY,
            completed_run_ids=(),
            reference_id=reference_id,
            revision=None,
            artifact_id=None,
            card=None,
        )
    produced = summariser(completed, initiating_user_id=initiating_user_id)
    summary = produced.encode("utf-8") if isinstance(produced, str) else produced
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
