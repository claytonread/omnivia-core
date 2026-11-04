"""D2: the chat turn's plan seals, and an unsealable one never reaches the record.

0027 requires a plan's ``audit_ref`` to name a real application audit event of its
workspace, so the fixture records one rather than passing a string -- a faked reference
would prove the guard away instead of proving the seal.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.execution.implementations import CHAT_TURN_COMPONENT_ID
from omnivia_core_runtime.execution.workflow import (
    EXECUTION_CLASS_AGENT,
    MaterialisedWorkflow,
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service.chat_turn_workflow import (
    CHAT_TURN_STEP_ID,
    CHAT_TURN_WORKFLOW_ID,
    CHAT_TURN_WORKFLOW_VERSION,
    chat_turn_plan,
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


def seal(holder: m1.Owned, plan: MaterialisedWorkflow, *, audit_ref: str):
    with workflow_writer(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ) as writer:
        return writer.seal_plan(plan, sealed_at_us=manifest.BASE_US, audit_ref=audit_ref)


def record_audit_event(holder: m1.Owned, audit_ref: str) -> None:
    """A real audit event: 0027's plan guard requires its workspace to hold one."""
    with fenced_transaction(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ):
        holder.connection.execute(
                "INSERT INTO omnivia_application_audit_events "
            "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
            "correlation_id, trace_id, granted_authority_json, outcome_class, "
            "error_code, recorded_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 'succeeded', NULL, ?)",
            (
                audit_ref,
                WORKSPACE_ID,
                "actor-b2",
                "chat.turn.seal",
                "qualification",
                audit_ref,
                audit_ref,
                audit_ref,
                manifest.BASE_US,
            ),
        )
    assert holder.connection.execute(
        "SELECT COUNT(*) FROM omnivia_application_audit_events "
        "WHERE audit_ref = ? AND workspace_id = ?",
        (audit_ref, WORKSPACE_ID),
    ).fetchone() == (1,)


def test_the_chat_turn_plan_seals_into_the_real_plan_record(owned: m1.Owned) -> None:
    record_audit_event(owned, "audit-chat-turn-seal")
    stored = seal(owned, chat_turn_plan(), audit_ref="audit-chat-turn-seal")
    assert (stored.workflow_id, stored.workflow_version) == (
        CHAT_TURN_WORKFLOW_ID,
        CHAT_TURN_WORKFLOW_VERSION,
    )
    assert stored.plan_hash == chat_turn_plan().content_hash
    assert [
        (step.step_id, step.component_id, step.execution_class) for step in stored.steps
    ] == [(CHAT_TURN_STEP_ID, CHAT_TURN_COMPONENT_ID, EXECUTION_CLASS_AGENT)]


def test_re_sealing_identical_content_is_a_replay(owned: m1.Owned) -> None:
    record_audit_event(owned, "audit-chat-turn-seal")
    first = seal(owned, chat_turn_plan(), audit_ref="audit-chat-turn-seal")
    second = seal(owned, chat_turn_plan(), audit_ref="audit-chat-turn-seal")
    assert second.plan_hash == first.plan_hash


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
        seal(owned, materialise_workflow(definition), audit_ref="audit-chat-turn-seal")
    # Nothing was stored: a refused seal leaves no plan row behind.
    row = owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workflow_plans WHERE workflow_id = 'chat.unregistered'"
    ).fetchone()
    assert row == (0,)
