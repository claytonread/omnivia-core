"""B2 prerequisite: deadline expiry is local fact, not proof of remote stop."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.b2_run_deadline import (
    REASON_DEADLINE_NOT_REACHED,
    B2RunDeadlineRefused,
    begin_expired_run_deadline_handling,
)
from omnivia_core_runtime.service.b2_run_dispatch import prepare_run_dispatch
from omnivia_core_runtime.service.chat_interactions import read_chat_wait
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    GovernedTool,
    ToolActionSummary,
    open_chat_turn,
    record_tool_proposal,
)
from omnivia_core_runtime.service.chat_tool_review import (
    begin_policy_check,
    replay_tool_call,
    request_tool_review,
)
from omnivia_core_runtime.service.chat_turn_run_admission import (
    link_attempt_to_run_once,
)
from omnivia_core_runtime.storage import b2_run_deadlines, b2_run_dispatch, chat
from omnivia_core_runtime.storage.projections.runtime_run_summary import (
    read_runtime_run_summary,
)

m1 = base.m1
WORKSPACE_ID = base.WORKSPACE_ID
TURN_ID = "turn-b2-deadline"
STEP_ID = "step-b2-deadline"
TOOL_CALL_ID = "tool-call-b2-deadline"
WAIT_ID = "wait-b2-deadline"


@pytest.fixture
def seeded(tmp_path: Path) -> Iterator[Any]:
    path = tmp_path / "workspace.sqlite"
    base.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    base.seed_conversation_and_queue(holder)
    base.claim_queued_generation(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        queued_submission_id=base.QUEUE_ID,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
        lease_owner=base.LEASE_OWNER,
        now_us=base.BASE_US + 20,
    )
    with base.writer(holder):
        assert (
            link_attempt_to_run_once(
                holder.connection,
                workspace_id=WORKSPACE_ID,
                generation_job_id=base.JOB_ID,
                generation_attempt_id=base.ATTEMPT_ID,
                turn_id=None,
                linked_at_us=base.BASE_US + 21,
            )
            is not None
        )
    yield holder
    holder.connection.close()


def _run_id(holder: Any) -> str:
    return str(
        holder.connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
            (WORKSPACE_ID, base.JOB_ID),
        ).fetchone()[0]
    )


def _prepare(holder: Any):
    return prepare_run_dispatch(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        workflow_run_id=_run_id(holder),
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        dispatch_at_us=base.BASE_US + 30,
    )


def _begin(holder: Any, *, at_us: int, job_id: str = base.JOB_ID):
    return begin_expired_run_deadline_handling(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        workflow_run_id=_run_id(holder),
        generation_job_id=job_id,
        handling_started_at_us=at_us,
    )


def _tool(_arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    return {}


def _open_review(
    holder: Any,
    *,
    expires_at_us: int,
    opened_at_us: int = base.BASE_US + 40,
) -> None:
    fields = {
        "workspace_id": WORKSPACE_ID,
        "fencing_generation": holder.generation,
    }
    open_chat_turn(
        holder.connection,
        holder.identity,
        generation_job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        turn_id=TURN_ID,
        now_us=opened_at_us,
        **fields,
    )
    record_tool_proposal(
        holder.connection,
        holder.identity,
        turn_id=TURN_ID,
        step_id=STEP_ID,
        step_ordinal=0,
        tool_call_id=TOOL_CALL_ID,
        tool_name="deadline.test",
        tool_version="1",
        registry_ref="registry-b2-deadline-v1",
        proposed_arguments={"scope": "test"},
        now_us=opened_at_us + 1,
        **fields,
    )
    begin_policy_check(
        holder.connection,
        holder.identity,
        tool_call_id=TOOL_CALL_ID,
        now_us=opened_at_us + 10,
        **fields,
    )
    request_tool_review(
        holder.connection,
        holder.identity,
        tool_call_id=TOOL_CALL_ID,
        post_policy_arguments={"scope": "test"},
        tool=GovernedTool(
            "deadline.test",
            "1",
            "registry-b2-deadline-v1",
            _tool,
            ToolActionSummary("Test", "scope", ()),
        ),
        wait_id=WAIT_ID,
        requester_actor_id="actor-core-chat",
        requester_kind="agent",
        authorised_responder_policy={"actorId": "actor-reviewer"},
        resume_token="resume-b2-deadline",
        expires_at_us=expires_at_us,
        target_resource_ref="resource:b2-deadline",
        target_resource_revision=1,
        now_us=opened_at_us + 20,
        **fields,
    )


def _append_invocation(holder: Any, invocation_id: str) -> None:
    chat.append_provider_invocation_once(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        invocation_id=invocation_id,
        conversation_id=base.CONVERSATION_ID,
        job_id=base.JOB_ID,
        generation_attempt_id=base.ATTEMPT_ID,
        configured_connection_id="provider-connection-b2-deadline",
        configured_model_id="provider-model-b2-deadline",
        created_at_us=base.BASE_US + 31,
    )


def test_pre_deadline_refuses_without_a_fact_or_wait_change(seeded: Any) -> None:
    window = _prepare(seeded).window
    _open_review(seeded, expires_at_us=window.deadline_at_us + 1_000)

    with pytest.raises(B2RunDeadlineRefused) as caught:
        _begin(seeded, at_us=window.deadline_at_us - 1)

    assert caught.value.reason == REASON_DEADLINE_NOT_REACHED
    assert (
        b2_run_deadlines.read_run_deadline_expiry(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            workflow_run_id=_run_id(seeded),
        )
        is None
    )
    assert (
        read_chat_wait(
            seeded.connection, workspace_id=WORKSPACE_ID, wait_id=WAIT_ID
        ).state
        == "asked"
    )


def test_exact_deadline_records_only_the_local_expiry_fact(seeded: Any) -> None:
    window = _prepare(seeded).window

    handled = _begin(seeded, at_us=window.deadline_at_us)

    assert handled.newly_recorded is True
    assert handled.expiry.deadline_at_us == window.deadline_at_us
    assert handled.expiry.handling_started_at_us == window.deadline_at_us
    assert handled.expiry.reason == "execution_window_expired"
    assert handled.provider_cancellation_targets == ()
    assert (
        b2_run_dispatch.read_active_dispatch_window(
            seeded.connection, workspace_id=WORKSPACE_ID
        )
        == window
    )
    assert (
        b2_run_dispatch.read_run_dispatch_slot_release(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            workflow_run_id=_run_id(seeded),
        )
        is None
    )


def test_deadline_expires_the_wait_through_its_tool_owner_without_a_denial(
    seeded: Any,
) -> None:
    window = _prepare(seeded).window
    _open_review(seeded, expires_at_us=window.deadline_at_us + 1_000)

    _begin(seeded, at_us=window.deadline_at_us)

    wait = read_chat_wait(seeded.connection, workspace_id=WORKSPACE_ID, wait_id=WAIT_ID)
    assert wait is not None
    assert (wait.state, wait.decision, wait.decided_by_actor_id) == (
        "expired",
        None,
        None,
    )
    replay = replay_tool_call(
        seeded.connection, workspace_id=WORKSPACE_ID, tool_call_id=TOOL_CALL_ID
    )
    assert replay.state == "cancelled"
    assert replay.events[-1].reason_code == "execution_window_expired"


def test_replay_keeps_one_fact_and_discovers_new_cancellation_targets(
    seeded: Any,
) -> None:
    window = _prepare(seeded).window
    first = _begin(seeded, at_us=window.deadline_at_us)
    _append_invocation(seeded, "provider-invocation-b2-deadline-z")
    _append_invocation(seeded, "provider-invocation-b2-deadline-a")

    replay = _begin(seeded, at_us=window.deadline_at_us + 100)

    assert first.newly_recorded is True
    assert replay.newly_recorded is False
    assert replay.expiry == first.expiry
    assert replay.provider_cancellation_targets == (
        "provider-invocation-b2-deadline-a",
        "provider-invocation-b2-deadline-z",
    )
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_deadline_expiries"
    ).fetchone() == (1,)


def test_restart_replay_closes_late_wait_and_rediscovers_late_provider_target(
    seeded: Any,
) -> None:
    path = Path(str(seeded.connection.execute("PRAGMA database_list").fetchone()[2]))
    window = _prepare(seeded).window
    first = _begin(seeded, at_us=window.deadline_at_us)
    seeded.connection.close()

    reopened = m1.take_ownership(path)
    try:
        _open_review(
            reopened,
            expires_at_us=window.deadline_at_us + 1_000,
            opened_at_us=window.deadline_at_us + 1,
        )
        _append_invocation(reopened, "provider-invocation-b2-deadline-after-restart")

        replay = _begin(reopened, at_us=window.deadline_at_us + 100)

        assert replay.newly_recorded is False
        assert replay.expiry == first.expiry
        assert replay.provider_cancellation_targets == (
            "provider-invocation-b2-deadline-after-restart",
        )
        wait = read_chat_wait(
            reopened.connection, workspace_id=WORKSPACE_ID, wait_id=WAIT_ID
        )
        assert wait is not None
        assert (wait.state, wait.decision, wait.decided_by_actor_id) == (
            "expired",
            None,
            None,
        )
        replayed_tool = replay_tool_call(
            reopened.connection,
            workspace_id=WORKSPACE_ID,
            tool_call_id=TOOL_CALL_ID,
        )
        assert replayed_tool.state == "cancelled"
        assert replayed_tool.events[-1].reason_code == "execution_window_expired"
        assert reopened.connection.execute(
            "SELECT COUNT(*) FROM omnivia_b2_run_deadline_expiries"
        ).fetchone() == (1,)
    finally:
        reopened.connection.close()


def test_a_different_generation_job_identity_is_refused_without_writes(
    seeded: Any,
) -> None:
    window = _prepare(seeded).window

    with pytest.raises(
        b2_run_dispatch.B2RunDispatchConflict, match="different immutable"
    ):
        _begin(
            seeded,
            at_us=window.deadline_at_us,
            job_id="generation-job-b2-deadline-other",
        )

    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_b2_run_deadline_expiries"
    ).fetchone() == (0,)


def test_direct_storage_bypass_and_mutation_are_refused(seeded: Any) -> None:
    window = _prepare(seeded).window
    candidate = (
        WORKSPACE_ID,
        _run_id(seeded),
        base.JOB_ID,
        window.policy_digest,
        window.deadline_at_us,
        window.deadline_at_us,
        "execution_window_expired",
        1,
    )
    # The connection authorizer normally refuses first; the persisted trigger is the
    # second line of defence for a connection on which that process guard is absent.
    with pytest.raises(sqlite3.DatabaseError, match="not authorized|unguarded INSERT"):
        seeded.connection.execute(
            "INSERT INTO omnivia_b2_run_deadline_expiries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            candidate,
        )
    seeded.connection.rollback()
    _begin(seeded, at_us=window.deadline_at_us)
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
        base.writer(seeded),
    ):
        seeded.connection.execute(
            "UPDATE omnivia_b2_run_deadline_expiries SET reason = reason"
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
        base.writer(seeded),
    ):
        seeded.connection.execute("DELETE FROM omnivia_b2_run_deadline_expiries")


def test_expiry_does_not_terminalize_local_work_or_release_exposure(
    seeded: Any,
) -> None:
    window = _prepare(seeded).window
    _append_invocation(seeded, "provider-invocation-b2-deadline-active")
    before_run = read_runtime_run_summary(
        seeded.connection, workspace_id=WORKSPACE_ID, run_id=_run_id(seeded)
    )
    before_job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=base.JOB_ID,
    )

    handled = _begin(seeded, at_us=window.deadline_at_us)

    after_run = read_runtime_run_summary(
        seeded.connection, workspace_id=WORKSPACE_ID, run_id=_run_id(seeded)
    )
    after_job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=base.JOB_ID,
    )
    assert after_run == before_run
    assert after_job == before_job
    assert handled.provider_cancellation_targets == (
        "provider-invocation-b2-deadline-active",
    )
    assert (
        b2_run_dispatch.read_active_dispatch_window(
            seeded.connection, workspace_id=WORKSPACE_ID
        )
        == window
    )
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_usage_observations"
    ).fetchone() == (0,)
