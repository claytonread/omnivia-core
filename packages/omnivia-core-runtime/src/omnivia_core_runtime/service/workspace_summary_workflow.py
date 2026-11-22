"""The disabled Workspace Activity Summary B2 plan and its producer step route.

Owner C11 (22 November 2026) selected the Workspace Activity Summary's "Write summary
artifact" as a Workflow Run step. This module declares that plan shape only: one
DETERMINISTIC step naming the Core producer component. It does not seal, admit, register
for dispatch or activate anything; B2's canonical plan sealing still has to choose the
plan, and the deterministic implementation registry is not a production dispatcher.

The step route is also the canonical `step_kind` suffix a B2 step row carries
(`workflow.write-summary-artifact`), so the producer driver can prove it was handed the
named step rather than any other deterministic work.
"""

from __future__ import annotations

from typing import Final

from omnivia_core_runtime.execution.profile import EXECUTION_CLASS_DETERMINISTIC
from omnivia_core_runtime.execution.workflow import (
    MaterialisedWorkflow,
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)
from omnivia_core_runtime.service.workflow_runtime import workflow_step_kind

WORKSPACE_SUMMARY_WORKFLOW_ID: Final = "workspace.activity.summary"
WORKSPACE_SUMMARY_WORKFLOW_VERSION: Final = "1.0.0"
WORKSPACE_SUMMARY_STEP_ID: Final = "write_summary_artifact"
WORKSPACE_SUMMARY_STEP_ROUTE: Final = "write_summary_artifact"
WORKSPACE_SUMMARY_COMPONENT_ID: Final = "workspace.activity.summary.write"
WORKSPACE_SUMMARY_COMPONENT_VERSION: Final = "1.0.0"
#: The exact canonical `step_kind` B2 opens for this step.
WORKSPACE_SUMMARY_STEP_KIND: Final = workflow_step_kind(WORKSPACE_SUMMARY_STEP_ROUTE)


def workspace_summary_definition() -> WorkflowDefinition:
    """The declared plan: one deterministic Write summary artifact step."""
    return WorkflowDefinition(
        workflow_id=WORKSPACE_SUMMARY_WORKFLOW_ID,
        version=WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        steps=(
            StepDefinition(
                step_id=WORKSPACE_SUMMARY_STEP_ID,
                component_id=WORKSPACE_SUMMARY_COMPONENT_ID,
                component_version=WORKSPACE_SUMMARY_COMPONENT_VERSION,
                execution_class=EXECUTION_CLASS_DETERMINISTIC,
            ).sealed(),
        ),
    ).sealed()


def workspace_summary_plan() -> MaterialisedWorkflow:
    """The plan shape to seal (not sealed or admitted by this module)."""
    return materialise_workflow(workspace_summary_definition())
