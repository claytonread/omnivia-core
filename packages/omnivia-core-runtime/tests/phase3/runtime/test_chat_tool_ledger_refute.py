"""Refute/Prove of the B1 producer change (`74a52e88`): the transitions write the ledger.

This is the independent attack kept as executable evidence. It drives the real
storage and the real service functions in a real migrated workspace; it does not
mock the triggers, the writer or the projections.

The attacks, in the order the brief names them:

* the durable state machine -- a provider failure, a crash between the approval
  and its `policy_checking` row, a Review-approved call whose result arrives on
  the provider path, and the terminal a denial publishes;
* idempotence -- a replayed provider result and a duplicate state;
* the transport event -- exactly one event per appended state, sequences that
  match the job counter, and the review path publishing exactly what it did
  before the move (no second `prepared`);
* the read -- `ToolCallProjection.lifecycle` against a provider success and a
  denial;
* the move -- the governed execution seam (`execute_governed_tool_once`) is the
  one place that updates the call row through `executing` and `succeeded` and
  was not given an append.

RED tests name a defect and fail on the change as committed. GREEN tests pin a
claim that survives.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.service import chat_snapshot
from omnivia_core_runtime.service.chat_tool_ledger import TOOL_CALL_STATE_CHANGED
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    PROVIDER_REPORTED_REGISTRY_REF,
    PROVIDER_REPORTED_TOOL_FAILURE,
    PROVIDER_REPORTED_TOOL_VERSION,
    GovernedTool,
    ToolActionSummary,
    deny_tool_call,
    execute_governed_tool_once,
    open_chat_turn,
    record_provider_tool_result,
    record_tool_proposal,
)
from omnivia_core_runtime.service.chat_tool_review import (
    allow_tool_call,
    begin_policy_check,
    decide_tool_review,
    replay_tool_call,
    request_tool_review,
)
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.chat import read_conversation_snapshot_inputs
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = manifest.WORKSPACE_ID
T = manifest.BASE_US
TURN_ID = "turn-b1-producer-refute"
REVIEWER = "actor-reviewer-b1-producer"
WAIT_ID = "wait-b1-producer-refute"
ARGS = {"resource": "notes.md", "text": "a body"}
PROVIDER_TOOL_NAME = "provider.notes.append"

REVIEW_TOOL = GovernedTool(
    PROVIDER_TOOL_NAME,
    PROVIDER_REPORTED_TOOL_VERSION,
    PROVIDER_REPORTED_REGISTRY_REF,
    lambda _arguments: {},
    ToolActionSummary("Append", "resource"),
)


@pytest.fixture
def owned(tmp_path: Path) -> Any:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    yield holder
    holder.connection.close()


def _kw(holder: Any) -> dict[str, Any]:
    return {"workspace_id": WS, "fencing_generation": holder.generation}


def _open_turn(holder: Any) -> None:
    open_chat_turn(
        holder.connection,
        holder.identity,
        generation_job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        turn_id=TURN_ID,
        now_us=T + 40,
        **_kw(holder),
    )


def _proposal(
    holder: Any,
    *,
    tool_call_id: str,
    step_id: str,
    step_ordinal: int,
    tool_name: str = PROVIDER_TOOL_NAME,
    tool_version: str = PROVIDER_REPORTED_TOOL_VERSION,
    registry_ref: str = PROVIDER_REPORTED_REGISTRY_REF,
    arguments: dict[str, Any] | None = None,
    now_us: int = T + 41,
) -> None:
    record_tool_proposal(
        holder.connection,
        holder.identity,
        turn_id=TURN_ID,
        step_id=step_id,
        step_ordinal=step_ordinal,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_version=tool_version,
        registry_ref=registry_ref,
        proposed_arguments=ARGS if arguments is None else arguments,
        now_us=now_us,
        **_kw(holder),
    )


def _provider_result(
    holder: Any, tool_call_id: str, *, is_error: bool, payload: dict[str, Any]
) -> Any:
    return record_provider_tool_result(
        holder.connection,
        holder.identity,
        tool_call_id=tool_call_id,
        result_payload=payload,
        is_error=is_error,
        now_us=T + 43,
        **_kw(holder),
    )


def _states(holder: Any, tool_call_id: str) -> list[str]:
    replay = replay_tool_call(
        holder.connection, workspace_id=WS, tool_call_id=tool_call_id
    )
    return [event.state for event in replay.events]


def _published(holder: Any) -> list[Any]:
    return [
        event
        for event in chat.read_generation_events(
            holder.connection, workspace_id=WS, generation_job_id=manifest.JOB_ID
        )
        if event.event_type == TOOL_CALL_STATE_CHANGED
    ]


def _project(holder: Any, actor_id: str) -> list[dict[str, Any]]:
    """The snapshot projection, fed exactly what `_read_snapshot` feeds it."""
    inputs = read_conversation_snapshot_inputs(
        holder.connection,
        workspace_id=WS,
        conversation_id=manifest.CONVERSATION_ID,
        actor_id=actor_id,
    )
    assert inputs is not None
    projected: list[dict[str, Any]] = []
    for call in inputs.tool_calls:
        replay = replay_tool_call(
            holder.connection, workspace_id=WS, tool_call_id=call.tool_call_id
        )
        projected.append(
            chat_snapshot._tool_call(call, replay.wait, actor_id, replay.events)
        )
    return projected


# ---------------------------------------------------------------------------
# 1. The durable state machine
# ---------------------------------------------------------------------------


def test_provider_reported_failure_settles_the_call_and_records_its_terminal(
    owned: Any,
) -> None:
    """RED: a provider-reported failure cannot append its terminal at all.

    `record_provider_tool_result` passes `result_id` for BOTH terminals, but 0071's
    table CHECK is `(state = 'succeeded') = (result_id IS NOT NULL)` -- a failed
    row must have a NULL result_id. The INSERT raises `sqlite3.IntegrityError`,
    the whole terminal transaction rolls back, and the call is left `executing`
    with a ledger that ends `running`. This is the production `tool-result` event
    with `isError: true`.
    """
    tool_call_id = "toolcall-provider-failure-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-failure", step_ordinal=0)

    result = _provider_result(
        owned, tool_call_id, is_error=True, payload={"exitCode": 1}
    )

    assert result.status == "failed"
    replay = replay_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=tool_call_id
    )
    assert replay.call.state == "failed"
    assert replay.call.result_id == result.result_id
    assert [event.state for event in replay.events] == [
        "prepared",
        "policy_checking",
        "running",
        "failed",
    ]
    assert replay.events[-1].reason_code == PROVIDER_REPORTED_TOOL_FAILURE


def test_a_crash_between_approval_and_policy_recording_replays(owned: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RED: the approval commits before its `policy_checking` row, and the replay cannot heal it.

    `record_provider_tool_result` calls `approve_tool_call` (its own committed
    transaction) and only then opens a SECOND writer to append `policy_checking`.
    A process death in that window leaves `call.state == 'approved'` and a ledger
    ending `prepared`. On replay the `call.state == 'proposed'` branch is skipped
    and `running` is appended after `prepared` -- `prepared>running` is not in
    0071's transition table, so the call is permanently unsettleable.
    """
    tool_call_id = "toolcall-provider-crash-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-crash", step_ordinal=0)

    from omnivia_core_runtime.service import chat_tool_lifecycle as lifecycle

    original = lifecycle.record_tool_lifecycle_state

    def crash_after_approval(
        writer: chat.ChatWriter,
        *,
        tool_call_id: str,
        state: str,
        now_us: int,
        **fields: Any,
    ) -> bool:
        if state == "policy_checking":
            raise RuntimeError("simulated process death after the approval committed")
        return original(
            writer, tool_call_id=tool_call_id, state=state, now_us=now_us, **fields
        )

    monkeypatch.setattr(lifecycle, "record_tool_lifecycle_state", crash_after_approval)
    with pytest.raises(RuntimeError):
        _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    call = chat.read_chat_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=tool_call_id
    )
    assert call is not None and call.state == "approved", "the approval really is durable"
    assert _states(owned, tool_call_id) == ["prepared"], "the policy row was never written"

    # The process comes back. The same provider result is redelivered.
    monkeypatch.setattr(lifecycle, "record_tool_lifecycle_state", original)
    result = _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    assert result.status == "succeeded"
    assert _states(owned, tool_call_id) == [
        "prepared",
        "policy_checking",
        "running",
        "succeeded",
    ]


def test_a_review_approved_call_can_take_the_provider_result_path(owned: Any) -> None:
    """RED: `awaiting_review>running` is an allowed transition the provider path cannot reach.

    0071 admits `awaiting_review>running` when the wait has an approving
    decision. A Review-approved call then has its provider `tool-result` arrive:
    `record_provider_tool_result` sees `call.state == 'proposed'`, approves it,
    and appends `policy_checking` -- `awaiting_review>policy_checking` is NOT an
    allowed transition, so the trigger aborts. The code has to append `running`
    from `awaiting_review` (the transition the schema anticipates), not insert a
    policy-check row the call already passed.
    """
    tool_call_id = "toolcall-provider-review-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-review", step_ordinal=0)
    begin_policy_check(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        now_us=T + 50,
        **_kw(owned),
    )
    wait = request_tool_review(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        post_policy_arguments=ARGS,
        tool=REVIEW_TOOL,
        wait_id=WAIT_ID,
        requester_actor_id="actor-core-chat",
        requester_kind="agent",
        authorised_responder_policy={"actorId": REVIEWER},
        resume_token=f"resume-{WAIT_ID}",
        target_resource_ref="resource:notes.md",
        target_resource_revision=7,
        expires_at_us=T + 600_000_000,
        now_us=T + 60,
        **_kw(owned),
    )
    decide_tool_review(
        owned.connection,
        owned.identity,
        command_id="cmd-review-approve-refute",
        wait_id=WAIT_ID,
        actor_id=REVIEWER,
        decision="approved",
        expected_request_version=wait.version,
        target_action_digest=wait.target_action_digest,
        target_resource_revision=wait.target_resource_revision,
        now_us=T + 70,
        **_kw(owned),
    )

    result = _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    assert result.status == "succeeded"
    assert _states(owned, tool_call_id) == [
        "prepared",
        "policy_checking",
        "awaiting_review",
        "running",
        "succeeded",
    ]


def test_the_denial_history_ends_failed_while_the_call_says_denied(owned: Any) -> None:
    """GREEN observation: a denial's history and the call's own state are different words.

    `deny_tool_call` appends `failed` (0071 has no `denied`) and mirrors the call
    row to `denied`. The commit's claim that "the history ends where the call
    does ... a reader never sees a trace that disagrees with `state`" is false
    for this path: the projection publishes `state: denied` beside a lifecycle
    ending `failed`. The mismatch is forced by the durable vocabulary; the claim
    is what is wrong, not the transition.
    """
    tool_call_id = "toolcall-provider-denied-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-denied", step_ordinal=0)
    deny_tool_call(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        failure_code="no_execution_path",
        now_us=T + 44,
        **_kw(owned),
    )

    replay = replay_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=tool_call_id
    )
    assert [event.state for event in replay.events] == [
        "prepared",
        "policy_checking",
        "failed",
    ]
    assert replay.call.state == "denied"
    assert replay.events[-1].state != replay.call.state

    [projected] = _project(owned, REVIEWER)
    assert projected["state"] == "denied"
    assert [step["state"] for step in projected["lifecycle"]] == [
        "prepared",
        "policy_checking",
        "failed",
    ]


# ---------------------------------------------------------------------------
# 2. Idempotence
# ---------------------------------------------------------------------------


def test_a_replayed_provider_result_appends_nothing(owned: Any) -> None:
    """GREEN: the second delivery converges on the stored result and the same ledger."""
    tool_call_id = "toolcall-provider-replay-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-replay", step_ordinal=0)
    first = _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})
    states = _states(owned, tool_call_id)
    events = _published(owned)

    second = _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    assert second == first
    assert _states(owned, tool_call_id) == states
    assert _published(owned) == events


def test_a_duplicate_state_is_not_appended_and_the_sequence_stays_contiguous(owned: Any) -> None:
    """GREEN: the skip is real, and the call's own sequence stays 1..n."""
    tool_call_id = "toolcall-provider-duplicate-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-duplicate", step_ordinal=0)
    _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    replay = replay_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=tool_call_id
    )
    assert [event.lifecycle_sequence for event in replay.events] == list(
        range(1, len(replay.events) + 1)
    )


# ---------------------------------------------------------------------------
# 3. The transport event
# ---------------------------------------------------------------------------


def test_every_provider_state_publishes_exactly_one_event_with_the_job_counter(
    owned: Any,
) -> None:
    """GREEN: one event per appended state, and the counter is the event's sequence.

    The review suite already checks this for the Review path; the provider path
    is the one the change actually wires into production, and it had no such
    test before this file.
    """
    tool_call_id = "toolcall-provider-transport-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-transport", step_ordinal=0)
    _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    published = _published(owned)
    states = _states(owned, tool_call_id)
    assert [event.payload["state"] for event in published] == states
    assert [event.payload["lifecycleSequence"] for event in published] == list(
        range(1, len(states) + 1)
    )
    assert len(published) == len(states), "exactly one event per appended state"

    all_events = chat.read_generation_events(
        owned.connection, workspace_id=WS, generation_job_id=manifest.JOB_ID
    )
    sequences = [event.generation_event_sequence for event in all_events]
    assert sequences == list(range(1, len(sequences) + 1))
    assert len({event.event_id for event in all_events}) == len(all_events)
    assert len({event.cursor for event in all_events}) == len(all_events)

    job = chat.read_generation_job(
        owned.connection, workspace_id=WS, generation_job_id=manifest.JOB_ID
    )
    assert job is not None
    assert job.last_event_sequence == max(sequences)


def test_the_review_path_publishes_one_event_per_state_after_the_move(owned: Any) -> None:
    """GREEN: the moved choke point emits the same three states exactly once.

    `record_tool_proposal` now appends `prepared`; `begin_policy_check` must not
    append a second one for the same call. A double event here is the "no double
    events" regression the move could have introduced.
    """
    tool_call_id = "toolcall-review-transport-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-review-transport", step_ordinal=0)
    begin_policy_check(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        now_us=T + 50,
        **_kw(owned),
    )
    request_tool_review(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        post_policy_arguments=ARGS,
        tool=REVIEW_TOOL,
        wait_id=WAIT_ID,
        requester_actor_id="actor-core-chat",
        requester_kind="agent",
        authorised_responder_policy={"actorId": REVIEWER},
        resume_token=f"resume-{WAIT_ID}",
        target_resource_ref="resource:notes.md",
        target_resource_revision=7,
        expires_at_us=T + 600_000_000,
        now_us=T + 60,
        **_kw(owned),
    )

    assert _states(owned, tool_call_id) == ["prepared", "policy_checking", "awaiting_review"]
    published = _published(owned)
    assert [event.payload["state"] for event in published] == _states(owned, tool_call_id)
    assert [event.payload["lifecycleSequence"] for event in published] == [1, 2, 3]


# ---------------------------------------------------------------------------
# 4. The read is load-bearing
# ---------------------------------------------------------------------------


def test_the_projection_ends_where_a_provider_success_ends(owned: Any) -> None:
    """GREEN: a provider success publishes a real history that ends at `succeeded`."""
    tool_call_id = "toolcall-provider-projected-refute"
    _open_turn(owned)
    _proposal(owned, tool_call_id=tool_call_id, step_id="step-provider-projected", step_ordinal=0)
    _provider_result(owned, tool_call_id, is_error=False, payload={"value": "ok"})

    [projected] = _project(owned, REVIEWER)
    assert projected["state"] == "succeeded"
    assert [step["state"] for step in projected["lifecycle"]] == [
        "prepared",
        "policy_checking",
        "running",
        "succeeded",
    ]
    assert projected["lifecycle"][-1]["state"] == projected["state"]


# ---------------------------------------------------------------------------
# 5. The move itself
# ---------------------------------------------------------------------------


def test_the_governed_execution_seam_records_running_and_its_terminal(owned: Any) -> None:
    """RED: `execute_governed_tool_once` still updates the call row without appending.

    This is the module's own execution seam (`chat_tool_lifecycle.py:533`): it
    writes `executing` and `succeeded` on the call row but no ledger row, so its
    projection ends at `policy_checking` while the same document says
    `state: succeeded`. The change made the provider executor's "executing
    transition" append but not this one; nothing in `__all__` is exempt from the
    claim that the transitions write the ledger.
    """
    tool_call_id = "toolcall-governed-execute-refute"
    _open_turn(owned)
    _proposal(
        owned,
        tool_call_id=tool_call_id,
        step_id="step-governed-execute",
        step_ordinal=0,
        tool_name="notes.append",
        tool_version="1",
        registry_ref="registry-c8-v1",
    )
    begin_policy_check(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        now_us=T + 50,
        **_kw(owned),
    )
    allow_tool_call(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        post_policy_arguments=ARGS,
        now_us=T + 51,
        **_kw(owned),
    )
    tool = GovernedTool(
        "notes.append",
        "1",
        "registry-c8-v1",
        lambda _arguments: {"written": 1},
        None,
    )
    result = execute_governed_tool_once(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        tools={"notes.append": tool},
        now_us=T + 52,
        **_kw(owned),
    )

    assert result.status == "succeeded"
    assert _states(owned, tool_call_id) == [
        "prepared",
        "policy_checking",
        "running",
        "succeeded",
    ]


def test_a_state_or_reason_the_contract_cannot_state_is_never_written(owned: Any) -> None:
    """A refute INFO closed: these were handler-supplied and reached the ledger unvalidated."""
    from omnivia_core_runtime.service.chat_tool_ledger import (
        MalformedLifecycleState,
        append_tool_lifecycle_state,
    )

    class _Writer:
        connection = None
        workspace_id = WS

        def append_chat_tool_lifecycle_event(self, **_kwargs: Any) -> None:  # pragma: no cover
            raise AssertionError("nothing unrepresentable may be appended")

    for state in ["Not A Code!", "", "has space"]:
        with pytest.raises(MalformedLifecycleState):
            append_tool_lifecycle_state(_Writer(), (), "tc-validate", state, T)
    for reason in ["Not A Code!", "has space"]:
        with pytest.raises(MalformedLifecycleState):
            append_tool_lifecycle_state(_Writer(), (), "tc-validate", "running", T, reason_code=reason)
    for reference in ["not a scoped id", ""]:
        with pytest.raises(MalformedLifecycleState):
            append_tool_lifecycle_state(_Writer(), (), "tc-validate", "running", T, wait_id=reference)
