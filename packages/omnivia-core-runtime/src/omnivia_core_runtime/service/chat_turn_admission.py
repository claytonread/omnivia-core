"""Admitting one chat turn: the identity, and the binding built from real artifacts (D2).

Everything the binding names already exists and is content-addressed -- the sealed plan,
the implementation binding, the pilot policy and the sealed execution profile -- so this
module assembles addresses rather than inventing material. The Run identity is a *stable
idempotency identity*: the same logical request admits the same Run, which is what makes a
replay a replay instead of a second Run.
"""

from __future__ import annotations

from typing import Any, Final

from omnivia_core_runtime.execution.implementations import builtin
from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.execution.workflow import MaterialisedWorkflow
from omnivia_core_runtime.service.b2_pilot_policy import PilotPolicy
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile

#: The release a chat turn is admitted under. A release *authority* would name this; the
#: pilot names its own, and the binding records it so a later authority can be introduced
#: without the runs already admitted becoming unattributable.
CHAT_TURN_RELEASE_ID: Final = "chat-turn-b2-pilot"

#: The resource requirement the pilot binds: its own policy bounds, not infrastructure.
B2_PILOT_BOUNDS_REQUIREMENT: Final = "b2-pilot-bounds"


def admission_identity(
    *,
    workspace_id: str,
    conversation_id: str,
    trigger_message_id: str,
    plan_hash: str,
) -> str:
    """The Run id one logical request admits.

    Derived from what makes the request the same request. Two admissions that agree here
    are a replay and must return the same Run; one that differs -- another conversation,
    message or plan -- is a different request, not a retry of this one.
    """
    return derive_id(
        "chat-turn-run", workspace_id, conversation_id, trigger_message_id, plan_hash
    )


def chat_turn_binding(
    plan: MaterialisedWorkflow,
    *,
    bound_at_us: int,
    policy: PilotPolicy,
    release_id: str = CHAT_TURN_RELEASE_ID,
) -> dict[str, Any]:
    """The `RuntimeDefinitionBinding` document for the sealed plan.

    Every digest is read from the artifact it names:
    `effectivePolicyDigest` from the policy, `executionProfileDigest` from the sealed
    profile, `componentImplementationDigests` from the registered binding, and
    `definitionDigest` from the plan. The resource snapshot binds the policy's bounds by
    address, because the pilot provisions no infrastructure to name.
    """
    profile = b2_pilot_profile()
    implementations: dict[str, str] = {}
    for step in plan.steps:
        entry = builtin(step.component_id, step.component_version)
        if entry is None:
            raise ValueError(
                f"plan {plan.workflow_id!r} names {step.component_id!r}@"
                f"{step.component_version!r}, which has no implementation binding"
            )
        implementations[entry.component_id] = f"sha256:{entry.digest()}"
    policy_digest = f"sha256:{policy.digest()}"
    return {
        "workflowId": plan.workflow_id,
        "workflowVersion": plan.version,
        "releaseRef": {"releaseId": release_id},
        "definitionDigest": f"sha256:{plan.definition_hash}",
        "executionProfileDigest": f"sha256:{profile.content_hash}",
        "effectivePolicyDigest": policy_digest,
        "componentImplementationDigests": implementations,
        "resourceBindingSnapshots": [
            {
                "resourceRequirementId": B2_PILOT_BOUNDS_REQUIREMENT,
                "resourceRef": {"resourceId": "policy:b2-pilot-v1"},
                "snapshotRef": {"snapshotId": "b2-pilot-v1"},
                "snapshotDigest": policy_digest,
            }
        ],
        "boundAt": bound_at_us,
    }
