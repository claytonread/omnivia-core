"""B2 D2: the Run projection's route -- order, viewer scope and the three states.

The projection's SHAPE is tested in `test_chat_turn_run_projection.py`. This file tests the
part that only a real database can answer: which Runs a snapshot route publishes, in what
order, and whether `covered`, `empty` and `unavailable` are measured from the job's own
attempt rows rather than assumed from an empty list.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service import chat_snapshot
from omnivia_core_runtime.service.chat_turn_run_admission import (
    admit_chat_turn_run,
    link_attempt_to_run,
)
from omnivia_core_runtime.service.chat_turn_run_projection import (
    MAX_ITEMS,
    project_job_run,
    project_run_attempts,
)
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.storage import chat as chat_storage
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.workflow_runs import workflow_writer

WS = manifest.WORKSPACE_ID
OTHER_WS = "ws-run-projection-other"
CONV = manifest.CONVERSATION_ID
MSG = manifest.TRIGGER_MESSAGE_ID
JOB = manifest.JOB_ID
ATTEMPT = manifest.ATTEMPT_ID


@pytest.fixture
def admitted(tmp_path: Path) -> Iterator[manifest.m1.Owned]:
    """A real migrated workspace with one admitted Run for the seeded generation job."""
    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation,
    ):
        holder.connection.execute(
            "INSERT INTO omnivia_application_audit_events "
            "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
            "correlation_id, trace_id, granted_authority_json, outcome_class, "
            "error_code, recorded_at_us) "
            "VALUES ('audit-projection', ?, 'actor', 'chat.command', 'pilot', "
            "'audit-projection', 'audit-projection', 'audit-projection', '[]', "
            "'succeeded', NULL, ?)",
            (WS, manifest.BASE_US),
        )
    with workflow_writer(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation,
    ) as writer:
        writer.seal_plan(
            chat_turn_plan(), sealed_at_us=manifest.BASE_US, audit_ref="audit-projection"
        )
    yield holder
    holder.connection.close()


def _admit(holder: manifest.m1.Owned, *, trigger_message_id: str = MSG,
           job_id: str = JOB) -> str:
    return admit_chat_turn_run(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation, conversation_id=CONV,
        trigger_message_id=trigger_message_id, job_id=job_id,
        claim_id="claim-" + job_id, principal_id="principal-1",
        idempotency_key="idem-" + job_id, request_digest="sha256:" + "a" * 64,
        audit_ref="audit-projection", now_us=manifest.BASE_US, plan=chat_turn_plan(),
    )


def _link(holder: manifest.m1.Owned, *, run_id: str, attempt_id: str,
          turn_id: str | None, at: int = manifest.BASE_US) -> None:
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation,
    ):
        link_attempt_to_run(
            holder.connection, workspace_id=WS, run_id=run_id,
            generation_job_id=JOB, generation_attempt_id=attempt_id,
            turn_id=turn_id, linked_at_us=at,
        )


# --- the three states, measured -------------------------------------------------------


def test_a_linked_attempt_is_covered_and_names_its_turn(admitted: Any) -> None:
    run_id = _admit(admitted)
    _link(admitted, run_id=run_id, attempt_id=ATTEMPT, turn_id="turn-projection-1")
    projected = project_job_run(
        admitted.connection, workspace_id=WS, generation_job_id=JOB
    )
    assert projected is not None
    job_id, view = projected
    assert job_id == JOB
    assert (view.run_id, view.state, view.truncated) == (run_id, "covered", False)
    assert view.items == ((ATTEMPT, "turn-projection-1"),)


def test_an_attempt_the_link_does_not_cover_is_unavailable_not_empty(admitted: Any) -> None:
    """The job recorded an attempt; the Run covers nothing. That is not "no work"."""
    run_id = _admit(admitted)
    projected = project_job_run(
        admitted.connection, workspace_id=WS, generation_job_id=JOB
    )
    assert projected is not None
    _job_id, view = projected
    assert (view.run_id, view.state, view.items, view.truncated) == (
        run_id, "unavailable", (), False
    )


def test_a_run_that_has_started_nothing_is_empty(admitted: Any) -> None:
    # A Run admitted for a job with no attempt rows: admitted, and nothing has begun.
    run_id = _admit(admitted, trigger_message_id="msg-projection-idle", job_id="job-idle")
    projected = project_job_run(
        admitted.connection, workspace_id=WS, generation_job_id="job-idle"
    )
    assert projected is not None
    assert projected[1].state == "empty"
    assert projected[1].run_id == run_id
    assert projected[1].items == ()
    # The same absence read directly, with coverage known, is also `empty` -- not covered.
    assert project_run_attempts(
        admitted.connection, workspace_id=WS, run_id=run_id, history_available=True
    ).state == "empty"


def test_a_job_that_was_never_admitted_has_no_projection(admitted: Any) -> None:
    """No Run is invented for a job the admission never named."""
    assert project_job_run(
        admitted.connection, workspace_id=WS, generation_job_id="job-never-admitted"
    ) is None


def test_another_workspaces_run_is_not_this_workspaces_projection(admitted: Any) -> None:
    """Viewer scope includes the workspace: the same job id elsewhere answers nothing."""
    _admit(admitted)
    assert project_job_run(
        admitted.connection, workspace_id=OTHER_WS, generation_job_id=JOB
    ) is None


def test_attempts_past_the_bound_are_truncated_and_the_read_is_bounded(admitted: Any) -> None:
    run_id = _admit(admitted)
    with chat_storage.chat_writer(
        admitted.connection, admitted.identity, workspace_id=WS,
        fencing_generation=admitted.generation,
    ) as writer:
        for number in range(2, MAX_ITEMS + 3):
            writer.append_generation_attempt(
                generation_attempt_id=f"attempt-projection-{number:03d}",
                conversation_id=CONV,
                generation_job_id=JOB,
                attempt_number=number,
                state="running",
                schema_version=1,
                started_at_us=manifest.BASE_US + 10_000 + number,
                retry_of_attempt_id=ATTEMPT,
            )
    ids = [ATTEMPT] + [f"attempt-projection-{n:03d}" for n in range(2, MAX_ITEMS + 3)]
    for offset, attempt_id in enumerate(ids):
        _link(admitted, run_id=run_id, attempt_id=attempt_id, turn_id=None,
              at=manifest.BASE_US + offset)
    projected = project_job_run(admitted.connection, workspace_id=WS, generation_job_id=JOB)
    assert projected is not None
    view = projected[1]
    assert (view.state, len(view.items), view.truncated) == ("covered", MAX_ITEMS, True)
    # The first `MAX_ITEMS` in link order, and never the extra row read to prove there is one.
    assert view.items[0][0] == ATTEMPT
    assert view.items[-1][0] == ids[MAX_ITEMS - 1]


def test_link_order_is_a_stable_total_order(admitted: Any) -> None:
    """Same-instant links are ordered by attempt id, so two reads cannot disagree."""
    run_id = _admit(admitted)
    with chat_storage.chat_writer(
        admitted.connection, admitted.identity, workspace_id=WS,
        fencing_generation=admitted.generation,
    ) as writer:
        for number in (2, 3):
            writer.append_generation_attempt(
                generation_attempt_id=f"attempt-order-{number}",
                conversation_id=CONV, generation_job_id=JOB, attempt_number=number,
                state="running", schema_version=1,
                started_at_us=manifest.BASE_US + 10_000 + number,
                retry_of_attempt_id=ATTEMPT,
            )
    for attempt_id in ("attempt-order-3", "attempt-order-2", ATTEMPT):
        _link(admitted, run_id=run_id, attempt_id=attempt_id, turn_id=None)
    view = project_job_run(admitted.connection, workspace_id=WS, generation_job_id=JOB)[1]
    # All three links share one instant, so the attempt id decides -- and it decides the
    # same way on every read. Without that tie-break two links written in one transaction
    # could come back in either order and the projection's "stable order" would be a hope.
    assert view.items == (
        ("attempt-order-2", None),
        ("attempt-order-3", None),
        (ATTEMPT, None),
    )


# --- the route ------------------------------------------------------------------------


def _query() -> chat_snapshot._SnapshotQuery:
    return chat_snapshot._SnapshotQuery(
        workspace_id=WS, conversation_id=CONV, actor_id="actor", device_id="device"
    )


def test_the_route_publishes_one_entry_per_admitted_job_in_job_order(admitted: Any) -> None:
    """The order is `generationJobs`' own, so the two are joined by position or by id."""
    run_id = _admit(admitted)
    _link(admitted, run_id=run_id, attempt_id=ATTEMPT, turn_id="turn-route-1")
    projections, truncated = chat_snapshot._run_projections(
        admitted.connection, _query(), ["job-never-admitted", JOB]
    )
    assert truncated is False
    assert projections == [{
        "runId": run_id,
        "generationJobId": JOB,
        "state": "covered",
        "truncated": False,
        "attempts": [{"generationAttemptId": ATTEMPT, "turnId": "turn-route-1"}],
    }]


def test_the_route_names_no_turn_where_none_was_recorded(admitted: Any) -> None:
    run_id = _admit(admitted)
    _link(admitted, run_id=run_id, attempt_id=ATTEMPT, turn_id=None)
    projections, _ = chat_snapshot._run_projections(admitted.connection, _query(), [JOB])
    assert projections[0]["attempts"] == [{"generationAttemptId": ATTEMPT}]


def test_the_route_is_bounded_and_says_when_it_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnivia_core_runtime.service.chat_turn_run_projection import RunAttempts

    def fake(connection: Any, *, workspace_id: str, generation_job_id: str):
        del connection, workspace_id
        return generation_job_id, RunAttempts(
            run_id="run-" + generation_job_id,
            items=(("attempt-" + generation_job_id, None),),
            truncated=False,
            state="covered",
        )

    monkeypatch.setattr(chat_snapshot, "project_job_run", fake)
    jobs = [f"job-{number:03d}" for number in range(chat_snapshot.RUN_PROJECTION_MAX + 2)]
    projections, truncated = chat_snapshot._run_projections(None, _query(), jobs)  # type: ignore[arg-type]
    assert truncated is True
    assert len(projections) == chat_snapshot.RUN_PROJECTION_MAX
    assert [entry["generationJobId"] for entry in projections] == jobs[: chat_snapshot.RUN_PROJECTION_MAX]


def test_the_route_publishes_nothing_when_no_job_was_admitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_snapshot, "project_job_run", lambda *a, **k: None)
    projections, truncated = chat_snapshot._run_projections(
        None, _query(), ["job-a", "job-b"]  # type: ignore[arg-type]
    )
    assert (projections, truncated) == ([], False)
