"""D2: the chat turn's admission identity and binding are built from real addresses."""

from __future__ import annotations

from dataclasses import replace

import pytest
from omnivia_core_runtime.execution.implementations import (
    CHAT_TURN_COMPONENT_ID,
    builtin,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile
from omnivia_core_runtime.service.chat_turn_admission import (
    B2_PILOT_BOUNDS_REQUIREMENT,
    admission_identity,
    chat_turn_binding,
)
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan

WORKSPACE = "ws-admission-test"
CONVERSATION = "conv-admission-test"
MESSAGE = "message-admission-test"


def identity(**overrides: str) -> str:
    parts = {
        "workspace_id": WORKSPACE,
        "conversation_id": CONVERSATION,
        "trigger_message_id": MESSAGE,
        "generation_job_id": "job-admission-test",
        "plan_hash": chat_turn_plan().content_hash,
    }
    parts.update(overrides)
    return admission_identity(**parts)


def test_the_same_logical_request_admits_the_same_run() -> None:
    assert identity() == identity()


@pytest.mark.parametrize(
    "field",
    [
        "workspace_id",
        "conversation_id",
        "trigger_message_id",
        "generation_job_id",
        "plan_hash",
    ],
)
def test_a_different_request_is_a_different_run(field: str) -> None:
    assert identity(**{field: "other-" + field}) != identity()


def test_the_binding_names_every_artifact_by_its_own_address() -> None:
    plan = chat_turn_plan()
    binding = chat_turn_binding(
        plan, run_id="run-admission-test", bound_at_us=1_700_000_000_000_000,
        policy=B2_PILOT_V1,
    )
    profile = b2_pilot_profile()
    entry = builtin(CHAT_TURN_COMPONENT_ID, "1.0.0")
    assert entry is not None
    assert (binding["workflowId"], binding["workflowVersion"]) == (
        plan.workflow_id,
        plan.version,
    )
    assert binding["definitionDigest"] == plan.definition_hash
    assert binding["executionProfileDigest"] == profile.content_hash
    assert binding["effectivePolicyDigest"] == f"sha256:{B2_PILOT_V1.digest()}"
    assert binding["componentImplementationDigests"] == {
        CHAT_TURN_COMPONENT_ID: entry.digest()
    }


def test_the_resource_snapshot_binds_the_policy_bounds_not_infrastructure() -> None:
    binding = chat_turn_binding(
        chat_turn_plan(), run_id="run-admission-test", bound_at_us=1, policy=B2_PILOT_V1
    )
    (snapshot,) = binding["resourceBindingSnapshots"]
    assert snapshot["resourceRequirementId"] == B2_PILOT_BOUNDS_REQUIREMENT
    assert snapshot["snapshotDigest"] == f"sha256:{B2_PILOT_V1.digest()}"
    # No hardware is claimed: the snapshot names the policy artifact by its address.
    assert snapshot["resourceRef"] == {"resourceId": "policy:b2-pilot-v1"}


def test_a_different_policy_changes_the_bound_binding() -> None:
    plan = chat_turn_plan()
    first = chat_turn_binding(
        plan, run_id="run-admission-test", bound_at_us=1, policy=B2_PILOT_V1
    )
    second = chat_turn_binding(
        plan, run_id="run-admission-test", bound_at_us=1,
        policy=replace(B2_PILOT_V1, generation_attempts=9),
    )
    assert second["effectivePolicyDigest"] != first["effectivePolicyDigest"]
    assert second["resourceBindingSnapshots"] != first["resourceBindingSnapshots"]

