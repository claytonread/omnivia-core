"""Refute/Prove: the B1 `ToolCallProjection.lifecycle` read (R151.D9).

This file is the independent attack on the change, kept as executable evidence.
Three questions, three groups of tests:

* does the published history agree with the call it claims to describe
  (including a call settled by the PROVIDER-reported path, which writes no
  review-ledger rows -- the path the live generation executor actually uses);
* is the disclosure boundary the one the commit claims (no arguments, result,
  evidence, artifact, reviewer identity, secret);
* is the 64-step bound and its `lifecycleTruncated` statement honest, and does
  the history a caller receives really come from the ledger rather than from
  the empty-ledger fallback.

The first group has RED tests on the change as committed; they are the defect
report. The rest are GREEN and pin the claims that survive.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as manifest
import test_chat_snapshot as snapshot_fixtures
from jsonschema import Draft202012Validator
from omnivia_core_runtime.service import chat_snapshot
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    PROVIDER_REPORTED_REGISTRY_REF,
    PROVIDER_REPORTED_TOOL_VERSION,
    GovernedTool,
    ToolActionSummary,
    deny_tool_call,
    open_chat_turn,
    record_provider_tool_result,
    record_tool_proposal,
)
from omnivia_core_runtime.service.chat_tool_review import (
    allow_tool_call,
    decide_tool_review,
    begin_policy_check,
    recover_tool_calls,
    replay_tool_call,
    request_tool_review,
    settle_running_tool_call,
    start_tool_run,
)
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.chat import read_conversation_snapshot_inputs
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

REPO_ROOT = Path(__file__).resolve().parents[5]
WS = manifest.WORKSPACE_ID
T = manifest.BASE_US
CALL_ID = "toolcall-b1-refute"
TURN_ID = "turn-b1-refute"
WAIT_ID = "wait-b1-refute"
REVIEWER = "actor-reviewer-b1"
BYSTANDER = "actor-bystander-b1"
RESOURCE = "resource:notes.md"
ARGS = {"resource": "notes.md", "path": "notes-alt.md", "text": "a body"}
REVIEW_TOOL = GovernedTool(
    "notes.append",
    "1",
    "registry-c8-v1",
    lambda _arguments: {},
    ToolActionSummary("Append", "resource"),
)

#: The distinctive values a leak would surface. None may appear in `lifecycle`.
NEEDLE_ARGUMENT = "argument-that-must-not-ride-the-history"
NEEDLE_RESULT = "result-payload-that-must-not-ride-the-history"
NEEDLE_EVIDENCE = "evidence:must-not-ride-the-history"
NEEDLE_ARTIFACT = "artifact:must-not-ride-the-history"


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
    tool_name: str = "notes.append",
    tool_version: str = "1",
    registry_ref: str = "registry-c8-v1",
    arguments: dict[str, Any] | None = None,
    now_us: int | None = None,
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
        proposed_arguments=arguments if arguments is not None else ARGS,
        now_us=T + 41 if now_us is None else now_us,
        **_kw(holder),
    )


def _project(holder: Any, actor_id: str) -> list[dict[str, Any]]:
    """The snapshot's own projection, fed EXACTLY what `_read_snapshot` feeds it.

    `chat_snapshot.py:1013-1019` resolves each call through `replay_tool_call`
    and passes `replay.events` as `_tool_call`'s fourth argument. This mirrors
    that call site, which the committed B1 test's helper does NOT (it passes
    three arguments, so every call it projects answers the empty-ledger
    fallback).
    """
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
            chat_snapshot._tool_call(
                call, replay.wait, actor_id, replay.events, connection=holder.connection
            )
        )
    return projected


def _only(projected: list[dict[str, Any]], tool_call_id: str = CALL_ID) -> dict[str, Any]:
    matches = [document for document in projected if document["toolCallId"] == tool_call_id]
    assert len(matches) == 1
    return matches[0]


def _call_awaiting_review(holder: Any) -> None:
    _open_turn(holder)
    _proposal(holder, tool_call_id=CALL_ID, step_id="step-b1", step_ordinal=0)
    begin_policy_check(
        holder.connection,
        holder.identity,
        tool_call_id=CALL_ID,
        now_us=T + 50,
        **_kw(holder),
    )
    request_tool_review(
        holder.connection,
        holder.identity,
        tool_call_id=CALL_ID,
        post_policy_arguments=ARGS,
        tool=REVIEW_TOOL,
        wait_id=WAIT_ID,
        requester_actor_id="actor-core-chat",
        authorised_responder_policy={"actorId": REVIEWER},
        resume_token=f"resume-{WAIT_ID}",
        target_resource_ref=RESOURCE,
        target_resource_revision=7,
        expires_at_us=T + 600_000_000,
        now_us=T + 60,
        **_kw(holder),
    )


def _provider_reported_success(holder: Any) -> str:
    """The LIVE generation-executor path: proposal, then provider-reported result.

    `chat_generation_executor.py:3235` calls this for every F2a `tool-result`,
    and `3188` records the proposal. Neither touches
    `omnivia_chat_tool_lifecycle_events`: the executor's own docstring says
    "These provider-reported calls write no review-lifecycle row".
    """
    tool_call_id = "toolcall-provider-b1"
    _open_turn(holder)
    _proposal(
        holder,
        tool_call_id=tool_call_id,
        step_id="step-provider-b1",
        step_ordinal=0,
        tool_name="provider.notes.append",
        tool_version=PROVIDER_REPORTED_TOOL_VERSION,
        registry_ref=PROVIDER_REPORTED_REGISTRY_REF,
    )
    record_provider_tool_result(
        holder.connection,
        holder.identity,
        tool_call_id=tool_call_id,
        result_payload={"value": NEEDLE_RESULT},
        is_error=False,
        now_us=T + 43,
        **_kw(holder),
    )
    return tool_call_id


# -- the schema, loaded exactly as the governed fixture suite loads it ---------

_SCHEMAS = {
    document["$id"]: document
    for document in (
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((REPO_ROOT / "contracts" / "chat" / "v1" / "schemas").glob("*.schema.json"))
    )
}
_REGISTRY = Registry().with_resources(
    (schema_id, Resource.from_contents(schema, default_specification=DRAFT202012))
    for schema_id, schema in _SCHEMAS.items()
)
_TOOL_CALL_VALIDATOR = Draft202012Validator(
    {
        "$ref": "https://contracts.omnivia.dev/chat/v1/queries.schema.json"
        "#/$defs/ToolCallProjection"
    },
    registry=_REGISTRY,
)


def _assert_tool_call_valid(document: dict[str, Any]) -> None:
    errors = [error.message for error in _TOOL_CALL_VALIDATOR.iter_errors(document)]
    assert errors == [], errors


# ---------------------------------------------------------------------------
# 1. Correctness: the published history must describe the call it is about
# ---------------------------------------------------------------------------


def test_the_snapshot_publishes_the_calls_real_ledger(owned: Any) -> None:
    """GREEN: the call site does publish the ledger, in the call's own order."""
    _call_awaiting_review(owned)
    replay = replay_tool_call(owned.connection, workspace_id=WS, tool_call_id=CALL_ID)
    assert [(event.lifecycle_sequence, event.state) for event in replay.events] == [
        (1, "prepared"),
        (2, "policy_checking"),
        (3, "awaiting_review"),
    ], "the producer really did record three states for this call"
    [reviewer_view] = _project(owned, REVIEWER)
    [bystander_view] = _project(owned, BYSTANDER)
    assert [step["state"] for step in reviewer_view["lifecycle"]] == [
        "prepared",
        "policy_checking",
        "awaiting_review",
    ]
    assert bystander_view["lifecycle"] == reviewer_view["lifecycle"]
    assert bystander_view["lifecycle"][-1]["waitId"] == WAIT_ID
    assert "review" not in bystander_view
    _assert_tool_call_valid(reviewer_view)
    _assert_tool_call_valid(bystander_view)


def test_the_real_snapshot_read_publishes_the_ledger(
    owned: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GREEN, and the test the committed B1 test should have been.

    This drives `_read_snapshot` itself -- the real call site that resolves each
    call's replay and passes `replay.events` -- with the real tool-call rows and
    the real connection, so it fails if that one line stops passing the ledger.
    Only the surrounding conversation/branch/path inputs are the frozen
    snapshot-suite factories, because the tool-call fixture has no branch yet.
    """
    _call_awaiting_review(owned)
    real = read_conversation_snapshot_inputs(
        owned.connection,
        workspace_id=WS,
        conversation_id=manifest.CONVERSATION_ID,
        actor_id=BYSTANDER,
    )
    assert real is not None
    assert [call.tool_call_id for call in real.tool_calls] == [CALL_ID]
    inputs = replace(
        snapshot_fixtures._inputs(),
        tool_calls=real.tool_calls,
        tool_calls_truncated=real.tool_calls_truncated,
    )
    monkeypatch.setattr(
        chat_snapshot, "read_conversation_snapshot_inputs", lambda *a, **k: inputs
    )
    monkeypatch.setattr(
        chat_snapshot, "read_branch_generation_job_ids", lambda *a, **k: ()
    )
    monkeypatch.setattr(
        chat_snapshot, "read_actor_directions_for_branch", lambda *a, **k: ()
    )
    snapshot = chat_snapshot._read_snapshot(
        owned.connection,
        chat_snapshot._SnapshotQuery(
            workspace_id=WS,
            conversation_id=manifest.CONVERSATION_ID,
            actor_id=BYSTANDER,
            device_id="device-b1-refute",
        ),
    )
    [projected] = snapshot["toolCalls"]
    assert [step["state"] for step in projected["lifecycle"]] == [
        "prepared",
        "policy_checking",
        "awaiting_review",
    ], (
        "the real snapshot read must publish the ledger, not the empty-ledger "
        "fallback: this assertion fails if `_read_snapshot` stops passing "
        "`replay.events` to `_tool_call`"
    )
    assert snapshot["toolCallsTruncated"] is False


def test_a_provider_reported_call_does_not_publish_a_fabricated_prepared_history(
    owned: Any,
) -> None:
    """RED: the live provider path publishes `succeeded` + a one-step `prepared`.

    The schema calls `lifecycle` "Every state this call entered". This call
    entered `proposed`, `approved`, `executing`, `succeeded` (the durable 0032
    row records all four via `_mirror_terminal`/`record_provider_tool_result`),
    and never entered `prepared`. Publishing the empty-ledger fallback beside
    `state: succeeded` and `finishedAt` is a history that contradicts the call
    in the same document.
    """
    tool_call_id = _provider_reported_success(owned)
    projected = _only(_project(owned, BYSTANDER), tool_call_id)
    assert projected["state"] == "succeeded", "the call row really is terminal"
    assert projected["policyState"] == "approved"
    states = [step["state"] for step in projected.get("lifecycle", [])]
    assert states != ["prepared"], (
        f"call state is {projected['state']!r} with finishedAt {projected['finishedAt']!r} "
        f"but the published history is {states!r}: the empty-ledger fallback claims the "
        "call only ever reached `prepared`, a state it never entered, and omits every "
        "state it did enter (schema text: 'Every state this call entered')"
    )


def test_a_denied_provider_call_does_not_publish_a_fabricated_prepared_history(
    owned: Any,
) -> None:
    """RED: same fabrication for the terminal-denial half of the live path.

    `chat_generation_executor.py:3252` denies every tool call the stream left
    unsettled. The row is `denied`; the published history says `prepared`.
    """
    tool_call_id = "toolcall-denied-b1"
    _open_turn(owned)
    _proposal(
        owned,
        tool_call_id=tool_call_id,
        step_id="step-denied-b1",
        step_ordinal=0,
        tool_name="provider.notes.append",
        tool_version=PROVIDER_REPORTED_TOOL_VERSION,
        registry_ref=PROVIDER_REPORTED_REGISTRY_REF,
    )
    deny_tool_call(
        owned.connection,
        owned.identity,
        tool_call_id=tool_call_id,
        failure_code="no_execution_path",
        now_us=T + 44,
        **_kw(owned),
    )
    projected = _only(_project(owned, BYSTANDER), tool_call_id)
    assert projected["state"] == "denied"
    assert projected["failureCode"] == "no_execution_path"
    states = [step["state"] for step in projected.get("lifecycle", [])]
    assert states != ["prepared"], (
        f"a denied call is published as {states!r}, so the history says it only ever "
        "reached `prepared` while the call row says it was denied"
    )


def test_the_history_carries_no_argument_result_evidence_or_artifact(
    owned: Any,
) -> None:
    """GREEN: the refusals the call projection makes are not reintroduced."""
    _open_turn(owned)
    _proposal(
        owned,
        tool_call_id=CALL_ID,
        step_id="step-b1",
        step_ordinal=0,
        arguments={"resource": "notes.md", "text": NEEDLE_ARGUMENT},
    )
    begin_policy_check(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 50, **_kw(owned)
    )
    allow_tool_call(
        owned.connection,
        owned.identity,
        tool_call_id=CALL_ID,
        post_policy_arguments={"resource": "notes.md", "text": NEEDLE_ARGUMENT},
        now_us=T + 51,
        **_kw(owned),
    )
    start_tool_run(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 52, **_kw(owned)
    )
    settle_running_tool_call(
        owned.connection,
        owned.identity,
        tool_call_id=CALL_ID,
        state="failed",
        reason_code="tool_refused",
        now_us=T + 53,
        evidence_refs=(NEEDLE_EVIDENCE,),
        artifact_refs=(NEEDLE_ARTIFACT,),
        **_kw(owned),
    )
    projected = _only(_project(owned, REVIEWER))
    assert [step["state"] for step in projected["lifecycle"]][-2:] == ["running", "failed"]
    assert projected["lifecycle"][-1]["reasonCode"] == "tool_refused"
    serialized = json.dumps(projected)
    for needle in (NEEDLE_ARGUMENT, NEEDLE_EVIDENCE, NEEDLE_ARTIFACT):
        assert needle not in serialized, needle
    for forbidden in ("evidenceRefs", "artifactRefs", "resultId", "argumentsDigest"):
        assert forbidden not in serialized, forbidden
    _assert_tool_call_valid(projected)


def test_the_history_does_not_carry_the_result_payload(owned: Any) -> None:
    """GREEN: a succeeded call's result is not on the history either."""
    tool_call_id = _provider_reported_success(owned)
    projected = _only(_project(owned, REVIEWER), tool_call_id)
    assert NEEDLE_RESULT not in json.dumps(projected)
    _assert_tool_call_valid(projected)


def test_the_history_names_no_actor_who_may_answer(owned: Any) -> None:
    """GREEN: `reasonCode`/`waitId` never name the reviewer or the policy."""
    _call_awaiting_review(owned)
    serialized = json.dumps(_project(owned, BYSTANDER))
    for forbidden in ("actor-reviewer-b1", "actorIds", "authorisedResponder", "anyActor"):
        assert forbidden not in serialized, forbidden


# ---------------------------------------------------------------------------
# 3. Bounds: 64 steps, stated truncation, and what the statement omits
# ---------------------------------------------------------------------------


def _grow_ledger_to(owned: Any, events: int) -> None:
    """Reach `events` real ledger rows through the only producer that repeats.

    `begin_policy_check` on `interrupted` re-enters the policy check and
    `recover_tool_calls` interrupts it again, so a call that survives service
    restarts (or repeated recovery) can cross 64 states through the service
    API -- no direct row insertion.
    """
    assert events >= 2
    while True:
        replay = replay_tool_call(owned.connection, workspace_id=WS, tool_call_id=CALL_ID)
        have = len(replay.events)
        if have >= events:
            assert have == events
            return
        if replay.state == "policy_checking":
            recover_tool_calls(owned.connection, owned.identity, now_us=T + 1000 + have, **_kw(owned))
        else:
            begin_policy_check(
                owned.connection,
                owned.identity,
                tool_call_id=CALL_ID,
                now_us=T + 1000 + have,
                **_kw(owned),
            )


def test_the_history_bound_is_64_and_truncation_is_stated(owned: Any) -> None:
    """GREEN: 64 states publish whole; the 65th cuts the list and says so."""
    _open_turn(owned)
    _proposal(owned, tool_call_id=CALL_ID, step_id="step-b1", step_ordinal=0)
    begin_policy_check(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 50, **_kw(owned)
    )
    _grow_ledger_to(owned, 64)
    replay = replay_tool_call(owned.connection, workspace_id=WS, tool_call_id=CALL_ID)
    assert len(replay.events) == 64
    projected = _only(_project(owned, BYSTANDER))
    assert len(projected["lifecycle"]) == 64
    assert "lifecycleTruncated" not in projected
    _assert_tool_call_valid(projected)

    recover_tool_calls(owned.connection, owned.identity, now_us=T + 5000, **_kw(owned))
    replay = replay_tool_call(owned.connection, workspace_id=WS, tool_call_id=CALL_ID)
    assert len(replay.events) == 65
    projected = _only(_project(owned, BYSTANDER))
    assert len(projected["lifecycle"]) == 64, "maxItems is the published bound"
    assert projected["lifecycleTruncated"] is True
    _assert_tool_call_valid(projected)




def test_an_empty_ledger_publishes_no_history_at_all() -> None:
    """The corrected rule: nothing recorded is not "it only reached prepared".

    The production paths (proposal, approve, the executing transition and the provider
    terminal) update the call row without appending a ledger row, so an empty ledger is
    the normal case for a live call. Absent is the only honest answer: a fabricated
    `prepared` step contradicts the call's own `state` in the same document.
    """
    from omnivia_core_runtime.service.chat_snapshot import _tool_call_lifecycle

    class _Call:
        created_at_us = 1_700_000_000_000_000

    steps, truncated = _tool_call_lifecycle(_Call(), ())
    assert steps == []
    assert truncated is False


def test_a_truncated_history_keeps_the_newest_states() -> None:
    """Truncation drops the earliest states, so the current state is never the one lost."""
    from omnivia_core_runtime.service.chat_snapshot import (
        TOOL_CALL_LIFECYCLE_MAX,
        _tool_call_lifecycle,
    )

    class _Call:
        created_at_us = 1_700_000_000_000_000

    class _Event:
        def __init__(self, sequence: int, state: str) -> None:
            self.lifecycle_sequence = sequence
            self.state = state
            self.occurred_at_us = 1_700_000_000_000_000 + sequence
            self.reason_code = None
            self.wait_id = None
            self.agent_run_id = None

    total = TOOL_CALL_LIFECYCLE_MAX + 1
    events = tuple(_Event(i + 1, f"state-{i + 1}") for i in range(total))
    steps, truncated = _tool_call_lifecycle(_Call(), events)
    assert truncated is True
    assert len(steps) == TOOL_CALL_LIFECYCLE_MAX
    assert steps[-1]["state"] == f"state-{total}", "the current state survives truncation"
    assert steps[0]["sequence"] == 2, "the earliest state is the one dropped"


def test_the_review_states_the_decision_and_whether_it_still_applies(owned: Any) -> None:
    """A receipt that showed only the wait's state could not tell a stale approval from
    current authority. The projection states what was decided and whether it still applies
    to the action the call would run now."""
    _call_awaiting_review(owned)
    wait = replay_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=CALL_ID
    ).wait
    assert wait is not None
    decide_tool_review(
        owned.connection,
        owned.identity,
        command_id="cmd-decision-1",
        wait_id=WAIT_ID,
        actor_id=REVIEWER,
        decision="approved",
        expected_request_version=wait.version,
        target_action_digest=wait.target_action_digest,
        target_resource_revision=wait.target_resource_revision,
        now_us=T + 70,
        **_kw(owned),
    )
    review = _only(_project(owned, REVIEWER))["review"]
    assert review["decision"]["outcome"] == "approved"
    assert review["decision"]["requestVersion"] == wait.version
    assert review["validity"] == "current", "the decision is about the action this call would run"
