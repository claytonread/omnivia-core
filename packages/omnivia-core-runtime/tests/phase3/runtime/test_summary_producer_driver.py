"""Disabled B2 producer driver for the C11 Write summary artifact step."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_application_audit_idempotency_migration as m1
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.chat_workspace_activity_summary import SummaryRefused
from omnivia_core_runtime.service.runtime_scheduler import RuntimeClaim
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = m18.WORKSPACE_ID
RUN = m18.RUN_ID
STEP = m18.STEP_ID
BASE_US = m18.BASE_US
REFERENCE = "artifact-ref-c11-step"
TITLE = "Weekly activity summary"
VIEWER = "local-user"


@pytest.fixture
def admitted(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    m18.seed_job(holder)
    with m18.guarded(holder):
        m18.insert_run(
            holder,
            definition_kind="workflow",
            definition_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
            definition_version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        )
        m18.insert_step(holder, step_kind=plan.WORKSPACE_SUMMARY_STEP_KIND)
        m18.insert_step_state(holder)
        m18.insert_event(
            holder,
            sequence=0,
            runtime_event_id="evt-c11-step-admitted",
            event_kind="run_admitted",
            run_status="admitted",
            occurred_at_us=BASE_US,
        )
        m18.insert_event(
            holder,
            sequence=1,
            runtime_event_id="evt-c11-step-started",
            event_kind="run_started",
            run_status="running",
            occurred_at_us=BASE_US + 1,
        )
    with l2a.writer(holder) as writer:
        writer.record_step_status(
            run_step_id=STEP, status="running", observed_at_us=BASE_US + 3
        )
    with m18.guarded(holder):
        m18.insert_event(
            holder,
            sequence=2,
            runtime_event_id="evt-c11-step-succeeded",
            event_kind="run_succeeded",
            run_status="succeeded",
            occurred_at_us=BASE_US + 2,
        )
    yield holder
    holder.connection.close()


def claim(holder: m1.Owned, step_id: str = STEP) -> RuntimeClaim:
    return RuntimeClaim(
        workspace_id=WS,
        run_id=RUN,
        job_id=m18.JOB_ID,
        run_step_id=step_id,
        runtime_attempt_id="attempt-c11-step",
        runtime_attempt_number=1,
        application_attempt_number=1,
        service_instance_id=m1.SERVICE_INSTANCE,
        fencing_generation=holder.generation,
        claimed_at_us=BASE_US + 4,
    )


def dispatch(holder: m1.Owned, tmp_path: Path, summariser, *, step_id: str = STEP) -> driver.SummaryProducerOutcome:
    return driver.dispatch_summary_claim(
        holder.connection,
        holder.identity,
        claim=claim(holder, step_id),
        blobs_root=tmp_path / "blobs",
        summariser=summariser,
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title=TITLE,
        declared_at_us=BASE_US + 10_000,
    )


def test_the_plan_names_a_deterministic_write_step_without_registering_it() -> None:
    workflow = plan.workspace_summary_definition()
    assert workflow.workflow_id == "workspace.activity.summary"
    assert plan.WORKSPACE_SUMMARY_STEP_KIND == "workflow.write_summary_artifact"
    assert [step.execution_class for step in plan.workspace_summary_plan().steps] == [
        "DETERMINISTIC"
    ]
    # No default registration or route: the driver is absent from the built-in dispatch set.
    from omnivia_core_runtime.execution.implementations import builtin

    assert builtin(plan.WORKSPACE_SUMMARY_COMPONENT_ID) is None
    assert not hasattr(driver, "DEFAULT_SUMMARISER")


def test_the_named_step_writes_and_reads_back_through_the_driver(
    admitted: m1.Owned, tmp_path: Path
) -> None:
    outcome = dispatch(
        admitted, tmp_path, lambda runs, initiating_user_id: "# summary\nok\n"
    )
    assert outcome.status == driver.OUTCOME_SUCCEEDED
    assert outcome.completed_run_ids == (RUN,)
    assert outcome.revision == 1 and outcome.artifact_id is not None
    assert outcome.card is not None and outcome.card["title"] == TITLE
    assert (
        driver.read_summary_through_step(
            admitted.connection,
            tmp_path / "blobs",
            workspace_id=WS,
            reference_id=REFERENCE,
            initiating_user_id=VIEWER,
        )
        == b"# summary\nok\n"
    )


def test_an_empty_summariser_writes_no_artifact(admitted: m1.Owned, tmp_path: Path) -> None:
    outcome = dispatch(admitted, tmp_path, lambda runs, initiating_user_id: "")
    assert outcome.status == driver.OUTCOME_EMPTY
    assert outcome.reference_id == REFERENCE and outcome.revision is None
    assert (
        admitted.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )
    assert (
        admitted.connection.execute("SELECT COUNT(*) FROM omnivia_runtime_artifacts").fetchone()[0]
        == 0
    )


def test_a_claim_for_another_step_is_not_dispatched(
    admitted: m1.Owned, tmp_path: Path
) -> None:
    outcome = dispatch(
        admitted, tmp_path, lambda runs, initiating_user_id: "x", step_id="step-unknown"
    )
    assert outcome.status == driver.OUTCOME_NOT_NAMED_STEP
    assert outcome.card is None


def test_an_unauthorised_viewer_is_refused_before_any_write(
    admitted: m1.Owned, tmp_path: Path
) -> None:
    with pytest.raises(SummaryRefused):
        driver.dispatch_summary_claim(
            admitted.connection,
            admitted.identity,
            claim=claim(admitted),
            blobs_root=tmp_path / "blobs",
            summariser=lambda runs, initiating_user_id: "x",
            initiating_user_id="not-the-owner",
            reference_id=REFERENCE,
            title=TITLE,
            declared_at_us=BASE_US + 10_000,
        )
    assert (
        admitted.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )


def test_an_aborted_step_never_shows_ready(
    admitted: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort after 0019")

    monkeypatch.setattr(art, "complete_artifact_reference", boom)
    with pytest.raises(RuntimeError):
        dispatch(admitted, tmp_path, lambda runs, initiating_user_id: "# summary\n")
    with pytest.raises(art.ArtifactReferenceRefused, match="^interrupted_unknown$"):
        art.read_artifact_reference(
            admitted.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        )
