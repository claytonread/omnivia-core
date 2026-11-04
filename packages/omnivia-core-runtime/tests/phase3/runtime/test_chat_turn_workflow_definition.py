"""D2: the chat turn's definition is one Agent step, and it is sealable by construction."""

from __future__ import annotations

import pytest
from omnivia_core_runtime.execution.implementations import require_sealable
from omnivia_core_runtime.execution.workflow import (
    EXECUTION_CLASS_AGENT,
    ROUTE_AGENT,
    StepRouter,
)
from omnivia_core_runtime.service.chat_turn_workflow import (
    CHAT_TURN_STEP_ID,
    CHAT_TURN_WORKFLOW_ID,
    CHAT_TURN_WORKFLOW_VERSION,
    chat_turn_definition,
    chat_turn_plan,
)


def test_the_definition_is_one_agent_step_with_no_dependencies() -> None:
    definition = chat_turn_definition()
    assert definition.workflow_id == CHAT_TURN_WORKFLOW_ID
    assert definition.version == CHAT_TURN_WORKFLOW_VERSION
    assert len(definition.steps) == 1
    step = definition.steps[0]
    assert (step.step_id, step.execution_class) == (CHAT_TURN_STEP_ID, EXECUTION_CLASS_AGENT)
    assert step.depends_on == ()
    assert step.branch is None and step.loop is None and step.child_workflow is None


def test_the_plan_addresses_its_steps_and_is_sealable() -> None:
    plan = chat_turn_plan()
    plan.verify_content_hash()
    for step in plan.steps:
        step.verify_content_hash()
    # The property the seal depends on: this plan names only implementations that can be
    # dispatched. If the binding were removed, this line -- and sealing -- fails.
    require_sealable(plan)
    assert [step.sequence_index for step in plan.steps] == [0]


def test_the_plan_routes_its_only_step_to_the_agent_route() -> None:
    plan = chat_turn_plan()
    decision = StepRouter().route(plan.steps[0])
    assert (decision.route, decision.step_id) == (ROUTE_AGENT, CHAT_TURN_STEP_ID)


def test_the_plan_is_content_addressed_and_stable() -> None:
    assert chat_turn_plan().content_hash == chat_turn_plan().content_hash
    assert chat_turn_definition().content_hash == chat_turn_definition().content_hash


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
