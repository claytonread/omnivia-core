"""Dev/test B2 harness for the C11 Write summary artifact step.

Seals and admits the Workspace Activity Summary plan through the production Workflow
`workflow.start` path, from the signed publication an App Release test double hands the
(explicitly enabled) first-publication boundary, claims the canonical step through the
production RuntimeScheduler, dispatches the named implementation only through the test
harness's own registry, writes the Core-owned artifact, settles the step, and captures the
end-to-end receipt/card/read-back evidence. No production route, IPC, registration or
activation is added.

Every summary Run is admitted for one scheduled occurrence by :func:`summary_run`, the
harness's test-only admission adapter (no production one exists): it records the pending
occurrence, freezes its reporting window, starts the Run through `workflow.start` and
marks the occurrence admitted. The producer refuses a Run no occurrence admitted.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_summary_release_publication as app_release
import test_t0688_workflow_runtime_hardening_repository as ip06
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.execution.workflow import (
    StepDefinition,
    WorkflowDefinition,
    materialise_workflow,
)
from omnivia_core_runtime.ownership.fencing import StaleGeneration
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.ownership.lease import acquire_lease
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.service import chat_summary_artifact as summary_writer
from omnivia_core_runtime.service import chat_workspace_activity_summary as composition
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import summary_reporting_window as windows
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.chat_workspace_activity_summary import SummaryRefused
from omnivia_core_runtime.service.handlers.workflow import (
    WORKFLOW_START_OPERATION,
    WorkflowRelease,
)
from omnivia_core_runtime.service.runtime_scheduler import (
    RuntimeClaim,
    RuntimeScheduler,
    RuntimeSchedulingError,
    RuntimeStopRequested,
)
from omnivia_core_runtime.service.summary_release import is_adopted_summary_release
from omnivia_core_runtime.service.summary_runtime_worker import (
    SummaryImplementationRegistry,
    SummaryImplementationUnresolved,
    SummaryRuntimeWorker,
    summary_runtime_scheduler,
)
from omnivia_core_runtime.service.summary_text import (
    ReportingWindow,
    SummaryIncomplete,
    summarise,
)
from omnivia_core_runtime.storage.agent_runtime import runtime_writer
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.retrieval import CONFIGURED_LOCAL_OWNER
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    read_unsettled_stop_request,
    runtime_stop_writer,
)
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    read_runtime_definition_binding,
)

WS = live.WORKSPACE_ID
VIEWER = CONFIGURED_LOCAL_OWNER
HOUR_US = 3_600_000_000
WEEK_US = 7 * 24 * HOUR_US
#: The first Monday 09:00 Sydney after the harness clock: sources completed at WALL are
#: inside its history-start window.
FIRST_SLOT_US = composition.next_scheduled_slot(WS, live.WALL_US).scheduled_for_us
SECOND_SLOT_US = FIRST_SLOT_US + WEEK_US
#: The reference is the occurrence id.
REFERENCE = composition.scheduled_slot_for(WS, FIRST_SLOT_US).occurrence_id
#: The deterministic Core formatter's exact bytes for one source completed at WALL,
#: inside the first occurrence's history-start window.
FIRST_SUMMARY = (
    b"# Workspace Activity Summary\n"
    b"\n"
    b"Reporting window (UTC): beginning of workspace history to 2026-09-06T23:00:00.000000Z\n"
    b"Completed workflow runs: 1\n"
    b"\n"
    b"- 2026-09-03T00:00:00.000000Z | workflow-review\n"
)


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def dispatcher(
    holder: m1.Owned, *, clock: FakeClock | None = None
) -> app.ApplicationDispatcher:
    """The summary release comes only from App Release's signed publication."""
    summary = app_release.authority(holder)
    other = app.resolver(app.release())
    return app.dispatcher(
        holder,
        clock=clock,
        resolve_release=lambda **named: summary(**named) or other(**named),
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


def complete_both(holder: m1.Owned, run_id: str, *, clock: FakeClock | None = None) -> None:
    scheduler = live.scheduler(holder, clock=clock)
    first = scheduler.claim_next()
    assert first is not None and first.run_id == run_id
    second = scheduler.complete(first, result_kind="runtime_completion", result={"ok": True})
    assert second is not None
    assert scheduler.complete(second, result_kind="runtime_completion", result={"ok": True}) is None


def summary_run(
    holder: m1.Owned,
    served: app.ApplicationDispatcher,
    key: str,
    *,
    slot_us: int = FIRST_SLOT_US,
    blobs_root: Path | None = None,
) -> str:
    """Test-only admission adapter: occurrence, frozen window, Run, admitted occurrence."""
    slot = composition.scheduled_slot_for(WS, slot_us)
    record = composition._read_occurrence(
        holder.connection, workspace_id=WS, occurrence_id=slot.occurrence_id
    ) or composition._insert_pending(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        slot=slot,
        created_at_us=slot_us,
    )
    windows.freeze_reporting_window(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        occurrence_id=slot.occurrence_id,
        blobs_root=blobs_root,
        frozen_at_us=slot_us + HOUR_US,
    )
    run_id = start(
        served,
        plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
        plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        key,
    )
    composition._mark_admitted(
        holder.connection,
        holder.identity,
        record=record,
        fencing_generation=holder.generation,
        run_id=run_id,
        admitted_at_us=slot_us + HOUR_US,
    )
    return run_id


def test_b2_harness_admits_claims_dispatches_writes_and_settles(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-harness-source")
    complete_both(owned, source)

    run_id = summary_run(owned, served, "idem-harness-summary")
    stored = read_runtime_definition_binding(
        owned.connection, workspace_id=WS, run_id=run_id
    )
    assert stored is not None
    # The Run is bound to real canonical addresses and the adopted manifest identity.
    assert stored.binding["releaseRef"] == {
        "releaseId": "release-c11-1",
        "manifestIdentity": app_release.identity_of(app_release.publish()),
    }
    assert stored.binding["definitionDigest"] == plan.workspace_summary_plan().definition_hash
    assert stored.binding["componentImplementationDigests"] == {
        plan.WORKSPACE_SUMMARY_COMPONENT_ID: plan.workspace_summary_implementation().digest()
    }
    assert stored.binding["executionProfileDigest"] == (
        plan.workspace_summary_profile().content_hash
    )
    assert stored.binding["effectivePolicyDigest"] == plan.workspace_summary_policy_digest()
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    assert claim.run_step_id
    outcome = driver.dispatch_summary_claim(
        owned.connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title="Weekly activity summary",
        declared_at_us=claim.claimed_at_us + 10_000,
    )
    assert outcome.status == driver.OUTCOME_SUCCEEDED
    assert outcome.completed_run_ids == (source,)
    frozen = windows.read_frozen_window(owned.connection, workspace_id=WS, occurrence_id=REFERENCE)
    assert frozen is not None
    assert (frozen.start_kind, frozen.window) == (
        windows.HISTORY_START,
        windows.ReportingWindow(start_us=None, end_us=FIRST_SLOT_US),
    )
    assert outcome.card is not None and outcome.card["state"] == "ready"
    content = driver.read_summary_through_step(
        owned.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=REFERENCE,
        initiating_user_id=VIEWER,
    )
    assert content == FIRST_SUMMARY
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
    run_id = summary_run(owned, served, "idem-harness-empty-summary")
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    outcome = driver.dispatch_summary_claim(
        owned.connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        summariser=lambda window, rows, initiating_user_id: "",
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
    run_id = summary_run(owned, served, "idem-harness-unauth-summary")
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    with pytest.raises(SummaryRefused):
        driver.dispatch_summary_claim(
            owned.connection,
            owned.identity,
            claim=claim,
            blobs_root=tmp_path / "blobs",
            summariser=lambda window, rows, initiating_user_id: "# weekly summary\n",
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
    run_id = summary_run(owned, served, "idem-harness-abort-summary")
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort after 0019")

    monkeypatch.setattr(art, "_complete_locked", boom)
    with pytest.raises(RuntimeError):
        driver.dispatch_summary_claim(
            owned.connection,
            owned.identity,
            claim=claim,
            blobs_root=tmp_path / "blobs",
            summariser=lambda window, rows, initiating_user_id: "# weekly summary\n",
            initiating_user_id=VIEWER,
            reference_id=REFERENCE,
            title="Weekly activity summary",
            declared_at_us=claim.claimed_at_us + 10_000,
        )
    # The aborted publication kept neither the 0019 row nor `ready`.
    assert reference_state(owned) == "generating"
    assert artifact_rows(owned) == 0
    scheduler.fail(claim, failure=live.FATAL)
    assert live.run_status(owned, run_id) == "failed"
    assert reference_state(owned) == "failed"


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


def test_the_registry_resolves_only_the_exact_component_version() -> None:
    registry = SummaryImplementationRegistry()
    assert registry.resolve(plan.WORKSPACE_SUMMARY_COMPONENT_ID, "1.0.0") == (
        plan.WORKSPACE_SUMMARY_COMPONENT_ID
    )
    with pytest.raises(SummaryImplementationUnresolved):
        registry.resolve(plan.WORKSPACE_SUMMARY_COMPONENT_ID, "1.0.1")


def reference_state(owned: m1.Owned) -> str:
    return art.read_artifact_reference(
        owned.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    ).state


def artifact_rows(owned: m1.Owned) -> int:
    return app.count(owned, "omnivia_runtime_artifacts")


def summary_worker(
    owned: m1.Owned, tmp_path: Path, *, clock: FakeClock | None = None
) -> SummaryRuntimeWorker:
    return SummaryRuntimeWorker(
        scheduler=live.scheduler(owned, clock=clock),
        registry=SummaryImplementationRegistry(),
        blobs_root=tmp_path / "blobs",
        initiating_user_id=VIEWER,
        # Each claimed Run's reference is its own occurrence's.
        reference_id=None,
        title="Weekly activity summary",
        enabled=True,
    )


def test_the_worker_qualifies_the_exact_step_of_an_adopted_release(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-qual-source")
    complete_both(owned, source)
    run_id = summary_run(owned, served, "idem-qual-summary")
    worker = summary_worker(owned, tmp_path)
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
        == FIRST_SUMMARY
    )
    # The exact decision record is the admitted release/plan on the canonical Run.
    row = owned.connection.execute(
        "SELECT definition_id, definition_version FROM omnivia_runtime_runs "
        "WHERE workspace_id = ? AND run_id = ?",
        (WS, run_id),
    ).fetchone()
    assert tuple(row) == (plan.WORKSPACE_SUMMARY_WORKFLOW_ID, plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION)


# --- the producer executes only the adopted release -----------------------------------


def bound(**overrides: Any) -> WorkflowRelease:
    """The exact material, as adoption states it, with the named facts changed."""
    return WorkflowRelease(
        plan=plan.workspace_summary_plan(),
        material={
            "releaseRef": {
                "releaseId": "release-c11-1",
                "manifestIdentity": app_release.identity_of(app_release.publish()),
            },
            **plan.workspace_summary_release_material(),
            **overrides,
        },
    )


def another_plan() -> WorkflowRelease:
    """The named step and one more, claiming the canonical definition address."""
    steps = plan.workspace_summary_definition().steps
    extra = StepDefinition(
        step_id="write_again",
        component_id=plan.WORKSPACE_SUMMARY_COMPONENT_ID,
        component_version=plan.WORKSPACE_SUMMARY_COMPONENT_VERSION,
        execution_class=steps[0].execution_class,
        depends_on=(plan.WORKSPACE_SUMMARY_STEP_ID,),
    ).sealed()
    sealed = materialise_workflow(
        WorkflowDefinition(
            workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
            version=plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
            steps=(*steps, extra),
        ).sealed()
    )
    claiming = replace(
        sealed, definition_hash=plan.workspace_summary_plan().definition_hash
    ).sealed()
    return WorkflowRelease(plan=claiming, material=bound().material)


def claimed_under(
    owned: m1.Owned, release: WorkflowRelease
) -> tuple[str, RuntimeClaim]:
    """One completed source Run, then a claimed summary Run bound to `release`."""
    served = app.dispatcher(owned, releases=(app.release(), release))
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-bound-source")
    complete_both(owned, source)
    run_id = summary_run(owned, served, "idem-bound-summary")
    claim = live.scheduler(owned).claim_next()
    assert claim is not None and claim.run_id == run_id
    return run_id, claim


def dispatch(
    connection: Any, owned: m1.Owned, claim: RuntimeClaim, tmp_path: Path
) -> driver.SummaryProducerOutcome:
    return driver.dispatch_summary_claim(
        connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        summariser=lambda window, rows, initiating_user_id: "# weekly summary\n",
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title="Weekly activity summary",
        declared_at_us=claim.claimed_at_us + 10_000,
    )


def no_effect(connection: Any, tmp_path: Path) -> bool:
    return not (tmp_path / "blobs").exists() and all(
        connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        for table in ("chat_artifact_references", "omnivia_runtime_artifacts")
    )


def test_the_producer_runs_the_exact_material(owned: m1.Owned, tmp_path: Path) -> None:
    """The control for the refusals below: unchanged, the same material is executed."""
    _, claim = claimed_under(owned, bound())
    assert dispatch(owned.connection, owned, claim, tmp_path).status == driver.OUTCOME_SUCCEEDED


@pytest.mark.parametrize(
    "release",
    [
        lambda: app.release(plan.workspace_summary_plan()),
        lambda: bound(releaseRef={"releaseId": "release-c11-1"}),
        lambda: bound(
            componentImplementationDigests={
                plan.WORKSPACE_SUMMARY_COMPONENT_ID: "sha256:" + "8" * 64
            }
        ),
        lambda: bound(executionProfileDigest="sha256:" + "9" * 64),
        lambda: bound(effectivePolicyDigest="sha256:" + "a" * 64),
        lambda: bound(
            modelPolicySnapshotRef={"snapshotId": "model-policy"},
            modelPolicySnapshotDigest="sha256:" + "7" * 64,
        ),
        another_plan,
    ],
    ids=[
        "placeholder_material",
        "never_adopted",
        "another_implementation",
        "another_profile",
        "another_policy",
        "a_model_policy",
        "another_plan",
    ],
)
def test_the_producer_refuses_any_other_material_before_any_effect(
    owned: m1.Owned, tmp_path: Path, release: Any
) -> None:
    _, claim = claimed_under(owned, release())
    with pytest.raises(driver.SummaryProducerRefused, match="^release_mismatch$"):
        dispatch(owned.connection, owned, claim, tmp_path)
    assert no_effect(owned.connection, tmp_path)


def run_rows(owned: m1.Owned, run_id: str) -> dict[str, list[tuple[Any, ...]]]:
    """Every row any table holds about one Run or its durable job."""
    (job_id,) = owned.connection.execute(
        "SELECT job_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND run_id = ?",
        (WS, run_id),
    ).fetchone()
    # Attempt outcomes and step states name a step or attempt rather than the Run.
    steps = "SELECT run_step_id FROM omnivia_runtime_run_steps WHERE run_id = ?"
    attempts = "SELECT attempt_id FROM omnivia_runtime_attempts WHERE run_id = ?"
    keyed = {
        "run_id": ("?", run_id),
        "job_id": ("?", job_id),
        "run_step_id": (steps, run_id),
        "attempt_id": (attempts, run_id),
    }
    rows: dict[str, list[tuple[Any, ...]]] = {}
    for (table,) in owned.connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall():
        columns = {row[1] for row in owned.connection.execute(f"PRAGMA table_info({table})")}
        for column, (values, value) in keyed.items():
            if column in columns:
                rows[f"{table}.{column}"] = sorted(
                    (
                        tuple(row)
                        for row in owned.connection.execute(
                            f"SELECT * FROM {table} WHERE {column} IN ({values})",
                            (value,),
                        )
                    ),
                    key=repr,
                )
    return rows


def test_the_worker_claims_past_an_older_unrelated_run_without_touching_it(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    unrelated = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-older-unrelated")
    before = run_rows(owned, unrelated)
    worker = summary_worker(owned, tmp_path)
    # Alone, the unrelated run is nothing to this worker.
    assert worker.run_once(owned.connection, owned.identity) == "idle"
    assert run_rows(owned, unrelated) == before

    run_id = summary_run(owned, served, "idem-younger-summary")
    # It does not hold the younger summary behind it. No Run has completed: empty.
    assert worker.run_once(owned.connection, owned.identity) == driver.OUTCOME_EMPTY
    assert live.run_status(owned, run_id) == "succeeded"
    assert worker.run_once(owned.connection, owned.identity) == "idle"
    assert run_rows(owned, unrelated) == before
    # It was runnable all along, and is still the generic scheduler's to claim.
    claim = live.scheduler(owned).claim_next()
    assert claim is not None and claim.run_id == unrelated
    assert run_rows(owned, unrelated) != before


@pytest.mark.parametrize(
    "release",
    [
        lambda: app.release(plan.workspace_summary_plan()),
        lambda: bound(effectivePolicyDigest="sha256:" + "a" * 64),
        another_plan,
    ],
    ids=["placeholder_material", "another_policy", "another_plan"],
)
def test_the_worker_never_claims_a_summary_run_of_any_other_material(
    owned: m1.Owned, tmp_path: Path, release: Any
) -> None:
    served = app.dispatcher(owned, releases=(release(),))
    run_id = summary_run(owned, served, "idem-worker-mismatch")
    before = run_rows(owned, run_id)
    worker = summary_worker(owned, tmp_path)
    assert worker.run_once(owned.connection, owned.identity) == "idle"
    assert run_rows(owned, run_id) == before
    assert no_effect(owned.connection, tmp_path)


def test_the_worker_settles_its_own_failed_step_failed(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-worker-fail-source")
    complete_both(owned, source)
    run_id = summary_run(owned, served, "idem-worker-fail-summary")

    def broken(window: Any, rows: Any, *, initiating_user_id: str) -> str:
        raise RuntimeError("summariser failed")

    worker = replace(summary_worker(owned, tmp_path), summariser=broken)
    assert worker.run_once(owned.connection, owned.identity) == "failed"
    assert live.run_status(owned, run_id) == "failed"
    assert no_effect(owned.connection, tmp_path)


# --- cancellation against publication and settlement ----------------------------------


def cancellable(
    owned: m1.Owned, tmp_path: Path
) -> tuple[app.ApplicationDispatcher, str, SummaryRuntimeWorker]:
    """A completed source, a queued summary Run and the enabled worker."""
    served = dispatcher(owned)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-cancel-source")
    complete_both(owned, source)
    run_id = summary_run(owned, served, "idem-cancel-summary")
    return served, run_id, summary_worker(owned, tmp_path)


def after(
    monkeypatch: pytest.MonkeyPatch, target: Any, name: str, then: Any
) -> None:
    """Run `then` once `target.name` has returned."""
    real = getattr(target, name)

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        then()
        return result

    monkeypatch.setattr(target, name, wrapped)


def before(
    monkeypatch: pytest.MonkeyPatch, target: Any, name: str, first: Any
) -> None:
    """Run `first`, then the real `target.name`."""
    real = getattr(target, name)

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        first()
        return real(*args, **kwargs)

    monkeypatch.setattr(target, name, wrapped)


def settlements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every settlement the scheduler is asked for, by name."""
    asked: list[str] = []
    for name in ("complete", "fail"):
        before(monkeypatch, RuntimeScheduler, name, lambda name=name: asked.append(name))
    return asked


SLOT_RELEASES = "omnivia_workspace_execution_slot_releases.run_id"


def without_slot_release(rows: dict[str, list[tuple[Any, ...]]]) -> dict[str, Any]:
    """A Run's rows less its shared-slot release, which a settled cancel now earns."""
    return {key: value for key, value in rows.items() if key != SLOT_RELEASES}


def slot_release_reason(owned: m1.Owned, run_id: str) -> str | None:
    row = owned.connection.execute(
        "SELECT release_reason FROM omnivia_workspace_execution_slot_releases "
        "WHERE workspace_id = ? AND run_id = ?",
        (WS, run_id),
    ).fetchone()
    return None if row is None else str(row[0])


def interrupt(
    monkeypatch: pytest.MonkeyPatch,
    worker: SummaryRuntimeWorker,
    moment: str,
    stop: Any,
) -> SummaryRuntimeWorker:
    """Arrange for `stop` to happen at one moment of the worker's pass."""

    def summariser(produce: str | None) -> Any:
        def run(window: Any, rows: Any, *, initiating_user_id: str) -> str:
            stop()
            if produce is None:
                raise RuntimeError("summariser failed")
            return produce

        return run

    if moment == "before_registration":
        return replace(worker, summariser=summariser("# qualified summary\n"))
    if moment == "empty_result":
        return replace(worker, summariser=summariser(""))
    if moment == "failed_summariser":
        return replace(worker, summariser=summariser(None))
    if moment == "after_declaration":
        after(monkeypatch, summary_writer, "_artifact_id", stop)
    else:
        assert moment == "after_publication"
        after(monkeypatch, driver, "write_activity_summary_artifact", stop)
    return worker


@pytest.mark.parametrize(
    ("moment", "revisions", "state"),
    [
        ("before_registration", 0, None),
        ("empty_result", 0, None),
        ("failed_summariser", 0, None),
        ("after_declaration", 1, "cancelled"),
        ("after_publication", 1, "ready"),
    ],
)
def test_the_worker_reports_a_settled_cancellation_without_settling_again(
    owned: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
    revisions: int,
    state: str | None,
) -> None:
    served, run_id, worker = cancellable(owned, tmp_path)
    cancelled: dict[str, list[tuple[Any, ...]]] = {}

    def cancel() -> None:
        answer = app.result(app.cancel(served, run_id))
        assert answer["disposition"] == "cancellation_accepted"
        cancelled.update(run_rows(owned, run_id))

    asked = settlements(monkeypatch)
    worker = interrupt(monkeypatch, worker, moment, cancel)

    assert worker.run_once(owned.connection, owned.identity) == "cancelled"

    assert asked == []
    assert cancelled and without_slot_release(run_rows(owned, run_id)) == (
        without_slot_release(cancelled)
    )
    # The cancelled Run is terminal and its one execution proved its exit.
    assert cancelled[SLOT_RELEASES] == []
    assert slot_release_reason(owned, run_id) == "local_execution_settled"
    assert live.run_status(owned, run_id) == "cancelled"
    assert app.count(owned, "chat_artifact_references") == revisions
    assert artifact_rows(owned) == (1 if state == "ready" else 0)
    if state is not None:
        assert reference_state(owned) == state
    if state is None:
        assert not (tmp_path / "blobs").exists()
    assert worker.run_once(owned.connection, owned.identity) == "idle"


@pytest.mark.parametrize(
    ("settlement", "moment"),
    [("complete", None), ("fail", "failed_summariser")],
)
def test_a_cancellation_landing_as_the_worker_settles_is_still_cancelled(
    owned: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settlement: str,
    moment: str | None,
) -> None:
    """After the worker's own question and before the scheduler's fence: it refuses."""
    served, run_id, worker = cancellable(owned, tmp_path)
    cancelled: dict[str, list[tuple[Any, ...]]] = {}

    def cancel() -> None:
        app.result(app.cancel(served, run_id))
        cancelled.update(run_rows(owned, run_id))

    if moment is not None:
        worker = interrupt(monkeypatch, worker, moment, lambda: None)
    before(monkeypatch, RuntimeScheduler, settlement, cancel)

    assert worker.run_once(owned.connection, owned.identity) == "cancelled"
    assert cancelled and without_slot_release(run_rows(owned, run_id)) == (
        without_slot_release(cancelled)
    )
    assert slot_release_reason(owned, run_id) == "local_execution_settled"
    assert live.run_status(owned, run_id) == "cancelled"


def record_unsettled_stop(owned: m1.Owned, run_id: str) -> dict[str, list[tuple[Any, ...]]]:
    """Record a stop that settles nothing, and return the Run's rows as it left them."""
    (audit_ref,) = owned.connection.execute(
        "SELECT audit_ref FROM omnivia_application_audit_events "
        "WHERE workspace_id = ? ORDER BY audit_ref LIMIT 1",
        (WS,),
    ).fetchone()
    with runtime_stop_writer(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
    ) as writer:
        writer.record_stop_intent(
            RunStopRequest(
                stop_request_id="stop-b2-unsettled",
                run_id=run_id,
                requested_at_us=live.WALL_US,
                requested_by="core-operator",
                reason="operator.cancelled",
                audit_ref=audit_ref,
            )
        )
    return run_rows(owned, run_id)


@pytest.mark.parametrize(
    "moment",
    [
        "before_registration",
        "empty_result",
        "failed_summariser",
        "after_declaration",
        "after_publication",
    ],
)
def test_the_worker_settles_nothing_over_an_unsettled_stop(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    _, run_id, worker = cancellable(owned, tmp_path)
    stopped: dict[str, list[tuple[Any, ...]]] = {}

    def stop_intent() -> None:
        stopped.update(record_unsettled_stop(owned, run_id))

    asked = settlements(monkeypatch)
    worker = interrupt(monkeypatch, worker, moment, stop_intent)

    with pytest.raises(RuntimeStopRequested):
        worker.run_once(owned.connection, owned.identity)

    assert asked == []
    assert stopped and run_rows(owned, run_id) == stopped
    assert live.run_status(owned, run_id) == "running"
    assert artifact_rows(owned) == (1 if moment == "after_publication" else 0)
    assert (
        read_unsettled_stop_request(owned.connection, workspace_id=WS, run_id=run_id)
        is not None
    )


@pytest.mark.parametrize(
    ("settlement", "moment"),
    [("complete", None), ("fail", "failed_summariser")],
)
def test_an_unsettled_stop_landing_as_the_worker_settles_is_refused(
    owned: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settlement: str,
    moment: str | None,
) -> None:
    """After the worker's own question and before the scheduler's fence: it refuses."""
    _, run_id, worker = cancellable(owned, tmp_path)
    stopped: dict[str, list[tuple[Any, ...]]] = {}

    if moment is not None:
        worker = interrupt(monkeypatch, worker, moment, lambda: None)
    asked = settlements(monkeypatch)
    before(
        monkeypatch,
        RuntimeScheduler,
        settlement,
        lambda: stopped.update(record_unsettled_stop(owned, run_id)),
    )

    with pytest.raises(RuntimeStopRequested):
        worker.run_once(owned.connection, owned.identity)

    # The worker's question had passed: the scheduler was asked, and it is what refused.
    assert asked == [settlement]
    assert stopped and run_rows(owned, run_id) == stopped
    assert live.run_status(owned, run_id) == "running"
    assert (
        read_unsettled_stop_request(owned.connection, workspace_id=WS, run_id=run_id)
        is not None
    )


@pytest.mark.parametrize("cancel_too", [False, True], ids=["live", "cancelled"])
@pytest.mark.parametrize(
    "mismatch",
    [
        {"runtime_attempt_id": "sha256:" + "0" * 64},
        {"runtime_attempt_number": 2},
        {"job_id": "job-another"},
        {"fencing_generation": 999},
    ],
    ids=["attempt_id", "attempt_number", "job", "generation"],
)
def test_a_claim_that_does_not_match_stays_an_error(
    owned: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mismatch: dict[str, Any],
    cancel_too: bool,
) -> None:
    served, run_id, worker = cancellable(owned, tmp_path)
    real = RuntimeScheduler.claim_next

    def claim_next(self: RuntimeScheduler) -> RuntimeClaim:
        claim = real(self)
        assert claim is not None
        return replace(claim, **mismatch)

    monkeypatch.setattr(RuntimeScheduler, "claim_next", claim_next)
    if cancel_too:
        worker = interrupt(
            monkeypatch,
            worker,
            "before_registration",
            lambda: app.result(app.cancel(served, run_id)),
        )
    with pytest.raises(RuntimeSchedulingError):
        worker.run_once(owned.connection, owned.identity)
    assert live.run_status(owned, run_id) != "succeeded"


@pytest.mark.parametrize("cancel_too", [False, True], ids=["live", "cancelled"])
def test_a_lost_fence_is_never_reported_as_an_outcome(
    owned: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cancel_too: bool,
) -> None:
    served, run_id, worker = cancellable(owned, tmp_path)
    superseded: dict[str, list[tuple[Any, ...]]] = {}

    def supersede() -> None:
        if cancel_too:
            app.result(app.cancel(served, run_id))
        acquire_lease(
            owned.connection,
            m1.make_identity("svc-b2-successor", pid=4343),
            clock=FakeClock(),
            workspace_id=WS,
            holds_storage_lock=True,
            lock_mechanism="flock",
        )
        superseded.update(run_rows(owned, run_id))

    worker = interrupt(monkeypatch, worker, "before_registration", supersede)
    with pytest.raises(StaleGeneration):
        worker.run_once(owned.connection, owned.identity)
    assert superseded and run_rows(owned, run_id) == superseded
    assert artifact_rows(owned) == 0


def test_a_run_admitted_after_the_worker_was_built_is_dated_at_its_own_dispatch(
    owned: m1.Owned, tmp_path: Path
) -> None:
    clock = FakeClock(wall=app.WALL)
    served = dispatcher(owned, clock=clock)
    source = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-dated-source")
    complete_both(owned, source)
    first = summary_run(owned, served, "idem-dated-first")
    worker = summary_worker(owned, tmp_path, clock=clock)
    assert worker.run_once(owned.connection, owned.identity) == "succeeded"

    # A week later: a new source inside the second occurrence's window.
    clock.set_wall_time(app.WALL + timedelta(days=7))
    later = start(served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, "idem-dated-later")
    complete_both(owned, later, clock=clock)
    second = summary_run(
        owned, served, "idem-dated-second", slot_us=SECOND_SLOT_US, blobs_root=tmp_path / "blobs"
    )
    assert worker.run_once(owned.connection, owned.identity) == "succeeded"

    assert live.run_status(owned, second) == "succeeded"
    second_reference = composition.scheduled_slot_for(WS, SECOND_SLOT_US).occurrence_id
    assert [
        tuple(row)
        for row in owned.connection.execute(
            "SELECT run_id, reference_id, revision, declared_at_us, completed_at_us "
            "FROM chat_artifact_references ORDER BY declared_at_us"
        )
    ] == [
        (first, REFERENCE, 1, live.WALL_US, live.WALL_US),
        (second, second_reference, 1, live.WALL_US + WEEK_US, live.WALL_US + WEEK_US),
    ]


def test_the_worker_is_disabled_unless_asked(owned: m1.Owned, tmp_path: Path) -> None:
    _, run_id, worker = cancellable(owned, tmp_path)
    untouched = run_rows(owned, run_id)
    built = SummaryRuntimeWorker(
        scheduler=worker.scheduler,
        registry=worker.registry,
        blobs_root=worker.blobs_root,
        summariser=worker.summariser,
        initiating_user_id=VIEWER,
        reference_id=REFERENCE,
        title=None,
    )
    assert built.run_once(owned.connection, owned.identity) == "disabled"
    assert run_rows(owned, run_id) == untouched


def test_an_adopted_release_needs_a_well_formed_release_id() -> None:
    plan_hash = plan.workspace_summary_plan().content_hash
    identity = app_release.identity_of(app_release.publish())

    def adopted(release_id: object) -> bool:
        material = bound(
            releaseRef={"releaseId": release_id, "manifestIdentity": identity}
        ).material
        return is_adopted_summary_release(plan_hash=plan_hash, binding=material)

    assert adopted("release-c11-1")
    for invalid in ("", "-leading", "has space", "a" * 129, "release\n", None, 7):
        assert not adopted(invalid), invalid


def test_a_binding_edited_after_adoption_stops_the_producer(
    owned: m1.Owned, tmp_path: Path
) -> None:
    served = dispatcher(owned)
    run_id = summary_run(owned, served, "idem-mutated-summary")
    claim = summary_runtime_scheduler(live.scheduler(owned)).claim_next()
    assert claim is not None and claim.run_id == run_id
    connection = ip06.corrupt(
        owned,
        f"UPDATE {app.BINDINGS} SET binding_json = replace(binding_json, ?, ?)",
        plan.workspace_summary_policy_digest(),
        "sha256:" + "a" * 64,
    )
    try:
        with pytest.raises(StorageError, match="does not match its recorded digest"):
            dispatch(connection, owned, claim, tmp_path)
        assert no_effect(connection, tmp_path)
    finally:
        connection.close()


def test_b2_harness_evidence_shape() -> None:
    """The plan/step the harness seals names the owner-selected producer."""
    assert plan.workspace_summary_definition().workflow_id == "workspace.activity.summary"
    assert plan.WORKSPACE_SUMMARY_STEP_KIND == "workflow.deterministic"
    assert plan.workspace_summary_plan().steps[0].component_id == (
        plan.WORKSPACE_SUMMARY_COMPONENT_ID
    )


# --- retry and recovery against the step's own durable facts --------------------------


class Crash(BaseException):
    """A process dying mid-step: not an `Exception`, so no worker settles it."""


def forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("a reconciled or refused retry reads no source and summarises nothing")


def redispatch(
    owned: m1.Owned, claim: RuntimeClaim, tmp_path: Path, **overrides: Any
) -> driver.SummaryProducerOutcome:
    named: dict[str, Any] = {
        "blobs_root": tmp_path / "blobs",
        "summariser": lambda window, rows, initiating_user_id: "# weekly summary\n",
        "initiating_user_id": VIEWER,
        "reference_id": REFERENCE,
        "title": "Weekly activity summary",
        "declared_at_us": claim.claimed_at_us + 10_000,
        **overrides,
    }
    return driver.dispatch_summary_claim(
        owned.connection, owned.identity, claim=claim, **named
    )


def claimed(
    owned: m1.Owned, tmp_path: Path
) -> tuple[app.ApplicationDispatcher, str, RuntimeScheduler, RuntimeClaim]:
    served, run_id, _ = cancellable(owned, tmp_path)
    scheduler = summary_runtime_scheduler(live.scheduler(owned))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == run_id
    return served, run_id, scheduler, claim


def crash_after_declaration(monkeypatch: pytest.MonkeyPatch, error: type[BaseException]) -> None:
    def crash(*args: Any, **kwargs: Any) -> str:
        raise error("interrupted after the declaration")

    monkeypatch.setattr(summary_writer, "_artifact_id", crash)


def no_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(driver.windows, "read_window_rows", forbidden)


@pytest.mark.parametrize("since", ["nothing", "settled_cancel", "unsettled_stop"])
def test_a_lost_response_is_answered_from_the_ready_receipt(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, since: str
) -> None:
    served, run_id, _, claim = claimed(owned, tmp_path)
    first = redispatch(owned, claim, tmp_path)
    assert first.status == driver.OUTCOME_SUCCEEDED and first.completed_run_ids
    if since == "settled_cancel":
        assert app.result(app.cancel(served, run_id))["disposition"] == "cancellation_accepted"
    elif since == "unsettled_stop":
        record_unsettled_stop(owned, run_id)
    no_sources(monkeypatch)
    before = owned.connection.total_changes
    again = redispatch(owned, claim, tmp_path, summariser=forbidden)
    # The same committed facts; the source runs were not recorded, so they are unknown.
    assert again == replace(first, completed_run_ids=None)
    assert owned.connection.total_changes == before
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (1, 1)


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ("unauthorised", "unauthorised"),
        ("another_title", "revision_conflict"),
        ("missing_bytes", "missing_object"),
        ("tampered_bytes", "missing_object"),
    ],
)
def test_a_ready_replay_that_cannot_be_proved_is_refused_before_any_source(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
    refusal: str,
) -> None:
    _, _, _, claim = claimed(owned, tmp_path)
    assert redispatch(owned, claim, tmp_path).status == driver.OUTCOME_SUCCEEDED
    blob = next((tmp_path / "blobs" / "sha256").iterdir())
    overrides: dict[str, Any] = {"summariser": forbidden}
    if change == "unauthorised":
        overrides["initiating_user_id"] = "not-the-owner"
    elif change == "another_title":
        overrides["title"] = "Another title"
    elif change == "missing_bytes":
        blob.unlink()
    else:
        blob.chmod(0o600)
        blob.write_bytes(b"# weekly SUMMARY\n"[: blob.stat().st_size])
    no_sources(monkeypatch)
    before = owned.connection.total_changes
    with pytest.raises(
        (summary_writer.SummaryArtifactRefused, art.ArtifactReferenceRefused),
        match=f"^{refusal}$",
    ):
        redispatch(owned, claim, tmp_path, **overrides)
    assert owned.connection.total_changes == before
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (1, 1)


@pytest.mark.parametrize("declared", [False, True], ids=["first_attempt", "after_declaration"])
@pytest.mark.parametrize("stop", ["settled_cancel", "unsettled_stop"])
def test_a_stop_before_the_retry_reads_no_source_and_summarises_nothing(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str,
    declared: bool,
) -> None:
    served, run_id, _, claim = claimed(owned, tmp_path)
    if declared:
        with monkeypatch.context() as patch:
            crash_after_declaration(patch, RuntimeError)
            with pytest.raises(RuntimeError, match="interrupted after the declaration"):
                redispatch(owned, claim, tmp_path)
    if stop == "settled_cancel":
        app.result(app.cancel(served, run_id))
    else:
        record_unsettled_stop(owned, run_id)
    no_sources(monkeypatch)
    # Core leaves the stored revision `generating` either way; the claim is not live.
    with pytest.raises(summary_writer.SummaryArtifactRefused, match="^producer_not_live$"):
        redispatch(owned, claim, tmp_path, summariser=forbidden)
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (
        int(declared), 0
    )
    assert (tmp_path / "blobs").exists() is declared


def test_a_legacy_partial_write_is_finished_from_custody(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, scheduler, claim = claimed(owned, tmp_path)
    with monkeypatch.context() as patch:
        crash_after_declaration(patch, RuntimeError)
        with pytest.raises(RuntimeError):
            redispatch(owned, claim, tmp_path)
    # The 0019 row the pre-repair writer could commit apart from `ready`.
    content = b"# weekly summary\n"
    artifact_id = summary_writer._artifact_id(WS, REFERENCE, 1)
    with runtime_writer(
        owned.connection, owned.identity, workspace_id=WS, fencing_generation=owned.generation
    ) as writer:
        summary_writer._append_artifact_row(
            writer,
            artifact_id=artifact_id,
            run_id=run_id,
            run_step_id=claim.run_step_id,
            content_digest=summary_writer._digest(content),
            content_length_bytes=len(content),
            produced_at_us=claim.claimed_at_us + 10_000,
        )
    no_sources(monkeypatch)
    outcome = redispatch(owned, claim, tmp_path, summariser=forbidden)
    assert (outcome.status, outcome.revision, outcome.artifact_id) == (
        driver.OUTCOME_SUCCEEDED, 1, artifact_id,
    )
    assert outcome.completed_run_ids is None
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (1, 1)
    assert reference_state(owned) == "ready"
    assert scheduler.complete(claim, result_kind="runtime_completion", result={}) is None


def test_another_occurrences_run_never_writes_this_reference(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Occurrence binding replaces the old two-runs-one-reference stale case: a later
    occurrence's Run naming this reference is refused before any source, and this Run's
    late retry is still answered from its own ready receipt."""
    served, _, scheduler, first = claimed(owned, tmp_path)
    assert redispatch(owned, first, tmp_path).revision == 1
    summary_run(
        owned,
        served,
        "idem-late-second-summary",
        slot_us=SECOND_SLOT_US,
        blobs_root=tmp_path / "blobs",
    )
    second = scheduler.claim_next()
    assert second is not None and second.run_id != first.run_id
    no_sources(monkeypatch)
    before = owned.connection.total_changes
    with pytest.raises(driver.SummaryProducerRefused, match="^reference_mismatch$"):
        redispatch(owned, second, tmp_path, summariser=forbidden)
    assert owned.connection.total_changes == before
    again = redispatch(owned, first, tmp_path, summariser=forbidden)
    assert (again.status, again.revision, again.completed_run_ids) == (
        driver.OUTCOME_SUCCEEDED, 1, None
    )
    assert app.count(owned, "chat_artifact_references") == 1
    assert art.read_artifact_reference(
        owned.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    ).revision == 1


def test_the_scheduler_retry_resumes_the_same_revision_and_the_old_attempt_is_refused(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, scheduler, first = claimed(owned, tmp_path)
    with monkeypatch.context() as patch:
        crash_after_declaration(patch, RuntimeError)
        with pytest.raises(RuntimeError):
            redispatch(owned, first, tmp_path)
    retried = scheduler.fail(first, failure=live.RETRYABLE)
    assert retried is not None
    assert (retried.run_step_id, retried.runtime_attempt_number) == (first.run_step_id, 2)
    with monkeypatch.context() as patch:
        no_sources(patch)
        with pytest.raises(driver.SummaryProducerRefused, match="^invalid_claim$"):
            redispatch(owned, first, tmp_path, summariser=forbidden)
    outcome = redispatch(owned, retried, tmp_path)
    assert (outcome.status, outcome.revision) == (driver.OUTCOME_SUCCEEDED, 1)
    assert outcome.completed_run_ids
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (1, 1)
    assert scheduler.complete(retried, result_kind="runtime_completion", result={}) is None
    assert live.run_status(owned, run_id) == "succeeded"


def test_a_worker_that_died_after_the_declaration_is_retried_by_its_successor(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, run_id, worker = cancellable(owned, tmp_path)
    with monkeypatch.context() as patch:
        crash_after_declaration(patch, Crash)
        with pytest.raises(Crash):
            worker.run_once(owned.connection, owned.identity)
    current = art._read_current(owned.connection, workspace_id=WS, reference_id=REFERENCE)
    assert current is not None and current.lifecycle == "generating"
    successor = takeover(owned)
    recovered = live.scheduler(successor).recover_stranded()
    assert [r.requeued for r in recovered] == [True]
    after_crash = replace(summary_worker(successor, tmp_path), scheduler=live.scheduler(successor))
    assert after_crash.run_once(successor.connection, successor.identity) == "succeeded"
    assert live.run_status(owned, run_id) == "succeeded"
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (1, 1)
    assert reference_state(owned) == "ready"


def takeover(holder: m1.Owned) -> m1.Owned:
    """A successor service instance taking the workspace's lease and guard."""
    identity = m1.make_identity("svc-b2-retry-successor", pid=5151)
    clock = FakeClock(wall=live.WALL)
    lease = acquire_lease(
        holder.connection,
        identity,
        clock=clock,
        workspace_id=WS,
        holds_storage_lock=True,
        lock_mechanism="flock",
        predecessor=holder.identity.service_instance_id,
    )
    m1.open_guard(
        holder.connection,
        identity,
        clock=clock,
        workspace_id=WS,
        fencing_generation=lease.fencing_generation,
    )
    return m1.Owned(
        connection=holder.connection,
        identity=identity,
        generation=lease.fencing_generation,
        path=holder.path,
    )


@pytest.mark.parametrize("ready", [False, True], ids=["generating", "ready"])
def test_a_retry_naming_another_reference_is_refused_before_any_source(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    _, _, _, claim = claimed(owned, tmp_path)
    if ready:
        assert redispatch(owned, claim, tmp_path).status == driver.OUTCOME_SUCCEEDED
    else:
        with monkeypatch.context() as patch:
            crash_after_declaration(patch, RuntimeError)
            with pytest.raises(RuntimeError):
                redispatch(owned, claim, tmp_path)
    no_sources(monkeypatch)
    before = owned.connection.total_changes
    # The Run's own occurrence names its reference, so the binding refuses first.
    with pytest.raises(driver.SummaryProducerRefused, match="^reference_mismatch$"):
        redispatch(
            owned, claim, tmp_path, summariser=forbidden, reference_id="artifact-ref-other"
        )
    assert owned.connection.total_changes == before
    assert (app.count(owned, "chat_artifact_references"), artifact_rows(owned)) == (
        1, int(ready)
    )
