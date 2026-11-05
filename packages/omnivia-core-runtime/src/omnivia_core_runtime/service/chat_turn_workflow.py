"""The B2 chat-turn workflow definition: one versioned Agent step (D2, option A).

The owner's resolution selects the smallest graph that can be admitted, sealed and linked
end to end: **one** `AGENT` step whose admitted binding dispatches the existing chat
generation executor. Deliberately not a phase-per-step graph -- an implementation that
cannot say which phase a provider stream is in would be naming those steps' meanings after
the fact.

The step's component is `chat.turn@1`, which `execution.implementations` registers as
dispatchable, so this definition is sealable by construction: if the binding were ever
removed, sealing this plan fails loudly instead of producing an artifact nothing consumes.

Definition and version are separate from the plan's hash: `WorkflowDefinition` is what an
author names, `materialise_workflow` is what the seal stores.
"""

from __future__ import annotations

from typing import Final

from omnivia_core_runtime.execution.implementations import (
    CHAT_TURN_COMPONENT_ID,
    CHAT_TURN_COMPONENT_VERSION,
)
from omnivia_core_runtime.execution.profile import EXECUTION_CLASS_AGENT
from omnivia_core_runtime.execution.workflow import (
    MaterialisedWorkflow,
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)

#: The workflow a chat turn is admitted as.
CHAT_TURN_WORKFLOW_ID: Final = "chat.turn"
CHAT_TURN_WORKFLOW_VERSION: Final = "1.0.0"

#: The one step. Named for what it does, not for its position: the plan may grow phases
#: later without this step's identity moving.
CHAT_TURN_STEP_ID: Final = "turn"


def chat_turn_definition() -> WorkflowDefinition:
    """The declared workflow: one Agent step, no dependencies, no branch or loop."""
    return WorkflowDefinition(
        workflow_id=CHAT_TURN_WORKFLOW_ID,
        version=CHAT_TURN_WORKFLOW_VERSION,
        steps=(
            StepDefinition(
                step_id=CHAT_TURN_STEP_ID,
                component_id=CHAT_TURN_COMPONENT_ID,
                component_version=CHAT_TURN_COMPONENT_VERSION,
                execution_class=EXECUTION_CLASS_AGENT,
            ).sealed(),
        ),
    ).sealed()


def chat_turn_plan() -> MaterialisedWorkflow:
    """The plan to seal: the definition at its deterministic positions and hashes."""
    return materialise_workflow(chat_turn_definition())
