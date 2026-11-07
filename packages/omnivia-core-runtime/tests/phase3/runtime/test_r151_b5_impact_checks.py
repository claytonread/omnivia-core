"""R151 B5: the four Core gaps the fix round found, each held to its impact check (7 Nov).

The owner decision tracks each gap as a Core follow-up and makes its check a blocker if it
fails. One section per check:

1. A turn that ends with a provider call outstanding: no late result mutates the settled
   turn, causes a second effect, or escapes the admitted budget.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from omnivia_core_runtime.service.b2_pilot_budget import remaining_tokens
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.chat_generation import GenerationTerminal
from omnivia_core_runtime.service.chat_provider_usage import read_budget_state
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
from test_chat_request_manifest import WORKSPACE_ID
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
