"""R151 B5: the four Core gaps the fix round found, each held to its impact check (7 Nov).

The owner decision tracks each gap as a Core follow-up and makes its check a blocker if it
fails. One section per check:

1. A turn that ends with a provider call outstanding: no late result mutates the settled
   turn, causes a second effect, or escapes the admitted budget.
2. Core publishes whole milliseconds: events in the same millisecond keep canonical order.
3. The raw provider name in `tool.call`: its audience and data exposure, against the text of
   the part registry and `ToolCallProjection`.
4. Agent Status reads the chat Workflow Run: that Run is labelled as its scope, and nothing
   can make it state that a different agent ran.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.b2_pilot_budget import remaining_tokens
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.chat_generation import GenerationTerminal
from omnivia_core_runtime.service.chat_part_registry import (
    TOOL_NAME_MAX_UTF8_BYTES,
    PartPayloadInvalid,
    validate_registered_payload,
)
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
from omnivia_core_runtime.service.chat_snapshot import _tool_call
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    PROVIDER_REPORTED_REGISTRY_REF,
    is_publishable_tool_name,
)
from omnivia_core_runtime.service.handlers.chat import _event
from omnivia_core_runtime.storage import chat
from test_chat_direction_continuation import (
    JOB_ID,
    Scripted,
    assistant_messages,
    count,
    events,
    run,
    status,
    stop_generation,
    wire,
)
from test_chat_request_manifest import ACTOR_ID, CONVERSATION_ID, WALL, WORKSPACE_ID
from test_chat_tool_call_part import owned, seeded  # noqa: F401 - the fixtures

_TERMINAL_EVENTS = {"chat.generation.succeeded", "chat.generation.failed", "chat.generation.cancelled"}


def _call(request: Any, ordinal: int) -> dict[str, Any]:
    return wire(
        request, ordinal, "tool-call",
        toolCallId="command-1", stepId="step-1", toolName="codex.read_only_command", input={},
    )


def _result(request: Any, ordinal: int) -> dict[str, Any]:
    return wire(
        request, ordinal, "tool-result",
        toolCallId="command-1", stepId="step-1", output={"exitCode": 0}, isError=False,
    )


def _settled_rows(holder: Any) -> dict[str, Any]:
    connection = holder.connection
    return {
        "calls": [
            (call.state, call.result_id)
            for call in chat.read_chat_tool_calls_for_generation_job(
                connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID
            )
        ],
        "results": count(holder, "omnivia_chat_tool_results"),
        "turns": connection.execute("SELECT state, version FROM omnivia_chat_turns").fetchall(),
        "steps": connection.execute("SELECT state, version FROM omnivia_chat_turn_steps").fetchall(),
        "ledger": connection.execute(
            "SELECT state FROM omnivia_chat_tool_lifecycle_events ORDER BY lifecycle_sequence"
        ).fetchall(),
    }


def _budget(holder: Any) -> Any:
    run_id = str(holder.connection.execute("SELECT run_id FROM omnivia_runtime_runs").fetchone()[0])
    return read_budget_state(holder.connection, workspace_id=WORKSPACE_ID, workflow_run_id=run_id)


def test_b5_1_a_result_arriving_after_a_stop_changes_nothing_the_stop_settled(
    seeded: Any,  # noqa: F811
) -> None:
    """The stop commits while the call is outstanding; the stream still holds its result.

    The worker reads a whole NDJSON chunk before the stop's socket shutdown lands, so a
    buffered `tool-result` is processed after the stop committed. It must not run the call
    to `succeeded` under the cancelled turn, write a result, or end the Generation again.
    """
    at_stop: dict[str, Any] = {}

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield _call(request, 1)
        stop_generation(seeded)
        at_stop.update(_settled_rows(seeded))
        yield _result(request, 2)
        yield wire(request, 3, "text-delta", delta="late", partId="part-1", stepId="step-2")
        yield wire(request, 4, "finish", finishReason="stop")

    provider = Scripted(script)
    run(seeded, provider)

    assert at_stop["turns"] == [("cancelled", at_stop["turns"][0][1])], "the premise: the stop settled the turn"
    assert at_stop["calls"] == [("proposed", None)], "the premise: the call was outstanding"
    # Not mutated: the call, its step, the turn and the ledger read exactly as the stop left them.
    assert _settled_rows(seeded) == at_stop
    assert count(seeded, "omnivia_chat_tool_results") == 0
    # No second effect: one provider invocation, one terminal fact, no Message.
    assert len(provider.requests) == 1
    assert status(seeded).state == "cancelled"
    assert [e.event_type for e in events(seeded) if e.event_type in _TERMINAL_EVENTS] == [
        "chat.generation.cancelled"
    ]
    assert assistant_messages(seeded) == []
    # Not out of the budget: the stopped invocation reported no usage, so the allowance is
    # unprovable (None), never "consumed 0, everything left".
    state = _budget(seeded)
    assert state.unresolved_invocations == 1
    assert remaining_tokens(B2_PILOT_V1, state) is None


@pytest.mark.parametrize(
    "late",
    [
        {"eventType": "finish", "finishReason": "stop"},
        {
            "eventType": "error", "errorCode": "timeout", "retryable": False,
            "statusClass": "timeout", "safeMessage": "provider timed out safely",
        },
    ],
    ids=["finish", "error"],
)
def test_b5_1_a_terminal_event_after_a_stop_does_not_deny_the_outstanding_call(
    seeded: Any, late: dict[str, Any]  # noqa: F811
) -> None:
    """A buffered `finish` or `error` behind the stop: the terminal boundary must not run.

    Its denial of unsettled calls ran before the job-terminal refusal, so the stopped call
    moved from `proposed` to `denied`, with its step and ledger, under the cancelled turn.
    """
    at_stop: dict[str, Any] = {}

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield wire(request, 1, "text-delta", delta="working", partId="part-1", stepId="step-0")
        yield _call(request, 2)
        stop_generation(seeded)
        at_stop.update(_settled_rows(seeded))
        fields = dict(late)
        yield wire(request, 3, str(fields.pop("eventType")), **fields)

    try:
        run(seeded, Scripted(script))
    except GenerationTerminal:
        pass

    assert at_stop["calls"] == [("proposed", None)], "the premise: the call was outstanding"
    assert _settled_rows(seeded) == at_stop
    assert [e.event_type for e in events(seeded) if e.event_type in _TERMINAL_EVENTS] == [
        "chat.generation.cancelled"
    ]


def test_b5_1_a_call_proposed_after_a_stop_is_never_recorded(seeded: Any) -> None:  # noqa: F811
    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield wire(request, 1, "text-delta", delta="working", partId="part-1", stepId="step-0")
        stop_generation(seeded)
        yield _call(request, 2)
        yield _result(request, 3)
        yield wire(request, 4, "finish", finishReason="stop")

    run(seeded, Scripted(script))

    assert count(seeded, "omnivia_chat_tool_calls") == 0
    assert count(seeded, "omnivia_chat_turn_steps") == 0
    assert seeded.connection.execute("SELECT state FROM omnivia_chat_turns").fetchall() == [("cancelled",)]


@pytest.mark.parametrize(
    "terminal",
    [
        {"eventType": "finish", "finishReason": "stop"},
        {
            "eventType": "error", "errorCode": "timeout", "retryable": False,
            "statusClass": "timeout", "safeMessage": "provider timed out safely",
        },
    ],
    ids=["finished", "failed"],
)
def test_b5_1_a_result_behind_the_terminal_event_is_never_read(
    seeded: Any, terminal: dict[str, Any]  # noqa: F811
) -> None:
    """The terminal boundary denies the outstanding call; nothing after it is consumed."""

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield wire(request, 1, "text-delta", delta="partial", partId="part-1", stepId="step-0")
        yield _call(request, 2)
        fields = dict(terminal)
        yield wire(request, 3, str(fields.pop("eventType")), **fields)
        yield _result(request, 4)

    provider = Scripted(script)
    run(seeded, provider)

    [call] = chat.read_chat_tool_calls_for_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID
    )
    assert (call.state, call.failure_code) == ("denied", "no_governed_execution_path")
    assert count(seeded, "omnivia_chat_tool_results") == 0
    assert len(provider.requests) == 1
    assert len([e for e in events(seeded) if e.event_type in _TERMINAL_EVENTS]) == 1


def test_b5_1_the_stop_raises_terminal_when_text_follows_and_nothing_else_moves(
    seeded: Any,  # noqa: F811
) -> None:
    """The ordinary stop path is unchanged: a late delta still meets `GenerationTerminal`."""

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield _call(request, 1)
        stop_generation(seeded)
        yield wire(request, 2, "text-delta", delta="late", partId="part-1", stepId="step-2")

    with pytest.raises(GenerationTerminal):
        run(seeded, Scripted(script))
    assert [call.state for call in chat.read_chat_tool_calls_for_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID
    )] == ["proposed"]


# ---------------------------------------------------------------------------
# B5 (2): same-millisecond events keep canonical order
# ---------------------------------------------------------------------------


class _Ticking(FakeClock):
    """Each wall reading is one microsecond after the last: distinct instants, one millisecond."""

    def wall_time(self) -> datetime:
        self._wall += timedelta(microseconds=1)
        return self._wall


def test_b5_2_same_millisecond_events_keep_canonical_order(seeded: Any) -> None:  # noqa: F811
    """Three calls and their results, all inside one published millisecond.

    The published timestamps cannot order them, so each surface must carry the order
    itself: `chat.events` by `generationEventSequence`, a call's history by `sequence`, and
    the snapshot's `toolCalls` array in the provider's order (the message's part order).
    """
    names = ["first", "second", "third"]

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        ordinal = 1
        for name in names:
            for event_type, fields in (
                ("tool-call", {"toolName": name, "input": {}}),
                ("tool-result", {"output": {"ok": True}, "isError": False}),
            ):
                yield wire(request, ordinal, event_type, toolCallId=name, stepId=f"step-{name}", **fields)
                ordinal += 1
        yield wire(request, ordinal, "text-delta", delta="done", partId="part-1", stepId="step-text")
        yield wire(request, ordinal + 1, "finish", finishReason="stop")

    run(seeded, Scripted(script), clock=_Ticking(wall=WALL))
    assert status(seeded).state == "succeeded"

    published = [_event(event).to_wire() for event in events(seeded)]
    assert len({event["occurred_at"] for event in published}) == 1, "the premise: one millisecond"
    # Some even share a microsecond (one transaction writes several), so no clock orders them.
    assert len({event.occurred_at_us for event in events(seeded)}) < len(published)
    assert [event["generation_event_sequence"] for event in published] == list(range(1, len(published) + 1))

    inputs = chat.read_conversation_snapshot_inputs(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=ACTOR_ID
    )
    assert inputs is not None
    projected = [
        _tool_call(
            call,
            None,
            ACTOR_ID,
            chat.read_chat_tool_lifecycle(
                seeded.connection, workspace_id=WORKSPACE_ID, tool_call_id=call.tool_call_id
            ),
        )
        for call in inputs.tool_calls
    ]
    assert len({call["createdAt"] for call in projected}) == 1, "the premise: one millisecond"
    assert [call["toolName"] for call in projected] == names
    message_parts = [
        call.tool_name
        for call in chat.read_chat_tool_calls_for_generation_job(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID
        )
    ]
    assert message_parts == names
    for call in projected:
        steps = call["lifecycle"]
        assert len({step["occurredAt"] for step in steps}) == 1
        assert [step["sequence"] for step in steps] == list(range(1, len(steps) + 1))
        assert [step["state"] for step in steps] == ["prepared", "policy_checking", "running", "succeeded"]


def test_b5_2_a_clock_that_does_not_move_cannot_reorder_the_snapshot_tool_calls(
    seeded: Any,  # noqa: F811
) -> None:
    """Eight calls in one tick: the clock ties them all, and the order must not come from it."""
    names = [f"tool_{index}" for index in range(8)]

    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        for ordinal, name in enumerate(names, start=1):
            yield wire(
                request, ordinal, "tool-call",
                toolCallId=f"call-{ordinal}", stepId="step-1", toolName=name, input={},
            )
        yield wire(request, 9, "finish", finishReason="tool-calls")

    run(seeded, Scripted(script))  # the default test clock never moves

    inputs = chat.read_conversation_snapshot_inputs(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=ACTOR_ID
    )
    assert inputs is not None
    assert len({call.created_at_us for call in inputs.tool_calls}) == 1, "the premise: one tick"
    assert [call.tool_name for call in inputs.tool_calls] == names
    [turn_id] = {call.turn_id for call in inputs.tool_calls}
    assert [
        call.tool_name
        for call in chat.read_chat_tool_calls(seeded.connection, workspace_id=WORKSPACE_ID, turn_id=turn_id)
    ] == names


# ---------------------------------------------------------------------------
# B5 (3): the raw provider name in `tool.call`
# ---------------------------------------------------------------------------


def _one_call_stream(name: str) -> Any:
    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        yield wire(
            request, 1, "tool-call",
            toolCallId="call-1", stepId="step-1", toolName=name, input={"query": "argument-value-7f3a"},
        )
        yield wire(
            request, 2, "tool-result",
            toolCallId="call-1", stepId="step-1", output={"hits": "result-value-9b2c"}, isError=False,
        )
        yield wire(request, 3, "text-delta", delta="done", partId="part-1", stepId="step-2")
        yield wire(request, 4, "finish", finishReason="stop")

    return script


def _projection(holder: Any) -> list[dict[str, Any]]:
    inputs = chat.read_conversation_snapshot_inputs(
        holder.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=ACTOR_ID
    )
    assert inputs is not None
    return [dict(_tool_call(call, None, ACTOR_ID)) for call in inputs.tool_calls]


def test_b5_3_the_raw_name_reaches_conversation_readers_only_and_alone(seeded: Any) -> None:  # noqa: F811
    """Audience: every reader of the conversation, the same as the answer text. Exposure: the
    name exactly as the provider reported it, beside Core's own id, state and fixed detail;
    never the arguments or the result, and with the marker that Core neither admitted nor
    ran it. The job's event stream carries no name at all."""
    name = "mcp.notes.search"
    run(seeded, Scripted(_one_call_stream(name)))
    assert status(seeded).state == "succeeded"

    [message] = assistant_messages(seeded)
    [part] = [
        dict(part.payload)
        for part in chat.read_message_parts(
            seeded.connection, workspace_id=WORKSPACE_ID, message_id=message.message_id
        )
        if part.part_type == "tool.call"
    ]
    assert part == {
        "name": name,
        "id": part["id"],
        "state": "succeeded",
        "detail": "The connected provider reported this tool call completed.",
    }
    [projected] = _projection(seeded)
    assert projected["toolName"] == name
    assert projected["registryRef"] == PROVIDER_REPORTED_REGISTRY_REF
    published = json.dumps([part, projected, [_event(event).to_wire() for event in events(seeded)]])
    assert "argument-value-7f3a" not in published and "result-value-9b2c" not in published
    assert name not in json.dumps([_event(event).to_wire() for event in events(seeded)])


@pytest.mark.parametrize(
    ("name", "accepted"),
    [
        ("n" * 128, True), ("é" * 64, True), ("n" * 129, False), ("é" * 65, False), ("", False),
        ("\ud800", False), ("read\nfile", False), ("\N{RIGHT-TO-LEFT OVERRIDE}txt.exe", False),
    ],
    ids=[
        "128-bytes", "128-bytes-of-two-byte", "129-bytes", "130-bytes-of-two-byte", "empty",
        "lone-surrogate", "control", "bidirectional-override",
    ],
)
def test_b5_3_a_name_past_the_published_rule_is_refused_where_it_arrives(
    seeded: Any, name: str, accepted: bool  # noqa: F811
) -> None:
    """Both places publish at most 128 UTF-8 bytes (the registry's `name`, the projection's
    `toolName`), and a name is shown as given, so a longer one, or one with a control or
    bidirectional character, ends the Generation `malformed-response` and is never stored."""
    run(seeded, Scripted(_one_call_stream(name)))

    if accepted:
        assert status(seeded).state == "succeeded"
        assert [call["toolName"] for call in _projection(seeded)] == [name]
    else:
        assert (status(seeded).state, status(seeded).sanitized_error_code) == ("failed", "malformed-response")
        assert count(seeded, "omnivia_chat_tool_calls") == 0
        assert count(seeded, "omnivia_chat_turn_steps") == 0
        assert _projection(seeded) == []


def test_b5_3_the_name_rule_counts_bytes_and_wants_a_string() -> None:
    for name, accepted in [
        ("n", True), ("n" * 128, True), ("é" * 64, True), ("🔧" * 32, True),
        ("n" * 129, False), ("é" * 65, False), ("🔧" * 33, False), ("", False), ("\ud800", False),
    ]:
        assert is_publishable_tool_name(name) is accepted, len(name.encode("utf-8", "replace"))
    for not_a_string in (None, 7, b"tool", ["tool"]):
        assert is_publishable_tool_name(not_a_string) is False


def test_b5_3_the_name_rule_refuses_every_control_and_bidirectional_formatting_character() -> None:
    """Wherever it sits in the name. The embeddings, overrides and isolates have bidirectional
    classes of their own; the three marks share the classes of ordinary letters, so are named."""
    characters = [chr(code) for code in range(0x110000)]
    controls = [c for c in characters if unicodedata.category(c) == "Cc"]
    formatting = [
        c for c in characters
        if unicodedata.bidirectional(c) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
    ]
    marks = ["\N{ARABIC LETTER MARK}", "\N{LEFT-TO-RIGHT MARK}", "\N{RIGHT-TO-LEFT MARK}"]
    assert [ord(c) for c in marks] == [0x061C, 0x200E, 0x200F]
    assert (len(controls), len(formatting)) == (65, 9), "C0, DEL and C1; five embeddings, four isolates"
    for character in controls + formatting + marks:
        for name in (character + "tool", "to" + character + "ol", "tool" + character):
            assert is_publishable_tool_name(name) is False, hex(ord(character))
    for name in (
        "mcp.notes/search:v2", "read file", "~", "\xa0tool", "tool\N{NARROW NO-BREAK SPACE}", "é", "工具", "🔧",
    ):
        assert is_publishable_tool_name(name) is True, name


def test_b5_3_the_stored_bound_and_the_part_registry_bound_are_one() -> None:
    assert TOOL_NAME_MAX_UTF8_BYTES == 128
    for name in ("n" * 127, "n" * 128, "n" * 129, "é" * 64, "é" * 65):
        try:
            validate_registered_payload("tool.call", {"name": name})
            published = True
        except PartPayloadInvalid:
            published = False
        assert published is is_publishable_tool_name(name), len(name.encode("utf-8"))


def test_b5_3_the_contract_text_states_the_audience_the_bound_and_the_marker() -> None:
    schema = json.loads(
        (Path(__file__).resolve().parents[5] / "contracts/chat/v1/schemas/queries.schema.json").read_text()
    )
    properties = schema["$defs"]["ToolCallProjection"]["properties"]
    name = properties["toolName"]["description"]
    assert "128 UTF-8 bytes" in name and "every reader of the conversation" in name
    assert "never with the call's arguments or result" in name
    assert PROVIDER_REPORTED_REGISTRY_REF in properties["registryRef"]["description"]


def test_b5_3_each_place_the_contract_carries_the_name_states_the_bytes_and_the_character_rule() -> None:
    """A JSON Schema `maxLength` counts code points, so the text says what holds: the bytes."""
    schemas = Path(__file__).resolve().parents[5] / "contracts/chat/v1/schemas"
    for file, definition in (("queries.schema.json", "ToolCallProjection"), ("provider.schema.json", "ToolCallEvent")):
        text = json.loads((schemas / file).read_text())["$defs"][definition]["properties"]["toolName"]["description"]
        assert "128 UTF-8 bytes" in text and "code points" in text, definition
        assert "no control or bidirectional formatting character" in text, definition


# ---------------------------------------------------------------------------
# B5 (4): Agent Status is bound to the reply's own chat Workflow Run
# ---------------------------------------------------------------------------


def _another_workflows_plan() -> Any:
    from dataclasses import replace

    from omnivia_core_runtime.execution.workflow import materialise_workflow
    from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_definition

    return materialise_workflow(replace(chat_turn_definition(), workflow_id="other.agent").sealed())


@pytest.fixture
def foreign_run(owned: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """The seeded Generation Job, whose one Run is another Workflow's, not `chat.turn`."""
    import test_chat_request_manifest as base
    from omnivia_core_runtime.service import chat_turn_run_admission

    base.seed_conversation_and_queue(owned, admit=False)
    with monkeypatch.context() as patch:
        patch.setattr(chat_turn_run_admission, "chat_turn_plan", _another_workflows_plan)
        base.admit_seeded_generation(owned)
    return owned


def test_b5_4_a_run_of_another_workflow_is_never_the_replys_run(foreign_run: Any) -> None:
    from omnivia_core_runtime.service.chat_turn_run_admission import (
        run_for_generation_job,
    )
    from omnivia_core_runtime.service.chat_turn_run_projection import project_job_run

    connection = foreign_run.connection
    assert connection.execute("SELECT definition_id FROM omnivia_runtime_runs").fetchall() == [
        ("other.agent",)
    ], "the premise: the job's one Run is another Workflow's"
    assert run_for_generation_job(connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID) is None
    # Not projected, so Agent Status has nothing to draw for this reply.
    assert project_job_run(connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID) is None


def test_b5_4_a_reply_under_another_workflows_run_never_reaches_the_provider(foreign_run: Any) -> None:
    provider = Scripted(lambda request: iter(()))
    run(foreign_run, provider)

    assert provider.requests == []
    assert status(foreign_run).state == "failed"
    assert count(foreign_run, "omnivia_chat_turn_run_links") == 0


def test_b5_4_the_reply_s_own_run_is_projected_and_names_no_agent(seeded: Any) -> None:  # noqa: F811
    from omnivia_core_runtime.service.chat_turn_run_projection import project_job_run

    run(seeded, Scripted(_one_call_stream("codex.read_only_command")))
    projected = project_job_run(seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=JOB_ID)
    assert projected is not None and projected[0] == JOB_ID
    assert seeded.connection.execute("SELECT definition_id FROM omnivia_runtime_runs").fetchall() == [
        ("chat.turn",)
    ]
    schema = json.loads(
        (Path(__file__).resolve().parents[5] / "contracts/chat/v1/schemas/queries.schema.json").read_text()
    )
    run_projection = schema["$defs"]["RunProjection"]
    # The wire shape carries no agent identity of any kind, and the text states the scope.
    assert not {name for name in run_projection["properties"] if "agent" in name.lower()}
    assert "`chat.turn` Workflow" in run_projection["description"]
    assert "another agent ran" in run_projection["description"]
