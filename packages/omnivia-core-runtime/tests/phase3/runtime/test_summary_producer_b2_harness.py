"""Dev/test B2 harness for the C11 Write summary artifact step.

Seals and admits the Workspace Activity Summary plan through the production Workflow
`workflow.start` path (injected release authority), claims the canonical step through the
production RuntimeScheduler, dispatches the named implementation only through the test
harness's own registry, writes the Core-owned artifact, settles the step, and captures the
end-to-end receipt/card/read-back evidence. No production route, IPC, registration or
activation is added.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.chat_workspace_activity_summary import SummaryRefused
from omnivia_core_runtime.service.handlers.workflow import WORKFLOW_START_OPERATION
from omnivia_core_runtime.service.summary_release import (
    ApprovedSummaryRelease,
    CoreSystemSummaryReleaseAuthority,
    SummaryReleaseInvalid,
)
from omnivia_core_runtime.service.summary_runtime_worker import (
    SummaryImplementationRegistry,
    SummaryImplementationUnresolved,
    SummaryRuntimeWorker,
)
from omnivia_core_runtime.service.summary_text import (
    ReportingWindow,
    SummaryIncomplete,
    summarise,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.retrieval import CONFIGURED_LOCAL_OWNER

WS = live.WORKSPACE_ID
VIEWER = CONFIGURED_LOCAL_OWNER
REFERENCE = "artifact-ref-c11-harness"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def dispatcher(holder: m1.Owned) -> app.ApplicationDispatcher:
    return app.dispatcher(
        holder,
        releases=(app.release(), app.release(plan.workspace_summary_plan())),
    )


def start(served: app.ApplicationDispatcher, workflow_id: str, version: str, key: str) -> str:
    response = served.dispatch(
        app.request(
            WORKFLOW_START_OPERATION,
            {"workflow_id": workflow_id, "workflow_version": version},
            request_id=f"req-{key}",
            idempotency_key=key,
        )
    )
    return app.run_id_of(response)


def complete_both(holder: m1.Owned, run_id: str) -> None:
    scheduler = live.scheduler(holder)
    first = scheduler.claim_next()
    assert first is not None and first.run_id == run_id
    second = scheduler.complete(first, result_kind="runtime_completion", result={"ok": True})
    assert second is not None
    assert scheduler.complete(second, result_kind="runtime_completion", result={"ok": True}) is None


def summary_run(served: app.ApplicationDispatcher, key: str) -> str:
    return start(
        served,
        plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
        plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        key,
    )


def test_b2_harness_admits_claims_dispatches_writes_and_settles(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-harness-source")
    complete_both(owned, source)

    run_id = summary_run(served, "idem-harness-summary")
    scheduler = live.scheduler(owned)
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    assert claim.run_step_id
    outcome = driver.dispatch_summary_claim(
        owned.connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        summariser=lambda runs, initiating_user_id: "# weekly summary\n",
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title="Weekly activity summary",
        declared_at_us=claim.claimed_at_us + 10_000,
    )
    assert outcome.status == driver.OUTCOME_SUCCEEDED
    assert outcome.completed_run_ids == (source,)
    assert outcome.card is not None and outcome.card["state"] == "ready"
    content = driver.read_summary_through_step(
        owned.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=REFERENCE,
        initiating_user_id=VIEWER,
    )
    assert content == b"# weekly summary\n"
    assert scheduler.complete(
        claim, result_kind="runtime_completion", result={"artifact": outcome.reference_id}
    ) is None
    assert live.run_status(owned, run_id) == "succeeded"
    assert outcome.revision == 1 and outcome.artifact_id is not None


def test_b2_harness_empty_summary_settles_without_artifact(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-harness-empty-source")
    complete_both(owned, source)
    run_id = summary_run(served, "idem-harness-empty-summary")
    scheduler = live.scheduler(owned)
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    outcome = driver.dispatch_summary_claim(
        owned.connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        summariser=lambda runs, initiating_user_id: "",
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title="Weekly activity summary",
        declared_at_us=claim.claimed_at_us + 10_000,
    )
    assert outcome.status == driver.OUTCOME_EMPTY
    assert (
        owned.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )
    assert scheduler.complete(
        claim, result_kind="runtime_completion", result={"empty": True}
    ) is None
    assert live.run_status(owned, run_id) == "succeeded"


def test_b2_harness_unauthorised_viewer_is_refused_before_write(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    run_id = summary_run(served, "idem-harness-unauth-summary")
    scheduler = live.scheduler(owned)
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    with pytest.raises(SummaryRefused):
        driver.dispatch_summary_claim(
            owned.connection,
            owned.identity,
            claim=claim,
            blobs_root=tmp_path / "blobs",
            summariser=lambda runs, initiating_user_id: "# weekly summary\n",
            initiating_user_id="not-the-owner",
            reference_id=REFERENCE,
            title="Weekly activity summary",
            declared_at_us=claim.claimed_at_us + 10_000,
        )
    assert (
        owned.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )
    scheduler.fail(claim, failure=live.FATAL)


def test_b2_harness_failure_settles_and_never_shows_ready(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-harness-abort-source")
    complete_both(owned, source)
    run_id = summary_run(served, "idem-harness-abort-summary")
    scheduler = live.scheduler(owned)
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort after 0019")

    monkeypatch.setattr(art, "complete_artifact_reference", boom)
    with pytest.raises(RuntimeError):
        driver.dispatch_summary_claim(
            owned.connection,
            owned.identity,
            claim=claim,
            blobs_root=tmp_path / "blobs",
            summariser=lambda runs, initiating_user_id: "# weekly summary\n",
            initiating_user_id=VIEWER,
            reference_id=REFERENCE,
            title="Weekly activity summary",
            declared_at_us=claim.claimed_at_us + 10_000,
        )
    with pytest.raises(art.ArtifactReferenceRefused, match="^interrupted_unknown$"):
        art.read_artifact_reference(
            owned.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        )
    scheduler.fail(claim, failure=live.FATAL)
    assert live.run_status(owned, run_id) == "failed"


def test_the_core_summariser_emits_the_owner_format_and_empty_is_no_artifact(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-summary-format")
    complete_both(owned, source)
    source_run = __import__("omnivia_core_runtime.storage.agent_runtime", fromlist=["read_run"]).read_run(
        owned.connection, workspace_id=WS, run_id=source
    )
    assert source_run is not None and source_run.finished_at is not None
    from datetime import datetime

    finished_us = int(
        datetime.fromisoformat(source_run.finished_at).timestamp()
        * 1_000_000
    )
    window = ReportingWindow(start_us=finished_us - 1, end_us=finished_us + 1)
    text = summarise(
        owned.connection, workspace_id=WS, viewer_id=VIEWER, window=window
    )
    assert text is not None
    assert text.startswith("# Workspace Activity Summary\n\nReporting window (UTC): ")
    assert "Completed workflow runs: 1\n" in text
    assert "| workflow-review" in text
    assert text.endswith("\n")
    empty_window = ReportingWindow(start_us=finished_us + 10, end_us=finished_us + 20)
    assert summarise(
        owned.connection, workspace_id=WS, viewer_id=VIEWER, window=empty_window
    ) is None
    with pytest.raises(SummaryIncomplete):
        summarise(
            owned.connection, workspace_id=WS, viewer_id="not-the-owner", window=window
        )


def test_the_release_authority_and_registry_refuse_unapproved_material() -> None:
    summary_plan = plan.workspace_summary_plan()
    missing = CoreSystemSummaryReleaseAuthority(None)
    assert (
        missing(
            workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
            workflow_version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        )
        is None
    )
    bad = ApprovedSummaryRelease(
        release_id="release-bad",
        workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
        workflow_version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        plan=summary_plan,
        plan_digest="sha256:" + "0" * 64,
        component_implementation_digest="sha256:" + "8" * 64,
        execution_profile_digest="sha256:" + "9" * 64,
        effective_policy_digest="sha256:" + "a" * 64,
    )
    with pytest.raises(SummaryReleaseInvalid):
        CoreSystemSummaryReleaseAuthority(bad)(
            workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
            workflow_version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        )
    registry = SummaryImplementationRegistry()
    assert registry.resolve(plan.WORKSPACE_SUMMARY_COMPONENT_ID, "1.0.0") == (
        plan.WORKSPACE_SUMMARY_COMPONENT_ID
    )
    with pytest.raises(SummaryImplementationUnresolved):
        registry.resolve(plan.WORKSPACE_SUMMARY_COMPONENT_ID, "1.0.1")


def test_production_release_authority_and_worker_qualify_the_exact_step(
    owned: m1.Owned, tmp_path: Path
) -> None:
    summary_plan = plan.workspace_summary_plan()
    manifest = ApprovedSummaryRelease(
        release_id="release-c11-approved",
        workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
        workflow_version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        plan=summary_plan,
        plan_digest=summary_plan.content_hash,
        component_implementation_digest="sha256:" + "8" * 64,
        execution_profile_digest="sha256:" + "9" * 64,
        effective_policy_digest="sha256:" + "a" * 64,
    )
    authority = CoreSystemSummaryReleaseAuthority(manifest)
    base = app.resolver(app.release())

    def resolve(**kwargs: Any) -> Any:
        return authority(**kwargs) or base(**kwargs)

    served = app.dispatcher(owned, resolve_release=resolve)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-qual-source")
    complete_both(owned, source)
    run_id = summary_run(served, "idem-qual-summary")
    scheduler = live.scheduler(owned)
    worker = SummaryRuntimeWorker(
        scheduler=scheduler,
        registry=SummaryImplementationRegistry(),
        blobs_root=tmp_path / "blobs",
        summariser=lambda runs, initiating_user_id: "# qualified summary\n",
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title="Weekly activity summary",
        declared_at_us=live.WALL_US + 1_000,
        enabled=True,
    )
    assert worker.run_once(owned.connection, owned.identity) == "succeeded"
    assert live.run_status(owned, run_id) == "succeeded"
    view = art.read_artifact_reference(
        owned.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert (view.state, view.revision) == ("ready", 1)
    assert (
        driver.read_summary_through_step(
            owned.connection,
            tmp_path / "blobs",
            workspace_id=WS,
            reference_id=REFERENCE,
            initiating_user_id=VIEWER,
        )
        == b"# qualified summary\n"
    )
    # The exact decision record is the admitted release/plan on the canonical Run.
    row = owned.connection.execute(
        "SELECT definition_id, definition_version FROM omnivia_runtime_runs "
        "WHERE workspace_id = ? AND run_id = ?",
        (WS, run_id),
    ).fetchone()
    assert tuple(row) == (plan.WORKSPACE_SUMMARY_WORKFLOW_ID, plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION)


def test_b2_harness_evidence_shape() -> None:
    """The plan/step the harness seals names the owner-selected producer."""
    assert plan.workspace_summary_definition().workflow_id == "workspace.activity.summary"
    assert plan.WORKSPACE_SUMMARY_STEP_KIND == "workflow.deterministic"
    assert plan.workspace_summary_plan().steps[0].component_id == (
        plan.WORKSPACE_SUMMARY_COMPONENT_ID
    )
