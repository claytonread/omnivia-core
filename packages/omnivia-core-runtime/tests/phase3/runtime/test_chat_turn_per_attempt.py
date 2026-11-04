"""One Turn per Attempt that runs (A4 finding 2).
The extractor found turns opened only where a provider tool call was recorded, so a
text-only generation had no turn at all and turn-level measurement covered a subset of the
generations it claimed to measure. A turn is the assistant turn an attempt produces, so it
is opened when the attempt runs -- before the stream -- and the tool-call path later finds
that same turn by its attempt rather than creating it.

What that fixes, and what it does not:

- every started generation now has exactly one turn, including text-only ones;
- the turn's window starts at the attempt's own start, which is when the turn began;
- a claimed attempt that never reached a provider has no turn, because it produced no
  assistant turn -- the row is not manufactured to make a count look complete.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.chat_generation_executor import (
    ChatGenerationExecutor,
    GenerationExecutorConfig,
)
from omnivia_core_runtime.service.chat_turn_run_admission import (
    admit_chat_turn_run,
    links_for_run,
)
from omnivia_core_runtime.service.chat_turn_run_projection import project_job_run
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.workflow_runs import workflow_writer
from test_chat_direction_continuation import Scripted, play, run, steer

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: m1.Owned) -> m1.Owned:
    """The graph one Generation runs over, its queued submission, and the head at the trigger."""
    base.seed_conversation_and_queue(owned)
    with base.writer(owned) as writer:
        writer.append_branch_head_event(
            event_id="head-event-turn-per-attempt",
            conversation_id=base.CONVERSATION_ID,
            branch_id=base.BRANCH_ID,
            head_version=2,
            previous_head_message_id=base.ROOT_MESSAGE_ID,
            new_head_message_id=base.TRIGGER_MESSAGE_ID,
            cause="user_message_appended",
            command_id="command-turn-per-attempt",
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
    return owned


def turns(holder: m1.Owned) -> tuple[chat.ChatTurn, ...]:
    return chat.read_chat_turns_for_conversation(
        holder.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=base.CONVERSATION_ID,
    )


def attempts(holder: m1.Owned) -> tuple[chat.GenerationAttempt, ...]:
    return chat.read_generation_attempts(
        holder.connection, workspace_id=WORKSPACE_ID, generation_job_id=base.JOB_ID
    )


def test_a_text_only_generation_opens_one_turn_with_no_steps(
    seeded: m1.Owned,
) -> None:
    """The case that motivated this: a generation with no tool call still has a turn."""
    run(seeded, Scripted(play("hello")))

    settled = turns(seeded)
    assert len(settled) == 1
    turn = settled[0]
    assert turn.generation_attempt_id == attempts(seeded)[0].generation_attempt_id
    assert (turn.state, turn.finished_at_us is not None) == ("succeeded", True)
    assert base.m1.count(seeded.connection, "omnivia_chat_turn_steps") == 0
    # The window starts when the ATTEMPT started, not when the row was written.
    assert turn.created_at_us == attempts(seeded)[0].started_at_us


def test_a_continuation_opens_a_turn_per_attempt_and_both_belong_to_the_job(
    seeded: m1.Owned,
) -> None:
    """A continuation runs as a second attempt, so it has its own turn -- not a second
    opinion about the first."""
    run(
        seeded,
        Scripted(play("first", before_finish=steer(seeded)), play("second")),
    )

    staged_attempts = attempts(seeded)
    assert len(staged_attempts) == 2
    opened = turns(seeded)
    assert len(opened) == 2
    assert {turn.generation_attempt_id for turn in opened} == {
        attempt.generation_attempt_id for attempt in staged_attempts
    }
    assert {turn.generation_job_id for turn in opened} == {base.JOB_ID}
    # The predecessor ENDED at the boundary that continued its work, and the successor
    # settled at its own end. Before migration 0084 the predecessor stayed `running` for
    # ever: a vocabulary that could not say "this attempt finished and the generation went
    # on". `continued` is that word, and it is not `succeeded` -- the Run is still going.
    prior = next(
        turn
        for turn in opened
        if turn.generation_attempt_id != staged_attempts[1].generation_attempt_id
    )
    successor = next(
        turn
        for turn in opened
        if turn.generation_attempt_id == staged_attempts[1].generation_attempt_id
    )
    assert (successor.state, successor.finished_at_us is not None) == (
        "succeeded",
        True,
    )
    assert (prior.state, prior.finished_at_us is not None) == ("continued", True)
    prior_attempt = next(
        attempt
        for attempt in staged_attempts
        if attempt.generation_attempt_id == prior.generation_attempt_id
    )
    assert (prior_attempt.state, prior_attempt.ended_at_us is not None) == (
        "continued",
        True,
    )
    # The successor's turn was NOT opened early: each opens at its own attempt's start.
    assert successor.created_at_us >= prior_attempt.ended_at_us


def test_an_attempt_that_never_reached_a_provider_opens_no_turn(
    seeded: m1.Owned,
) -> None:
    """No request was sent, so no assistant turn exists; a turn is not manufactured for it."""
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=base.WALL),
        invoke=Scripted(play("never sent")),
        config=GenerationExecutorConfig(
            connection_id="",
            model_id="",
            policy_ref="policy-manifest-1",
            classification_ref="classification-manifest-1",
            residency_ref="residency-manifest-1",
            service_actor_id="actor-core-chat",
        ),
    )
    executor.execute_submission(
        queued_submission_id=base.QUEUE_ID,
        generation_job_id=base.JOB_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
    )

    assert turns(seeded) == ()
    assert base.m1.count(seeded.connection, "omnivia_chat_turn_steps") == 0
    # The lifecycle is still real: claimed, attempted, terminal.
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=base.JOB_ID
    )
    assert status is not None and status.state == "retryable", (
        "provider-unavailable retries"
    )


# --- B2 D2: the continuation boundary links both attempts to the ONE Run -----------------


@pytest.fixture
def admitted(seeded: m1.Owned) -> m1.Owned:
    """The same generation, with one Run admitted for its job before anything runs."""
    with fenced_transaction(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
    ):
        seeded.connection.execute(
            "INSERT INTO omnivia_application_audit_events "
            "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
            "correlation_id, trace_id, granted_authority_json, outcome_class, "
            "error_code, recorded_at_us) "
            "VALUES ('audit-turn-link', ?, 'actor', 'chat.command', 'pilot', "
            "'audit-turn-link', 'audit-turn-link', 'audit-turn-link', '[]', "
            "'succeeded', NULL, ?)",
            (WORKSPACE_ID, base.BASE_US),
        )
    with workflow_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
    ) as writer:
        writer.seal_plan(
            chat_turn_plan(), sealed_at_us=base.BASE_US, audit_ref="audit-turn-link"
        )
    admit_chat_turn_run(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation, conversation_id=base.CONVERSATION_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID, job_id=base.JOB_ID,
        claim_id="claim-turn-link", principal_id="principal-1",
        idempotency_key="idem-turn-link", request_digest="sha256:" + "a" * 64,
        audit_ref="audit-turn-link", now_us=base.BASE_US, plan=chat_turn_plan(),
    )
    return seeded


def _run_id(holder: m1.Owned) -> str:
    rows = holder.connection.execute("SELECT run_id FROM omnivia_runtime_runs").fetchall()
    assert len(rows) == 1
    return str(rows[0][0])


def test_the_continuation_boundary_links_every_attempt_of_the_chain_to_one_run(
    admitted: m1.Owned,
) -> None:
    """The invariant, through the real executor rather than through the link writer's shape.

    A continuation stages a successor attempt and settles the predecessor as `continued` at
    that boundary. Both must end up on the SAME Run -- the predecessor written at settlement
    with the turn the boundary just closed, the successor when its own turn opened -- or the
    projection would show an execution that changes identity mid-flight.
    """
    run_id = _run_id(admitted)
    run(
        admitted,
        Scripted(play("first", before_finish=steer(admitted)), play("second")),
    )

    chain = links_for_run(admitted.connection, workspace_id=WORKSPACE_ID, run_id=run_id)
    staged = attempts(admitted)
    assert len(staged) == 2
    assert {attempt_id for attempt_id, _turn_id in chain} == {
        attempt.generation_attempt_id for attempt in staged
    }
    # Every link names the turn that attempt opened -- the predecessor's own turn, not the
    # successor's, which is what tells a reader which attempt a turn ran under.
    opened = {turn.generation_attempt_id: turn.turn_id for turn in turns(admitted)}
    assert dict(chain) == opened
    # And the read side agrees: one covered Run over the whole chain.
    projected = project_job_run(
        admitted.connection, workspace_id=WORKSPACE_ID, generation_job_id=base.JOB_ID
    )
    assert projected is not None
    _job_id, view = projected
    assert (view.run_id, view.state, view.truncated) == (run_id, "covered", False)
    assert {attempt_id for attempt_id, _turn_id in view.items} == set(opened)


def test_a_running_attempt_is_linked_while_it_is_still_running(
    admitted: m1.Owned,
) -> None:
    """The link is not a post-mortem: work in flight is visible to the projection.

    Observed from inside the provider stream, before its terminal event, so what is read is
    the state of a RUNNING attempt. Without this, a Run could only ever report attempts that
    had already ended, and "this execution is running" would have nothing to show.
    """
    during: list[list[tuple[Any, ...]]] = []

    def observe() -> None:
        during.append(
            admitted.connection.execute(
                "SELECT generation_attempt_id, turn_id FROM omnivia_chat_turn_run_links"
            ).fetchall()
        )

    run(admitted, Scripted(play("hello", before_finish=observe)))

    assert len(during) == 1
    (attempt_id, turn_id), = during[0]
    assert attempt_id == attempts(admitted)[0].generation_attempt_id
    assert turn_id == turns(admitted)[0].turn_id
