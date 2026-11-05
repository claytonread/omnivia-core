"""Admitting one chat turn: the identity, and the binding built from real artifacts (D2).

Everything the binding names is content-addressed -- the sealed plan, the implementation
binding, the effective policy and the sealed execution profile -- so this module assembles
addresses rather than inventing material. The Run identity is a *stable idempotency
identity*: the same logical request admits the same Run, which is what makes a replay a
replay instead of a second Run.

WHAT A CHAT RUN IS NOT: an enforced `b2-pilot-v1` pilot. The 4 November resolution says an
adapter that cannot bound input, enforce an output allowance and reserve before dispatch is
"ineligible for this strict profile", and that usage instrumentation and existing,
separately authorised workloads "must not be labelled an enforced B2 pilot" (section 5);
and "B2 execution cannot activate until the continuation, admission/linkage and
enforced-budget slice are all ready" (section 11). Chat enforces none of the five ceilings,
so its Runs are admitted for identity, linkage and observed usage under the policy below,
which names no ceiling. `b2_pilot_policy` and `b2_pilot_profile` stay as the enforced
slice's artifacts, bound by no Run until something enforces them.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Final

from omnivia_core_runtime.execution.implementations import builtin
from omnivia_core_runtime.execution.profile import RuntimeProfileDescriptor, derive_id
from omnivia_core_runtime.execution.workflow import MaterialisedWorkflow
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile

#: The release a chat turn is admitted under. A release *authority* would name this; the
#: binding records it so a later authority can be introduced without the runs already
#: admitted becoming unattributable.
CHAT_TURN_RELEASE_ID: Final = "chat-turn"

#: The effective policy of a chat Run: observed, not enforced. It states that no ceiling is
#: enforced at admission rather than staying silent, so a Run's binding cannot be read as a
#: bounded pilot. Pinned by digest like every other bound artifact.
CHAT_TURN_POLICY: Final = {
    "policyId": "chat-turn-observed-v1",
    "enforcedCeilings": [],
    "observed": ["providerUsage"],
}


def chat_turn_policy_digest() -> str:
    """The address a chat Run's binding pins as its effective policy."""
    canonical = json.dumps(
        CHAT_TURN_POLICY, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return f"sha256:{sha256(canonical.encode('utf-8')).hexdigest()}"


def chat_turn_profile() -> RuntimeProfileDescriptor:
    """The chat Run's execution profile: the pilot's plane, under the observed policy.

    The plane is the one chat really runs on -- the AGENT class, the chat-generation route,
    one session provider -- so it is the pilot profile's posture; only its identity and its
    policy defaults differ, which is the whole point.
    """
    return replace(
        b2_pilot_profile(), profile_id="chat-turn", policy_defaults_ref=chat_turn_policy_digest()
    ).sealed()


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
    release_id: str = CHAT_TURN_RELEASE_ID,
) -> dict[str, Any]:
    """The `RuntimeDefinitionBinding` document for the sealed plan.

    Every digest is read from the artifact it names:
    `effectivePolicyDigest` from the observed policy, `executionProfileDigest` from the
    sealed profile, `componentImplementationDigests` from the registered binding, and
    `definitionDigest` from the plan. No resource snapshot: the plan declares no resource
    requirement, and the pilot's "bounds" requirement claimed bounds nothing enforces.
    """
    # The binding is ONE RUN's immutable record of the definition it dispatches under, so its
    # identity is that run's. A plan-derived id was wrong for a second run of the same plan in
    # one workspace: `omnivia_workflow_runtime_bindings` is unique per (workspace, bindingId),
    # so the second chat turn to be admitted collided with the first.
    profile = chat_turn_profile()
    implementations: dict[str, str] = {}
    for step in plan.steps:
        entry = builtin(step.component_id, step.component_version)
        if entry is None:
            raise ValueError(
                f"plan {plan.workflow_id!r} names {step.component_id!r}@"
                f"{step.component_version!r}, which has no implementation binding"
            )
        implementations[entry.component_id] = entry.digest()
    return {
        "bindingSchemaVersion": "1.0.0",
        "bindingId": derive_id("chat-turn-binding", run_id),
        "workflowId": plan.workflow_id,
        "workflowVersion": plan.version,
        "releaseRef": {"releaseId": release_id},
        "definitionDigest": plan.definition_hash,
        "executionProfileDigest": profile.content_hash,
        "effectivePolicyDigest": chat_turn_policy_digest(),
        "componentImplementationDigests": implementations,
        "resourceBindingSnapshots": [],
        "boundBy": {"actorId": "core.chat.turn.admission"},
        "boundAt": _timestamp(bound_at_us),
    }
