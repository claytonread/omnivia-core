"""R151.D3: a path's queue pauses after a failed, policy-denied, stopped or uncertain answer.

The pause survives a restart, only `ResumeQueue` lifts it, and Retry neither resumes nor
drains. A queued row is dispatched only by a `SubmitMessage` drain naming it, so a paused
path refuses drains; a plain send, Retry and Stop are untouched. Answers are produced by the
real executor against a scripted provider, so each pause is set by production code.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_offline_queue as gb05
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.application import build_chat_application_dispatcher
from omnivia_core_runtime.service.chat_generation import claim_queued_generation
from omnivia_core_runtime.service.chat_generation_executor import ChatGenerationExecutor
from omnivia_core_runtime.service.chat_snapshot import _timestamp as wire_time
from omnivia_core_runtime.service.runner import ServiceRunner, ServiceSettings
from omnivia_core_runtime.service.versions import SERVER_VERSION
from omnivia_core_runtime.service.workspace_init import initialise_workspace
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from test_chat_offline_queue import owned, seeded
from test_chat_submit_message_resolver import (
    BASE_US,
    BRANCH_ID,
    CHAT_TABLES,
    CONVERSATION_ID,
    GRAPH_REVISION,
    INSTALLATION_ID,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    SEEDED_SEQUENCE,
    WALL,
    WORKSPACE_ID,
    _counts,
    _dispatcher,
    _executor_config,
    _fallback,
    _request,
    _retry_generation_command,
    _snapshot_schema_errors,
    _stop_generation_command,
    _stream,
    _submit_command,
    _submit_queued,
)

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import ErrorResponseEnvelope, SuccessResponseEnvelope

__all__ = ["owned", "seeded"]  # re-exported fixtures

SENT = "cmd-d3-sent"
SENT_JOB = f"{SENT}.gen"


def _wait(holder: m1.Owned, *rows: str) -> None:
    """Rows queued on the main path, not yet dispatched."""
    for row in rows:
        gb05._enqueue(holder, command_id=row, text=row)


def _send(holder: m1.Owned, command_id: str = SENT) -> None:
    """A plain send on the main path: its row and its job are written together."""
    _submit_queued(
        holder,
        command_id=command_id,
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )


def _error(code: str, *, retryable: bool) -> Any:
    def provider(request: Any) -> Iterator[Any]:
        start = next(iter(_stream(request, (), finish=False)))
        yield start
        yield {
            **{key: start[key] for key in ("invocationId", "attemptId", "schemaVersion", "occurredAt", "receivedAt")},
            "ordinal": 1,
            "eventType": "error",
            "errorCode": code,
            "safeMessage": "the provider could not answer",
            "retryable": retryable,
            "statusClass": "server_error",
        }

    return provider


def _answer(holder: m1.Owned, provider: Any, job_id: str = SENT_JOB) -> str:
    """Run the next executable job -- `job_id` -- to its end through the real executor."""
    executor = ChatGenerationExecutor(
        connection=holder.connection,
        identity=holder.identity,
        fencing_generation=holder.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=provider,
        config=_executor_config(),
    )
    ran = executor.execute_next()
    assert ran == job_id
    return ran


def _status(holder: m1.Owned, job_id: str = SENT_JOB) -> chat.GenerationJobStatusProjection:
    status = chat.read_generation_job_status_projection(
        holder.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    return status


def _drain(holder: m1.Owned, row: str, *, head: tuple[str, int, int], command_id: str | None = None) -> Any:
    command_id = command_id or f"{row}-drain"
    message, version, sequence = head
    return _dispatcher(holder).dispatch(
        _request(
            _submit_command(
                command_id=command_id,
                message_id=f"{command_id}.msg",
                actorId=PRINCIPAL,
                expected_head_message_id=message,
                expected_head_version=version,
                editable_parts=({"type": "text", "payload": {"text": row}},),
                fromQueuedSubmissionId=f"{row}.sub",
            ),
            idempotency_key=f"idem-{command_id}",
            request_id=f"req-{command_id}",
            expected_sequence=sequence,
        )
    )


def _resume(
    holder: m1.Owned,
    revision: int | None = None,
    *,
    command_id: str = "cmd-d3-resume",
    sequence: int,
    branch_id: str = BRANCH_ID,
    actor_id: str = PRINCIPAL,
) -> Any:
    """`ResumeQueue` stating `revision`, or the path's current pause revision."""
    if revision is None:
        pause = chat.read_queue_pause(
            holder.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, branch_id=branch_id
        )
        assert pause is not None
        revision = pause.pause_sequence
    return _dispatcher(holder).dispatch(
        _request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": command_id,
                "workspaceId": WORKSPACE_ID,
                "conversationId": CONVERSATION_ID,
                "actorId": actor_id,
                "branchId": branch_id,
                "expectedPauseRevision": revision,
            },
            command_name="ResumeQueue",
            idempotency_key=f"idem-{command_id}",
            request_id=f"req-{command_id}",
            expected_sequence=sequence,
        )
    )


def _pause(holder: m1.Owned, request_id: str) -> Mapping[str, Any] | None:
    if (
        chat.read_actor_view_state(
            holder.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
        )
        is None
    ):
        gb05._give_principal_a_view_state(holder)
    snapshot = gb05._snapshot(holder, request_id=request_id)
    assert _snapshot_schema_errors(snapshot) == []
    return snapshot.get("queuePause")


def _waiting(holder: m1.Owned, *rows: str) -> None:
    for row in rows:
        queued = chat.read_queued_submission(
            holder.connection, workspace_id=WORKSPACE_ID, queued_submission_id=f"{row}.sub"
        )
        assert queued is not None and queued.state == "queued"
        assert (
            holder.connection.execute(
                "SELECT count(*) FROM omnivia_chat_generation_jobs WHERE idempotency_key = ?",
                (row,),
            ).fetchone()[0]
            == 0
        )


AFTER_SENT = (f"{SENT}.msg", 2, SEEDED_SEQUENCE + 1)


# --- failed, policy-denied and retryable answers pause; drains are refused ----------------


@pytest.mark.parametrize(
    ("provider", "stored"),
    [
        (_error("invalid-request", retryable=False), "failed"),
        (_error("content-policy", retryable=False), "failed"),
        (_error("provider-unavailable", retryable=True), "retryable"),
    ],
    ids=["failed", "policy-denied", "retryable"],
)
def test_a_failed_answer_with_rows_waiting_pauses_the_path_and_refuses_every_drain(
    seeded: m1.Owned, provider: Any, stored: str
) -> None:
    _wait(seeded, "cmd-d3-a", "cmd-d3-b")
    _send(seeded)
    _answer(seeded, provider)
    assert _status(seeded).state == stored

    pause = _pause(seeded, "req-d3-paused")
    assert pause is not None
    assert {key: value for key, value in pause.items() if key != "pausedAt"} == {
        "branchId": BRANCH_ID,
        "pausedByGenerationJobId": SENT_JOB,
        "cause": "failed",
        "pauseRevision": 1,
    }
    # Stamped at the answer's own failure, the projection's write time.
    assert pause["pausedAt"] == wire_time(_status(seeded).updated_at_us)
    before = _counts(seeded)
    for row in ("cmd-d3-a", "cmd-d3-b"):
        refused = _drain(seeded, row, head=AFTER_SENT)
        assert isinstance(refused, ErrorResponseEnvelope), refused
        assert refused.error.code == "conflict"
        assert "paused" in refused.error.message
    assert _counts(seeded) == before
    _waiting(seeded, "cmd-d3-a", "cmd-d3-b")


def test_a_stopped_answer_pauses_with_cause_stopped(seeded: m1.Owned) -> None:
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id=f"{SENT}.sub",
        generation_job_id=SENT_JOB,
        generation_attempt_id=f"{SENT}.attempt1",
        trigger_message_id=f"{SENT}.msg",
        lease_owner="runner-d3",
        now_us=BASE_US + 2_000_000,
    )
    stopped = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(command_id="cmd-d3-stop", job_id=SENT_JOB),
            command_name="StopGeneration",
            idempotency_key="idem-d3-stop",
            request_id="req-d3-stop",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(stopped, SuccessResponseEnvelope), stopped
    pause = _pause(seeded, "req-d3-stopped")
    assert pause is not None
    assert (pause["cause"], pause["pausedByGenerationJobId"]) == ("stopped", SENT_JOB)
    refused = _drain(seeded, "cmd-d3-a", head=AFTER_SENT)
    assert isinstance(refused, ErrorResponseEnvelope) and refused.error.code == "conflict"


def test_a_failure_with_nothing_waiting_does_not_pause(seeded: m1.Owned) -> None:
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))
    assert _pause(seeded, "req-d3-nothing-waiting") is None
    # A row queued afterwards drains as usual.
    enqueued = _dispatcher(seeded).dispatch(
        _request(
            gb05._enqueue_command(command_id="cmd-d3-later", text="cmd-d3-later"),
            command_name="EnqueueMessage",
            idempotency_key="idem-cmd-d3-later",
            request_id="req-cmd-d3-later",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(enqueued, SuccessResponseEnvelope), enqueued
    assert isinstance(_drain(seeded, "cmd-d3-later", head=AFTER_SENT), SuccessResponseEnvelope)


# --- Resume, and only Resume, lets the next row go -----------------------------------------


def test_resume_lets_the_next_row_drain_in_order_and_only_once(seeded: m1.Owned) -> None:
    _wait(seeded, "cmd-d3-a", "cmd-d3-b")
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))

    # A resume naming another answer, or a path that is not paused, lifts nothing.
    stale = _resume(seeded, 2, command_id="cmd-d3-resume-stale", sequence=SEEDED_SEQUENCE + 1)
    assert isinstance(stale, ErrorResponseEnvelope) and stale.error.code == "conflict"
    assert _pause(seeded, "req-d3-still-paused") is not None

    resumed = _resume(seeded, 1, sequence=SEEDED_SEQUENCE + 1)
    assert isinstance(resumed, SuccessResponseEnvelope), resumed
    assert _pause(seeded, "req-d3-resumed") is None
    _waiting(seeded, "cmd-d3-a", "cmd-d3-b")  # Resume dispatched nothing itself

    again = _resume(seeded, 1, command_id="cmd-d3-resume-again", sequence=SEEDED_SEQUENCE + 1)
    assert isinstance(again, ErrorResponseEnvelope) and again.error.code == "conflict"

    first = _drain(seeded, "cmd-d3-a", head=AFTER_SENT)
    assert isinstance(first, SuccessResponseEnvelope), first
    replay = _drain(seeded, "cmd-d3-a", head=AFTER_SENT)
    assert isinstance(replay, SuccessResponseEnvelope) and replay.result == first.result
    second = _drain(seeded, "cmd-d3-b", head=("cmd-d3-a-drain.msg", 3, SEEDED_SEQUENCE + 2))
    assert isinstance(second, SuccessResponseEnvelope), second
    jobs = seeded.connection.execute(
        "SELECT idempotency_key, count(*) FROM omnivia_chat_generation_jobs "
        "WHERE idempotency_key IN ('cmd-d3-a', 'cmd-d3-b') GROUP BY idempotency_key ORDER BY 1"
    ).fetchall()
    assert jobs == [("cmd-d3-a", 1), ("cmd-d3-b", 1)]
    # A drained job runs whatever the pause history: the executable read takes `a` first.
    executable = chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID)
    assert executable is not None and executable.queued_submission_id == "cmd-d3-a.sub"


def test_retry_neither_drains_nor_resumes(seeded: m1.Owned) -> None:
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    _answer(seeded, _error("provider-unavailable", retryable=True))
    pause = _pause(seeded, "req-d3-before-retry")
    assert pause is not None

    retried = _dispatcher(seeded).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-d3-retry", job_id=SENT_JOB),
            command_name="RetryGeneration",
            idempotency_key="idem-d3-retry",
            request_id="req-d3-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(retried, SuccessResponseEnvelope), retried
    assert _pause(seeded, "req-d3-after-retry") == pause
    _waiting(seeded, "cmd-d3-a")


def test_the_same_answer_failing_again_after_a_resume_pauses_the_path_again(seeded: m1.Owned) -> None:
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    _answer(seeded, _error("provider-unavailable", retryable=True))
    assert isinstance(_resume(seeded, sequence=SEEDED_SEQUENCE + 1), SuccessResponseEnvelope)
    assert _pause(seeded, "req-d3-resumed-before-retry") is None

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL + timedelta(seconds=5)),
        invoke=_error("provider-unavailable", retryable=True),
        config=_executor_config(),
    )
    retried = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=FakeClock(wall=WALL + timedelta(seconds=5)),
        execute_generation=executor.execute,
    ).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-d3-retry-again", job_id=SENT_JOB),
            command_name="RetryGeneration",
            idempotency_key="idem-d3-retry-again",
            request_id="req-d3-retry-again",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(retried, SuccessResponseEnvelope), retried
    assert _status(seeded).state == "retryable"
    pause = _pause(seeded, "req-d3-paused-again")
    assert pause is not None and pause["pausedByGenerationJobId"] == SENT_JOB
    # A re-pause is a new pause: the next revision, stamped at this failure.
    assert pause["pauseRevision"] == 2
    assert pause["pausedAt"] == wire_time(_status(seeded).updated_at_us)
    _waiting(seeded, "cmd-d3-a")


def test_while_paused_a_waiting_row_cancels_a_drain_is_refused_and_a_plain_send_goes(
    seeded: m1.Owned,
) -> None:
    """The cancel/dispatch race on a paused path: cancel wins (the drain is refused
    either way), and a deliberate new send is not queue advancement."""
    _wait(seeded, "cmd-d3-a", "cmd-d3-b")
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))

    cancelled = _dispatcher(seeded).dispatch(
        _request(
            gb05._cancel_command(command_id="cmd-d3-cancel-a", queued_submission_id="cmd-d3-a.sub"),
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-d3-cancel-a",
            request_id="req-d3-cancel-a",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(cancelled, SuccessResponseEnvelope), cancelled
    assert cancelled.result["command_result"]["status"] == "completed"
    refused = _drain(seeded, "cmd-d3-a", head=AFTER_SENT)
    assert isinstance(refused, ErrorResponseEnvelope) and refused.error.code == "conflict"

    sent = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-d3-plain",
                message_id="cmd-d3-plain.msg",
                expected_head_message_id=f"{SENT}.msg",
                expected_head_version=2,
            ),
            idempotency_key="idem-d3-plain",
            request_id="req-d3-plain",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(sent, SuccessResponseEnvelope), sent
    assert _pause(seeded, "req-d3-after-plain") is not None
    _waiting(seeded, "cmd-d3-b")


# --- restart: the pause persists; an uncertain answer pauses once ---------------------------


def test_the_pause_survives_a_restart_and_resume_works_after_it(tmp_path: Path) -> None:
    path = tmp_path / "d3-restart.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        gb05._seed_restart_workspace(holder)
        _wait(holder, "cmd-d3-a")
        _send(holder)
        _answer(holder, _error("invalid-request", retryable=False))
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        pause = _pause(reopened, "req-d3-reopened")
        assert pause is not None and pause["pausedByGenerationJobId"] == SENT_JOB
        refused = _drain(reopened, "cmd-d3-a", head=AFTER_SENT)
        assert isinstance(refused, ErrorResponseEnvelope) and refused.error.code == "conflict"
        assert isinstance(_resume(reopened, sequence=SEEDED_SEQUENCE + 1), SuccessResponseEnvelope)
        assert isinstance(_drain(reopened, "cmd-d3-a", head=AFTER_SENT), SuccessResponseEnvelope)
    finally:
        reopened.connection.close()


def _start_recovery(holder: m1.Owned, now_us: int) -> int:
    with fenced_transaction(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ):
        return chat.pause_queues_after_uncertain_answers(
            holder.connection, workspace_id=WORKSPACE_ID, now_us=now_us
        )


def test_an_answer_still_running_at_start_pauses_once_and_a_resume_survives_the_next_start(
    seeded: m1.Owned,
) -> None:
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id=f"{SENT}.sub",
        generation_job_id=SENT_JOB,
        generation_attempt_id=f"{SENT}.attempt1",
        trigger_message_id=f"{SENT}.msg",
        lease_owner="runner-d3",
        now_us=BASE_US + 2_000_000,
    )
    assert _status(seeded).state == "running"
    assert _pause(seeded, "req-d3-running") is None

    assert _start_recovery(seeded, BASE_US + 3_000_000) == 1
    pause = _pause(seeded, "req-d3-uncertain")
    assert pause is not None
    assert (pause["cause"], pause["pausedByGenerationJobId"]) == ("outcome_unknown", SENT_JOB)

    assert isinstance(_resume(seeded, sequence=SEEDED_SEQUENCE + 1), SuccessResponseEnvelope)
    assert _start_recovery(seeded, BASE_US + 4_000_000) == 0
    assert _pause(seeded, "req-d3-second-start") is None
    chat_before = {table: m1.count(seeded.connection, table) for table in CHAT_TABLES}
    assert _start_recovery(seeded, BASE_US + 5_000_000) == 0
    assert {table: m1.count(seeded.connection, table) for table in CHAT_TABLES} == chat_before


def test_the_service_runs_the_uncertain_answer_pause_when_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart half is wired: a starting service runs it under its own fence at its
    own clock's reading."""
    workspace, installation = tmp_path / "workspace", tmp_path / "installation-state"
    initialise_workspace(workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION)
    wall = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    seen: list[tuple[str, int]] = []

    def paused(connection: Any, *, workspace_id: str, now_us: int) -> int:
        assert connection.in_transaction
        seen.append((workspace_id, now_us))
        return 0

    import omnivia_core_runtime.service.runner as runner_module

    monkeypatch.setattr(runner_module, "pause_queues_after_uncertain_answers", paused)
    runner = ServiceRunner(
        ServiceSettings(workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION, endpoint=None),
        clock=FakeClock(wall=wall),
    )
    try:
        assert runner.start().ready
        assert seen == [(runner.workspace_id, int(wall.timestamp() * 1_000_000))]
    finally:
        runner.stop()


# --- refute round 1: what counts as waiting, which pause is latest, and scope -----------


def _enqueue_on(holder: m1.Owned, row: str, *, branch_id: str, sequence: int = SEEDED_SEQUENCE) -> None:
    response = _dispatcher(holder).dispatch(
        _request(
            gb05._enqueue_command(command_id=row, branch_id=branch_id, text=row),
            command_name="EnqueueMessage",
            idempotency_key=f"idem-{row}",
            request_id=f"req-{row}",
            expected_sequence=sequence,
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response


@pytest.mark.parametrize("only", ["other-branch", "dispatched", "cancelled"])
def test_only_an_undispatched_row_on_the_answers_own_path_counts_as_waiting(
    seeded: m1.Owned, only: str
) -> None:
    gb05._open_alt_path(seeded)
    if only == "other-branch":
        _enqueue_on(seeded, "cmd-d3-alt", branch_id=gb05.ALT_BRANCH_ID)
    else:
        _wait(seeded, "cmd-d3-a")
    if only == "cancelled":
        cancelled = _dispatcher(seeded).dispatch(
            _request(
                gb05._cancel_command(command_id="cmd-d3-cancel-only", queued_submission_id="cmd-d3-a.sub"),
                command_name="CancelQueuedSubmission",
                idempotency_key="idem-d3-cancel-only",
                request_id="req-d3-cancel-only",
            )
        )
        assert isinstance(cancelled, SuccessResponseEnvelope), cancelled
    _send(seeded)
    if only == "dispatched":
        # Drained behind the sent message, so it is dispatched, not waiting.
        assert isinstance(_drain(seeded, "cmd-d3-a", head=AFTER_SENT), SuccessResponseEnvelope)
    # Ended by Stop, so no worker runs a drained job ahead of it.
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id=f"{SENT}.sub",
        generation_job_id=SENT_JOB,
        generation_attempt_id=f"{SENT}.attempt1",
        trigger_message_id=f"{SENT}.msg",
        lease_owner="runner-d3",
        now_us=BASE_US + 2_000_000,
    )
    stopped = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(command_id=f"cmd-d3-stop-{only}", job_id=SENT_JOB),
            command_name="StopGeneration",
            idempotency_key=f"idem-d3-stop-{only}",
            request_id=f"req-d3-stop-{only}",
            expected_sequence=SEEDED_SEQUENCE + (2 if only == "dispatched" else 1),
        )
    )
    assert isinstance(stopped, SuccessResponseEnvelope), stopped
    assert _status(seeded).state == "cancelled"
    assert _pause(seeded, f"req-d3-only-{only}") is None


def test_a_newer_pause_on_the_path_is_never_lifted_by_a_resume_for_an_older_one(
    seeded: m1.Owned,
) -> None:
    """Each pause takes the path's next revision, whatever the clock says: a resume
    stating the revision its caller saw cannot close a pause set after that view."""
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))
    first = _pause(seeded, "req-d3-first-pause")
    assert first is not None and first["pauseRevision"] == 1

    # A plain send is not advancement, and its own failure pauses the path again.
    second_sent = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-d3-second",
                message_id="cmd-d3-second.msg",
                expected_head_message_id=f"{SENT}.msg",
                expected_head_version=2,
            ),
            idempotency_key="idem-d3-second",
            request_id="req-d3-second",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(second_sent, SuccessResponseEnvelope), second_sent
    _answer(seeded, _error("invalid-request", retryable=False), job_id="cmd-d3-second.gen")
    second = _pause(seeded, "req-d3-second-pause")
    assert second is not None
    assert (second["pauseRevision"], second["pausedByGenerationJobId"]) == (2, "cmd-d3-second.gen")

    stale = _resume(seeded, 1, command_id="cmd-d3-resume-older", sequence=SEEDED_SEQUENCE + 2)
    assert isinstance(stale, ErrorResponseEnvelope) and stale.error.code == "conflict"
    assert _pause(seeded, "req-d3-still-second") == second
    assert isinstance(_resume(seeded, 2, sequence=SEEDED_SEQUENCE + 2), SuccessResponseEnvelope)
    assert _pause(seeded, "req-d3-both-resumed") is None  # both open pauses closed


def test_a_resume_closes_only_its_own_paths_pause(seeded: m1.Owned) -> None:
    gb05._open_alt_path(seeded)
    _wait(seeded, "cmd-d3-a")
    _enqueue_on(seeded, "cmd-d3-alt", branch_id=gb05.ALT_BRANCH_ID)
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))
    with fenced_transaction(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ):
        seeded.connection.execute(
            "INSERT INTO omnivia_chat_queue_pauses (workspace_id, conversation_id, branch_id, "
            "generation_job_id, cause, paused_at_us, pause_sequence) VALUES (?, ?, ?, ?, 'failed', ?, 1)",
            (WORKSPACE_ID, CONVERSATION_ID, gb05.ALT_BRANCH_ID, SENT_JOB, BASE_US + 9_000_000),
        )
    assert isinstance(_resume(seeded, sequence=SEEDED_SEQUENCE + 1), SuccessResponseEnvelope)
    assert chat.read_queue_pause(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, branch_id=BRANCH_ID
    ) is None
    assert chat.read_queue_pause(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, branch_id=gb05.ALT_BRANCH_ID
    ) is not None


def test_resume_is_refused_for_another_principal_and_on_an_archived_conversation(
    seeded: m1.Owned,
) -> None:
    _wait(seeded, "cmd-d3-a")
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))
    foreign = _resume(seeded, sequence=SEEDED_SEQUENCE + 1, command_id="cmd-d3-resume-foreign", actor_id="actor-nobody")
    assert isinstance(foreign, ErrorResponseEnvelope) and foreign.error.code == "invalid_request"

    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        writer.update_conversation(
            conversation_id=CONVERSATION_ID,
            expected_graph_revision=GRAPH_REVISION,
            graph_revision=GRAPH_REVISION,
            latest_conversation_sequence=SEEDED_SEQUENCE + 1,
            state="archived",
            updated_at_us=BASE_US + 9_000_000,
            default_branch_id=BRANCH_ID,
            archived_at_us=BASE_US + 9_000_000,
        )
    archived = _resume(seeded, sequence=SEEDED_SEQUENCE + 1, command_id="cmd-d3-resume-archived")
    assert isinstance(archived, ErrorResponseEnvelope) and archived.error.code == "conflict"
    assert chat.read_queue_pause(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, branch_id=BRANCH_ID
    ) is not None


@pytest.mark.parametrize("case", ["queued-job", "nothing-waiting", "waiting-elsewhere"])
def test_start_recovery_pauses_only_a_running_answer_with_its_own_path_waiting(
    seeded: m1.Owned, case: str
) -> None:
    gb05._open_alt_path(seeded)
    if case == "waiting-elsewhere":
        _enqueue_on(seeded, "cmd-d3-alt", branch_id=gb05.ALT_BRANCH_ID)
    elif case == "queued-job":
        _wait(seeded, "cmd-d3-a")
    _send(seeded)
    if case != "queued-job":
        claim_queued_generation(
            seeded.connection,
            seeded.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=seeded.generation,
            queued_submission_id=f"{SENT}.sub",
            generation_job_id=SENT_JOB,
            generation_attempt_id=f"{SENT}.attempt1",
            trigger_message_id=f"{SENT}.msg",
            lease_owner="runner-d3",
            now_us=BASE_US + 2_000_000,
        )
    assert _start_recovery(seeded, BASE_US + 3_000_000) == 0
    for branch in (BRANCH_ID, gb05.ALT_BRANCH_ID):
        assert chat.read_queue_pause(
            seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, branch_id=branch
        ) is None
