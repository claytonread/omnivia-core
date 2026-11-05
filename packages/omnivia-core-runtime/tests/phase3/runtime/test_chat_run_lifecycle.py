"""D2: the Run's own lifecycle advances with the facts that move it.

Admission opened a Run's event stream at `run_admitted` and nothing advanced it, so every
chat Run's summary read `admitted` for ever -- including one whose generation had succeeded
minutes earlier. These tests drive the real executor and read the stream back.

Three facts shape the tests:

* the execution clock starts at FIRST DISPATCH, so `run_started` is written by the claim that
  opens attempt one -- not by admission, and not again by a retry;
* a `continued` attempt does not end the Run (the work goes on in its successor), so the
  terminal event belongs to the settlement that ends the Generation;
* the projection reports the summary's status and `terminal` rather than inferring a state
  from the attempt list, which is the only way to be right at the continuation boundary.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service import chat_snapshot
from omnivia_core_runtime.service.runtime_recovery import (
    CLASSIFICATION_TERMINAL_HISTORY,
    recover_runtime_startup,
)
from omnivia_core_runtime.service.runtime_scheduler import RuntimeScheduler
from omnivia_core_runtime.storage.jobs import (
    application_job_event_count,
    read_application_job_snapshot,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from test_chat_direction_continuation import Scripted, play, run, steer

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID


@pytest.fixture
def seeded(tmp_path: Path) -> Any:
    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    base.seed_conversation_and_queue(holder)
    with base.writer(holder) as writer:
        writer.append_branch_head_event(
            event_id="head-event-run-lifecycle",
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            head_version=2,
            previous_head_message_id=base.ROOT_MESSAGE_ID,
            new_head_message_id=base.TRIGGER_MESSAGE_ID,
            cause="user_message_appended",
            command_id="command-run-lifecycle",
            graph_revision=1,
            conversation_sequence=2,
            actor_id=base.ACTOR_ID,
            occurred_at_us=base.BASE_US + 20,
            schema_version=1,
        )
        writer.update_branch_head(
            branch_id=base.BRANCH_ID,
            expected_head_version=1,
            head_version=2,
            current_head_message_id=base.TRIGGER_MESSAGE_ID,
            state="open",
        )
    yield holder
    holder.connection.close()


def _run_events(holder: Any) -> list[tuple[int, str, str]]:
    return [
        (int(row[0]), str(row[1]), str(row[2]))
        for row in holder.connection.execute(
            "SELECT sequence, event_kind, run_status FROM omnivia_runtime_events "
            "ORDER BY sequence"
        )
    ]


def _summary(holder: Any) -> tuple[str, bool]:
    row = holder.connection.execute(
        "SELECT run_status, terminal_at_us IS NOT NULL FROM omnivia_runtime_run_summaries"
    ).fetchone()
    return str(row[0]), bool(row[1])


def _projections(holder: Any) -> list[dict[str, Any]]:
    projections, _ = chat_snapshot._run_projections(
        holder.connection,
        chat_snapshot._SnapshotQuery(
            workspace_id=WORKSPACE_ID,
            conversation_id=base.CONVERSATION_ID,
            actor_id="actor",
            device_id="device",
        ),
        [base.JOB_ID],
    )
    return list(projections)


def test_a_run_is_admitted_then_running_then_succeeded(seeded: Any) -> None:
    run(seeded, Scripted(play("hello")))
    assert _run_events(seeded) == [
        (0, "run_admitted", "admitted"),
        (1, "run_started", "running"),
        (2, "run_succeeded", "succeeded"),
    ]
    assert _summary(seeded) == ("succeeded", True)
    [projection] = _projections(seeded)
    assert (projection["displayState"], projection["terminal"]) == ("succeeded", True)


def test_a_continuation_keeps_the_run_running_until_the_successor_ends(seeded: Any) -> None:
    run(seeded, Scripted(play("first", before_finish=steer(seeded)), play("second")))
    # The predecessor settled `continued`; that is not the Run's end, so there is exactly
    # one terminal event and it is the successor's.
    assert [row[1] for row in _run_events(seeded)] == [
        "run_admitted",
        "run_started",
        "run_succeeded",
    ]
    assert _summary(seeded) == ("succeeded", True)
    [projection] = _projections(seeded)
    assert (projection["displayState"], projection["terminal"]) == ("succeeded", True)
    # Two attempts, one Run -- the invariant the link and the lifecycle agree on.
    assert len(projection["attempts"]) == 2


def test_a_failed_generation_ends_the_run_failed(seeded: Any) -> None:
    run(
        seeded,
        Scripted(
            play(
                "boom",
                finish={
                    "eventType": "error",
                    "errorCode": "provider-unavailable",
                    "retryable": False,
                    "statusClass": "server_error",
                    "safeMessage": "the provider was unavailable",
                },
            )
        ),
    )
    assert _run_events(seeded)[-1] == (2, "run_failed", "failed")
    assert _summary(seeded) == ("failed", True)


def test_an_attempt_that_never_ran_leaves_the_run_admitted(seeded: Any) -> None:
    """Nothing dispatched, so nothing moved the clock or the Run."""
    assert _run_events(seeded) == [(0, "run_admitted", "admitted")]
    assert _summary(seeded) == ("admitted", False)
    [projection] = _projections(seeded)
    assert (projection["displayState"], projection["terminal"]) == ("admitted", False)
    assert projection["state"] == "empty"


def test_a_completed_chat_run_reads_as_finished_history_to_startup_recovery(
    seeded: Any,
) -> None:
    """The durable job admission wrote ends with the Run, so RT-109 sees one history.

    Nothing advanced that job, so every completed chat Run stood beside a `queued` job and
    startup recovery reported each one as `contradictory_history`.
    """
    run(seeded, Scripted(play("hello")))
    assert _summary(seeded) == ("succeeded", True)
    assert seeded.connection.execute(
        "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", (base.JOB_ID,)
    ).fetchone() == ("succeeded",)

    recovery = recover_runtime_startup(
        RuntimeScheduler(
            seeded.connection,
            seeded.identity,
            WORKSPACE_ID,
            seeded.generation,
            FakeClock(wall=base.WALL),
        )
    )
    assert [(job.job_id, job.classification, job.detail) for job in recovery.jobs] == [
        (base.JOB_ID, CLASSIFICATION_TERMINAL_HISTORY, None)
    ]


@pytest.mark.parametrize("finished", [True, False])
def test_a_chat_runs_carrying_job_is_not_served_as_an_application_job(
    seeded: Any, finished: bool
) -> None:
    """`job.get`, `job.events`, `job.cancel` and `job.retry` all read this snapshot first.

    The carrying job ends with its Run (RT-109 needs that), but nothing writes it an
    application attempt or terminal observation -- the chat executor owns those -- so a
    handle from these tables reads `succeeded` with no attempt, which `job.get`'s own
    contract check refuses as an internal error. The chat job is not an application job
    of that family: it answers `not_found`, finished or not.
    """
    if finished:
        run(seeded, Scripted(play("hello")))
        assert _summary(seeded) == ("succeeded", True)
    assert seeded.connection.execute(
        "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", (base.JOB_ID,)
    ).fetchone() == ("succeeded" if finished else "queued",)
    assert read_application_job_snapshot(
        seeded.connection, workspace_id=WORKSPACE_ID, job_id=base.JOB_ID
    ) is None
    assert application_job_event_count(
        seeded.connection, workspace_id=WORKSPACE_ID, job_id=base.JOB_ID
    ) is None
