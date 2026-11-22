"""Core system Workflow release authority for Workspace Activity Summary (B2, disabled).

Serves the versioned Workspace Activity Summary plan only from one immutable approved
release manifest supplied to the authority. It produces the normal `WorkflowRelease` a
`workflow.start` admission binds, after proving the manifest's plan digest, exact
workflow version, exact registered step and component implementation digest. Missing,
invalid or mismatched material refuses rather than admitting a Run.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from omnivia_core_runtime.execution.workflow import MaterialisedWorkflow
from omnivia_core_runtime.service.handlers.workflow import WorkflowRelease
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_COMPONENT_ID,
    WORKSPACE_SUMMARY_COMPONENT_VERSION,
    WORKSPACE_SUMMARY_STEP_ID,
    WORKSPACE_SUMMARY_WORKFLOW_ID,
    WORKSPACE_SUMMARY_WORKFLOW_VERSION,
)


class SummaryReleaseInvalid(Exception):
    """The supplied approved release cannot truthfully serve the named workflow."""


@dataclass(frozen=True, slots=True)
class ApprovedSummaryRelease:
    """One immutable approved release manifest (construct from the Core Publication record)."""

    release_id: str
    workflow_id: str
    workflow_version: str
    plan: MaterialisedWorkflow
    plan_digest: str
    component_implementation_digest: str
    execution_profile_digest: str
    effective_policy_digest: str


class CoreSystemSummaryReleaseAuthority:
    """The Core system release authority: one approved manifest or nothing."""

    def __init__(self, manifest: ApprovedSummaryRelease | None) -> None:
        self._manifest = manifest

    def __call__(self, *, workflow_id: str, workflow_version: str) -> WorkflowRelease | None:
        manifest = self._manifest
        if manifest is None:
            return None
        if (
            workflow_id != WORKSPACE_SUMMARY_WORKFLOW_ID
            or workflow_version != WORKSPACE_SUMMARY_WORKFLOW_VERSION
            or manifest.workflow_id != workflow_id
            or manifest.workflow_version != workflow_version
        ):
            return None
        if manifest.plan.content_hash != manifest.plan_digest:
            raise SummaryReleaseInvalid("release plan digest does not match the manifest")
        if (
            manifest.plan.workflow_id != workflow_id
            or manifest.plan.version != workflow_version
        ):
            raise SummaryReleaseInvalid("manifest plan names another workflow version")
        steps = tuple(manifest.plan.steps)
        if len(steps) != 1 or steps[0].step_id != WORKSPACE_SUMMARY_STEP_ID:
            raise SummaryReleaseInvalid("manifest does not hold the exact registered step")
        step = steps[0]
        if (
            step.component_id != WORKSPACE_SUMMARY_COMPONENT_ID
            or step.component_version != WORKSPACE_SUMMARY_COMPONENT_VERSION
        ):
            raise SummaryReleaseInvalid("manifest holds an unresolved step version")
        material: Mapping[str, object] = {
            "releaseRef": {"releaseId": manifest.release_id},
            "executionProfileDigest": manifest.execution_profile_digest,
            "effectivePolicyDigest": manifest.effective_policy_digest,
            "componentImplementationDigests": {
                WORKSPACE_SUMMARY_COMPONENT_ID: manifest.component_implementation_digest
            },
            "resourceBindingSnapshots": [],
        }
        return WorkflowRelease(plan=manifest.plan, material=material)
