"""Admitting one chat turn: the identity, and the binding built from real artifacts (D2).

Everything the binding names already exists and is content-addressed -- the sealed plan,
the implementation binding, the pilot policy and the sealed execution profile -- so this
module assembles addresses rather than inventing material. The Run identity is a *stable
idempotency identity*: the same logical request admits the same Run, which is what makes a
replay a replay instead of a second Run.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any, Final

from omnivia_core_runtime.execution.implementations import builtin
from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.execution.workflow import MaterialisedWorkflow
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1, PilotPolicy
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile
from omnivia_core_runtime.storage.workflow_runs import workflow_writer
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    BoundRunAdmission,
    StoredRuntimeDefinitionBinding,
)

#: The release a chat turn is admitted under. A release *authority* would name this; the
#: pilot names its own, and the binding records it so a later authority can be introduced
#: without the runs already admitted becoming unattributable.
CHAT_TURN_RELEASE_ID: Final = "chat-turn-b2-pilot"

#: The resource requirement the pilot binds: its own policy bounds, not infrastructure.
B2_PILOT_BOUNDS_REQUIREMENT: Final = "b2-pilot-bounds"


def _timestamp(microseconds: int) -> str:
    """One microsecond instant as the contract's `Timestamp` (milliseconds, `Z`)."""
    moment = datetime.fromtimestamp(microseconds / 1_000_000, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def admission_identity(
    *,
    workspace_id: str,
    conversation_id: str,
    trigger_message_id: str,
    generation_job_id: str,
    plan_hash: str,
) -> str:
    """The Run id one logical admitted execution receives.

    Derived from what makes one execution THE SAME execution. The resolution's own word for
    that is the generation-job identity ("one user/system submission under its actual
    generation-job identity"), and the job is what distinguishes the cases the other four
    fields cannot:

    * a retry or a continuation reuses the SAME job, so it keeps the Run -- which is the
      invariant the whole link exists for;
    * a regeneration is submitted against the same trigger message as the generation it
      replaces, and it is a genuinely new output branch, so it must be a NEW Run. Without
      the job in the identity the two collide and the second is refused as a conflict,
      which is exactly what wiring admission into the send path exposed.

    A role hash is not a substitute: two different jobs for one trigger message with one
    plan would still collide. Two admissions that agree on every part are a replay and must
    return the same Run; one that differs is a different execution, not a retry of this one.
    """
    return derive_id(
        "chat-turn-run",
        workspace_id,
        conversation_id,
        trigger_message_id,
        generation_job_id,
        plan_hash,
    )


def chat_turn_binding(
    plan: MaterialisedWorkflow,
    *,
    run_id: str,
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
    # The binding is ONE RUN's immutable record of the definition it dispatches under, so its
    # identity is that run's. A plan-derived id was wrong for a second run of the same plan in
    # one workspace: `omnivia_workflow_runtime_bindings` is unique per (workspace, bindingId),
    # so the second chat turn to be admitted collided with the first.
    profile = b2_pilot_profile()
    implementations: dict[str, str] = {}
    for step in plan.steps:
        entry = builtin(step.component_id, step.component_version)
        if entry is None:
            raise ValueError(
                f"plan {plan.workflow_id!r} names {step.component_id!r}@"
                f"{step.component_version!r}, which has no implementation binding"
            )
        implementations[entry.component_id] = entry.digest()
    policy_digest = f"sha256:{policy.digest()}"
    return {
        "bindingSchemaVersion": "1.0.0",
        "bindingId": derive_id("chat-turn-binding", run_id),
        "workflowId": plan.workflow_id,
        "workflowVersion": plan.version,
        "releaseRef": {"releaseId": release_id},
        "definitionDigest": plan.definition_hash,
        "executionProfileDigest": profile.content_hash,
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
        "boundBy": {"actorId": "core.chat.turn.admission"},
        "boundAt": _timestamp(bound_at_us),
    }


def admit_chat_turn(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    conversation_id: str,
    trigger_message_id: str,
    generation_job_id: str,
    plan: MaterialisedWorkflow,
    bound_at_us: int,
    policy: PilotPolicy = B2_PILOT_V1,
) -> StoredRuntimeDefinitionBinding:
    """Admit one chat turn's Run, or return the identical one already admitted.

    The plan must already be sealed: admission binds a Run to a stored plan, and a
    missing seal is an operator mistake the writer names rather than a fact this function
    invents. The Run id is the stable identity above, so a replay cannot create a second
    Run; and because the writer compares the WHOLE binding, admitting the same request
    under a different policy is refused as a conflict rather than silently ignored.
    """
    run_id = admission_identity(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        generation_job_id=generation_job_id,
        plan_hash=plan.content_hash,
    )
    admission = BoundRunAdmission(
        run_id=run_id,
        workflow_id=plan.workflow_id,
        workflow_version=plan.version,
        plan_hash=plan.content_hash,
        bound_at_us=bound_at_us,
        binding=chat_turn_binding(plan, run_id=run_id, bound_at_us=bound_at_us, policy=policy),
    )
    with workflow_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        return writer.admit_run(admission)
