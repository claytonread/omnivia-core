"""D2: only a sealable plan reaches the plan record.

The seal round-trip needs an application audit event in the fixture (0027's guard requires
the plan's ``audit_ref`` to name a real audit event of its workspace), which this module
does not yet build -- so what is proved here is the half that matters most: an agent step
naming an unregistered implementation is refused BEFORE anything is stored.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.execution.workflow import (
    EXECUTION_CLASS_AGENT,
    MaterialisedWorkflow,
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.workflow_runs import workflow_writer

m1 = manifest.m1
WORKSPACE_ID = manifest.WORKSPACE_ID


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def seal(holder: m1.Owned, plan: MaterialisedWorkflow):
    with workflow_writer(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ) as writer:
        return writer.seal_plan(plan, sealed_at_us=manifest.BASE_US, audit_ref="r151-b2")


def test_a_plan_naming_an_unregistered_agent_implementation_is_refused_before_storage(
    owned: m1.Owned,
) -> None:
    from omnivia_core_runtime.execution.implementations import UnsealableImplementation

    definition = WorkflowDefinition(
        workflow_id="chat.unregistered",
        version="1.0.0",
        steps=(
            StepDefinition(
                step_id="turn",
                component_id="chat.not.registered",
                component_version="1.0.0",
                execution_class=EXECUTION_CLASS_AGENT,
            ).sealed(),
        ),
    ).sealed()
    with pytest.raises(UnsealableImplementation):
        seal(owned, materialise_workflow(definition))
    # Nothing was stored: a refused seal leaves no plan row behind.
    row = owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workflow_plans WHERE workflow_id = 'chat.unregistered'"
    ).fetchone()
    assert row == (0,)
