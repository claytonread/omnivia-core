"""Focused driver guards for the disabled C11 B2 summary producer."""

from __future__ import annotations

from pathlib import Path

import test_application_audit_idempotency_migration as m1
import test_rt102_agent_runtime_migration as m18
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.runtime_scheduler import RuntimeClaim
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = m18.WORKSPACE_ID
RUN = m18.RUN_ID
STEP = m18.STEP_ID
BASE_US = m18.BASE_US


def test_the_plan_names_a_deterministic_write_step_without_registering_it() -> None:
    workflow = plan.workspace_summary_definition()
    assert workflow.workflow_id == "workspace.activity.summary"
    assert plan.WORKSPACE_SUMMARY_STEP_KIND == "workflow.deterministic"
    assert [step.execution_class for step in plan.workspace_summary_plan().steps] == [
        "DETERMINISTIC"
    ]
    from omnivia_core_runtime.execution.implementations import builtin

    assert builtin(plan.WORKSPACE_SUMMARY_COMPONENT_ID) is None
    assert not hasattr(driver, "DEFAULT_SUMMARISER")


def test_a_claim_for_an_unknown_step_is_not_dispatched(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        m18.seed_run_with_step(holder)
        claim = RuntimeClaim(
            workspace_id=WS,
            run_id=RUN,
            job_id=m18.JOB_ID,
            run_step_id="step-unknown",
            runtime_attempt_id="attempt-c11-step",
            runtime_attempt_number=1,
            application_attempt_number=1,
            service_instance_id=m1.SERVICE_INSTANCE,
            fencing_generation=holder.generation,
            claimed_at_us=BASE_US + 4,
        )
        outcome = driver.dispatch_summary_claim(
            holder.connection,
            holder.identity,
            claim=claim,
            blobs_root=tmp_path / "blobs",
            summariser=lambda runs, initiating_user_id: "x",
            initiating_user_id="local-user",
            reference_id="artifact-ref-c11-step",
            title="Weekly activity summary",
            declared_at_us=BASE_US + 10_000,
        )
        assert outcome.status == driver.OUTCOME_NOT_NAMED_STEP
        assert outcome.card is None
    finally:
        holder.connection.close()
