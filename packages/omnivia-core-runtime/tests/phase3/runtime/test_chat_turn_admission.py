"""D2: the chat turn's admission identity and binding are built from real addresses."""

from __future__ import annotations

import json

import pytest
from omnivia_core_runtime.execution.implementations import (
    CHAT_TURN_COMPONENT_ID,
    builtin,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile
from omnivia_core_runtime.service.chat_turn_admission import (
    admission_identity,
    chat_turn_binding,
    chat_turn_policy_digest,
    chat_turn_profile,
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
        plan, run_id="run-admission-test", bound_at_us=1_700_000_000_000_000
    )
    profile = chat_turn_profile()
    entry = builtin(CHAT_TURN_COMPONENT_ID, "1.0.0")
    assert entry is not None
    assert (binding["workflowId"], binding["workflowVersion"]) == (
        plan.workflow_id,
        plan.version,
    )
    assert binding["definitionDigest"] == plan.definition_hash
    assert binding["executionProfileDigest"] == profile.content_hash
    assert binding["effectivePolicyDigest"] == chat_turn_policy_digest()
    assert profile.policy_defaults_ref == chat_turn_policy_digest()
    assert binding["componentImplementationDigests"] == {
        CHAT_TURN_COMPONENT_ID: entry.digest()
    }


def test_a_chat_run_is_not_labelled_an_enforced_b2_pilot() -> None:
    """Resolution 4 Nov, sections 5 and 11: no enforced budget, no B2 pilot label.

    Chat enforces none of `b2-pilot-v1`'s five ceilings, and its adapter cannot reserve
    before dispatch, so a chat Run's binding must not pin that policy, the pilot profile
    that pins it, a "pilot" release or a resource snapshot claiming the pilot's bounds.
    """
    binding = chat_turn_binding(chat_turn_plan(), run_id="run-admission-test", bound_at_us=1)
    assert binding["effectivePolicyDigest"] != f"sha256:{B2_PILOT_V1.digest()}"
    assert binding["executionProfileDigest"] != b2_pilot_profile().content_hash
    assert binding["resourceBindingSnapshots"] == []
    assert "b2-pilot" not in json.dumps(binding)
