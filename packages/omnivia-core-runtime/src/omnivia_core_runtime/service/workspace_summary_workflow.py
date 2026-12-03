"""The disabled Workspace Activity Summary B2 plan, its release artifacts and step route.

Owner C11 (22 November 2026) selected the Workspace Activity Summary's "Write summary
artifact" as a Workflow Run step. This module declares that plan shape -- one
DETERMINISTIC step naming the Core producer component -- and the other artifacts a
release of it pins: the component implementation, the execution profile and the
effective policy. Each is addressed by the runtime's own primitive over its canonical
bytes. Nothing here seals into storage, admits, registers for dispatch or activates.

The step route is the execution class (`deterministic`), so the canonical B2 step kind is
`workflow.deterministic`; the producer driver proves the owner-selected step by the sealed
plan's step id and component, not by the generic kind alone.
"""

from __future__ import annotations

from typing import Any, Final

from omnivia_core_runtime.execution.implementations import BuiltinImplementation
from omnivia_core_runtime.execution.profile import (
    EXECUTION_CLASS_DETERMINISTIC,
    ISOLATION_MIN,
    PROFILE_TRUST_DRAFT,
    RuntimeProfileDescriptor,
    canonical_hash,
)
from omnivia_core_runtime.execution.workflow import (
    MaterialisedWorkflow,
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)
from omnivia_core_runtime.service.scheduled_run_profile import SCHEDULED_RUN_V2
from omnivia_core_runtime.service.workflow_runtime import workflow_step_kind

WORKSPACE_SUMMARY_WORKFLOW_ID: Final = "workspace.activity.summary"
WORKSPACE_SUMMARY_WORKFLOW_VERSION: Final = "1.0.0"
WORKSPACE_SUMMARY_STEP_ID: Final = "write_summary_artifact"
WORKSPACE_SUMMARY_STEP_ROUTE: Final = "deterministic"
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


def workspace_summary_implementation() -> BuiltinImplementation:
    """The component's implementation, addressed like any built-in.

    Not listed in `BUILTIN_IMPLEMENTATIONS`: that list admits agent steps for dispatch, and
    a deterministic step is not dispatched from it.
    """
    return BuiltinImplementation(
        component_id=WORKSPACE_SUMMARY_COMPONENT_ID,
        version=WORKSPACE_SUMMARY_COMPONENT_VERSION,
        execution_classes=frozenset({EXECUTION_CLASS_DETERMINISTIC}),
        dispatch="summary.producer.driver",
    )


#: The v1 effective policy. No ceiling is enforced on a Run bound to it, and the document
#: says so rather than staying silent. The budgeted candidate below is a new policy address.
WORKSPACE_SUMMARY_POLICY: Final = {
    "policyId": "workspace-activity-summary-v1",
    "enforcedCeilings": [],
}


def workspace_summary_policy_digest() -> str:
    return canonical_hash(WORKSPACE_SUMMARY_POLICY)


def workspace_summary_profile() -> RuntimeProfileDescriptor:
    """The sealed execution profile, naming the policy by its address.

    DRAFT because no independent review has granted it trust. The seam forbids a DRAFT
    profile from declaring in-process isolation, so this requires isolation 1. The disabled
    driver runs in-process: an activation has to approve the profile or isolate the driver.
    """
    return RuntimeProfileDescriptor(
        profile_id="workspace-activity-summary",
        version="1.0.0",
        execution_classes=(EXECUTION_CLASS_DETERMINISTIC,),
        worker_routes=(WORKSPACE_SUMMARY_STEP_ROUTE,),
        capability_sets=(WORKSPACE_SUMMARY_STEP_ROUTE,),
        minimum_isolation=ISOLATION_MIN + 1,
        trust_state=PROFILE_TRUST_DRAFT,
        policy_defaults_ref=workspace_summary_policy_digest(),
    ).sealed()


def workspace_summary_release_material() -> dict[str, Any]:
    """What an exact release of the plan binds a Run to, in binding spellings.

    Everything but `releaseRef`, which only the adopted publication can state.
    """
    return _release_material(workspace_summary_profile(), workspace_summary_policy_digest())


def _release_material(
    profile: RuntimeProfileDescriptor, policy_digest: str
) -> dict[str, Any]:
    implementation = workspace_summary_implementation()
    return {
        "executionProfileDigest": profile.content_hash,
        "effectivePolicyDigest": policy_digest,
        "componentImplementationDigests": {
            implementation.component_id: implementation.digest()
        },
        "resourceBindingSnapshots": [],
    }


#: The versioned budgeted candidate (R151, 4 Nov §5 and 11 Nov Q3). A new policy address, so
#: the v1 addresses above stay exactly as adopted. Every Run bound to it is enforced by
#: :mod:`summary_execution_budget`: one 300,000 ms window from first dispatch, 8 attempts,
#: 262,144 aggregate admitted UTF-8 bytes, and the one shared workspace slot. The deterministic
#: route has no provider, so provider tokens are not applicable rather than measured zero.
#: Prepared, not approved: the profile stays DRAFT and no approval digest names it.
WORKSPACE_SUMMARY_CANDIDATE_POLICY: Final = {
    "policyId": "workspace-activity-summary-v2",
    "scheduledRunProfileDigest": SCHEDULED_RUN_V2.digest(),
    "enforcedCeilings": [
        {"ceiling": "executionWindowMs", "limit": SCHEDULED_RUN_V2.run.execution_window_ms},
        {"ceiling": "attempts", "limit": SCHEDULED_RUN_V2.run.generation_attempts},
        {
            "ceiling": "generatedContentBytes",
            "limit": SCHEDULED_RUN_V2.run.generated_content_bytes,
        },
        {"ceiling": "workspaceExecutionSlots", "limit": SCHEDULED_RUN_V2.run.execution_slots},
    ],
    "providerTokens": "not_applicable",
}


def workspace_summary_candidate_policy_digest() -> str:
    return canonical_hash(WORKSPACE_SUMMARY_CANDIDATE_POLICY)


def workspace_summary_candidate_profile() -> RuntimeProfileDescriptor:
    """The candidate profile: v1's shape, naming the budgeted policy. Still DRAFT."""
    return RuntimeProfileDescriptor(
        profile_id="workspace-activity-summary",
        version="2.0.0",
        execution_classes=(EXECUTION_CLASS_DETERMINISTIC,),
        worker_routes=(WORKSPACE_SUMMARY_STEP_ROUTE,),
        capability_sets=(WORKSPACE_SUMMARY_STEP_ROUTE,),
        minimum_isolation=ISOLATION_MIN + 1,
        trust_state=PROFILE_TRUST_DRAFT,
        policy_defaults_ref=workspace_summary_candidate_policy_digest(),
    ).sealed()


def workspace_summary_candidate_release_material() -> dict[str, Any]:
    """The candidate release's binding material, beside v1's."""
    return _release_material(
        workspace_summary_candidate_profile(), workspace_summary_candidate_policy_digest()
    )
